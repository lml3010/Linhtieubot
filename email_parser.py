"""
email_parser.py
Trích xuất thông tin giao dịch từ email biến động số dư ngân hàng (FR-03, FR-04).

Thiết kế config-driven (NFR-04): nhận diện ngân hàng qua sender domain trong
bank_config.json; mẫu regex chung áp dụng cho mọi ngân hàng VN, từng ngân hàng
có thể khai báo thêm "amount_patterns" / "description_patterns" riêng trong
config nếu format email đặc thù.

Quy tắc số tiền (BR-03): giá trị âm là DEBIT hợp lệ — lấy |amount| làm số tiền,
dấu +/- dùng để phân loại Chi/Thu. Chỉ bỏ qua khi |amount| = 0 hoặc parse thất bại.
"""

import logging
import re
from datetime import datetime

from email_scanner import load_bank_config

logger = logging.getLogger(__name__)

# ─── Mẫu regex chung ─────────────────────────────────────────────────────────
# Số tiền dạng: 250,000 | 250.000 | 5000000 — có thể kèm dấu +/- phía trước
_NUM = r"(\d{1,3}(?:[.,]\d{3})+|\d+)"
_CUR = r"(?:VND|VNĐ|vnd|đ|d)\b"

# Các mẫu bắt số tiền giao dịch, thử theo thứ tự. Group 1 = dấu, group 2 = số.
AMOUNT_PATTERNS = [
    # "Số tiền giao dịch: -250,000 VND" / "Giá trị giao dịch: +5,000,000 VND"
    rf"(?:s[ốo]\s*ti[ềe]n(?:\s*giao\s*d[ịi]ch)?|gi[áa]\s*tr[ịi](?:\s*giao\s*d[ịi]ch)?)\s*[:\-]?\s*([+-]?)\s*{_NUM}\s*{_CUR}",
    # "GD: -250,000VND" / "PS: +1,000,000 VND"
    rf"(?:GD|PS)\s*[:\-]\s*([+-])\s*{_NUM}\s*{_CUR}",
    # "bị trừ 250,000 VND" / "được cộng 5,000,000 VND" / "vừa giảm/tăng ..."
    rf"(?:b[ịi]\s*tr[ừu]|đ[ãa]\s*tr[ừu]|thanh\s*to[áa]n|ghi\s*n[ợo]|gi[ảa]m|đ[ưu][ợo]c\s*c[ộo]ng|ghi\s*c[óo]|t[ăa]ng|nh[ậa]n\s*đ[ưu][ợo]c)\s*(?:s[ốo]\s*ti[ềe]n)?\s*:?\s*([+-]?)\s*{_NUM}\s*{_CUR}",
    # "Giao dịch thẻ Techcombank Visa *1234: 350,000 VND tại Shopee"
    rf"(?:giao\s*d[ịi]ch\s*th[ẻe].*?)\s*[:\-]\s*([+-]?)\s*{_NUM}\s*{_CUR}",
    # Fallback: số có dấu +/- rõ ràng kèm đơn vị tiền
    rf"([+-])\s*{_NUM}\s*{_CUR}",
]

# Số dư sau giao dịch
BALANCE_PATTERN = rf"s[ốo]\s*d[ưu](?:\s*(?:kh[ảa]\s*d[ụu]ng|cu[ốo]i|hi[ệe]n\s*t[ạa]i|sau\s*GD))?\s*[:\-]?\s*([+-]?)\s*{_NUM}\s*{_CUR}"

# Nội dung giao dịch
DESCRIPTION_PATTERNS = [
    r"(?:n[ộo]i\s*dung(?:\s*(?:GD|giao\s*d[ịi]ch))?|di[ễe]n\s*gi[ảa]i|m[ôo]\s*t[ảa])\s*[:\-]\s*([^\n\r]+)",
    r"(?:t[ạa]i)\s+([A-Za-z0-9][^\n\r,;.]{2,60})",
]

# Thời gian giao dịch: "lúc 10:30 23/05/2026" / "vào 23/05/2026 10:30"
TIME_PATTERN = r"(\d{1,2}[:/hg]\d{2}(?::\d{2})?\s+\d{1,2}/\d{1,2}/\d{4}|\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?)"

# 4 số cuối tài khoản / thẻ: "TK xxx1234" / "thẻ Techcombank Visa *1234"
# Khoảng đệm không chứa số — tránh bắt nhầm số tiền (VD "bị trừ 250000") làm số TK
ACCOUNT_PATTERN = r"(?:TK|t[àa]i\s*kho[ảa]n|th[ẻe])[^\n\r\d]{0,40}?(\d{4})\b"

DEBIT_KEYWORDS = [
    "bị trừ", "bi tru", "đã trừ", "da tru", "ghi nợ", "ghi no", "giảm", "giam",
    "thanh toán", "thanh toan", "chuyển tiền đi", "chuyen tien di", "chi tiêu",
    "chi tieu", "rút tiền", "rut tien", "debit",
]
CREDIT_KEYWORDS = [
    "được cộng", "duoc cong", "ghi có", "ghi co", "tăng", "tang",
    "nhận được", "nhan duoc", "nhận tiền", "nhan tien", "credit",
]
# Giao dịch thẻ Visa/Mastercard luôn là Chi (Phụ lục B BRD)
CARD_KEYWORDS = ["giao dịch thẻ", "giao dich the", "visa", "mastercard"]


def identify_bank(sender: str):
    """Nhận diện ngân hàng từ địa chỉ email người gửi. Trả về dict bank hoặc None."""
    sender = (sender or "").lower()
    for bank in load_bank_config()["banks"]:
        for domain in bank["domains"]:
            if sender.endswith("@" + domain) or sender.endswith("." + domain):
                return bank
    return None


def _to_number(num_str: str) -> float:
    """Chuẩn hoá '250,000' / '250.000' / '5000000' về float (VND không có số lẻ)."""
    return float(num_str.replace(",", "").replace(".", ""))


def _find_amount(text: str, bank: dict):
    """
    Tìm số tiền giao dịch. Trả về (amount_abs, sign) hoặc (None, "").
    sign: '+', '-' hoặc '' nếu email không ghi dấu.
    """
    patterns = list(bank.get("amount_patterns", [])) + AMOUNT_PATTERNS
    # Loại vùng "số dư" ra trước để không bắt nhầm số dư làm số tiền GD
    text_wo_balance = re.sub(BALANCE_PATTERN, " ", text, flags=re.IGNORECASE)
    for pattern in patterns:
        m = re.search(pattern, text_wo_balance, flags=re.IGNORECASE)
        if m:
            sign = m.group(1) or ""
            try:
                amount = _to_number(m.group(2))
            except ValueError:
                continue
            return abs(amount), sign
    return None, ""


def _classify(text: str, sign: str) -> str:
    """Phân loại debit/credit (FR-04). Ưu tiên dấu +/-, sau đó từ khoá."""
    if sign == "-":
        return "debit"
    if sign == "+":
        return "credit"

    lowered = text.lower()
    if any(kw in lowered for kw in CARD_KEYWORDS):
        return "debit"  # giao dịch thẻ luôn là Chi
    for kw in DEBIT_KEYWORDS:
        if kw in lowered:
            return "debit"
    for kw in CREDIT_KEYWORDS:
        if kw in lowered:
            return "credit"
    # Không xác định được: mặc định là Chi (đa số email biến động là chi tiêu),
    # người dùng vẫn xác nhận Y/N trước khi ghi nên không mất kiểm soát.
    return "debit"


def _find_description(text: str, subject: str, bank: dict) -> str:
    patterns = list(bank.get("description_patterns", [])) + DESCRIPTION_PATTERNS
    for pattern in patterns:
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            desc = m.group(1).strip().strip(".;,-|")
            if desc:
                return desc[:100]
    return (subject or "Giao dịch từ email")[:100]


def _parse_receipt(text: str):
    """
    Parse biên lai VCB dạng 'CHUYỂN TIỀN QUA TÀI KHOẢN/ THẺ' (Payment Receipt).

    CHỈ nhận dạng biên lai có nhãn 'Số tiền trích nợ / Debit Amount' — đây là loại
    giao dịch (QR, chuyển thẻ...) mà VCB KHÔNG gửi kèm email 'biến động số dư'.
    Biên lai thường ('Số tiền ...') luôn có biến động đi kèm nên KHÔNG khớp ở đây →
    tránh ghi trùng (biến động + biên lai của cùng 1 giao dịch).

    Returns:
        (amount, description, tx_time) hoặc None.
    """
    lowered = text.lower()
    if "trích nợ" not in lowered and "debit amount" not in lowered:
        return None

    # Số tiền = số VND ngay sau nhãn 'trích nợ' / 'Debit Amount'
    m = re.search(
        rf"(?:tr[íi]ch\s*n[ợo]|debit\s*amount)[\s\S]{{0,40}}?([\d][\d.,]*)\s*{_CUR}",
        text, re.IGNORECASE,
    )
    if not m:
        return None
    try:
        amount = _to_number(m.group(1))
    except ValueError:
        return None
    if amount == 0:
        return None

    # Mô tả: ưu tiên tên người hưởng, sau đó nội dung chuyển tiền
    desc = ""
    m_ben = re.search(r"beneficiary\s*name\s*[\r\n]+\s*([^\r\n]+)", text, re.IGNORECASE)
    if m_ben:
        desc = m_ben.group(1).strip()
    if not desc:
        m_ct = re.search(r"details\s*of\s*payment\s*[\r\n]+\s*([^\r\n]+)", text, re.IGNORECASE)
        if m_ct:
            desc = m_ct.group(1).strip()

    # Thời gian: 'HH:MM Thứ X DD/MM/YYYY'
    tx_time = ""
    m_t = re.search(r"(\d{1,2}):(\d{2})[\s\S]{0,20}?(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m_t:
        hh, mm, dd, mo, yy = m_t.groups()
        try:
            tx_time = datetime(int(yy), int(mo), int(dd), int(hh), int(mm)).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            tx_time = ""

    return amount, desc[:100], tx_time


def parse_transaction(email_data: dict, bank: dict):
    """
    Parse 1 email thành object giao dịch (Data Dictionary mục 7.1 BRD).

    Args:
        email_data: dict từ email_scanner.fetch_bank_emails
        bank: dict ngân hàng từ identify_bank

    Returns:
        dict hoặc None nếu không trích xuất được số tiền hợp lệ (BR-03).
    """
    text = f"{email_data.get('subject', '')}\n{email_data.get('body', '')}"

    amount, sign = _find_amount(text, bank)
    if amount is None or amount == 0:
        # Thử đọc biên lai dạng 'TÀI KHOẢN/THẺ' (giao dịch không có email biến động)
        receipt = _parse_receipt(text)
        if receipt is not None:
            r_amount, r_desc, r_time = receipt
            received = email_data.get("received_at")
            if not r_time and received:
                r_time = received.strftime("%Y-%m-%d %H:%M")
            return {
                "message_id": email_data.get("message_id", ""),
                "bank_name": bank["name"],
                "transaction_type": "debit",       # trích nợ = Chi
                "amount": r_amount,
                "description": r_desc or (email_data.get("subject") or "Giao dịch từ email")[:100],
                "transaction_time": r_time,
                "account_last4": "",
                "balance_after": None,
                "is_receipt": True,   # đến từ biên lai (dùng để chống trùng ở tầng quét)
            }
        logger.warning(
            f"[EmailParser] Bỏ qua email (|amount|=0 hoặc parse thất bại): "
            f"{email_data.get('message_id')} | {email_data.get('subject')}"
        )
        return None

    tx_type = _classify(text, sign)

    m_balance = re.search(BALANCE_PATTERN, text, flags=re.IGNORECASE)
    balance_after = None
    if m_balance:
        try:
            balance_after = _to_number(m_balance.group(2))
        except ValueError:
            pass

    m_account = re.search(ACCOUNT_PATTERN, text, flags=re.IGNORECASE)
    m_time = re.search(TIME_PATTERN, text)

    # Chuẩn hoá thời gian về "YYYY-MM-DD HH:MM" để nhất quán với sheet
    received = email_data.get("received_at")
    tx_time = ""
    if m_time:
        raw = m_time.group(1).replace("h", ":").replace("g", ":")
        for fmt in ("%H:%M %d/%m/%Y", "%H:%M:%S %d/%m/%Y",
                    "%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S"):
            try:
                tx_time = datetime.strptime(raw, fmt).strftime("%Y-%m-%d %H:%M")
                break
            except ValueError:
                continue
    if not tx_time and received:
        tx_time = received.strftime("%Y-%m-%d %H:%M")

    return {
        "message_id": email_data.get("message_id", ""),
        "bank_name": bank["name"],
        "transaction_type": tx_type,          # 'debit' | 'credit'
        "amount": amount,                       # luôn là |amount| (BR-03)
        "description": _find_description(text, email_data.get("subject", ""), bank),
        "transaction_time": tx_time,
        "account_last4": m_account.group(1) if m_account else "",
        "balance_after": balance_after,
    }
