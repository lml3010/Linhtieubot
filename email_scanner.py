"""
email_scanner.py
Quét Gmail qua IMAP để lấy email biến động số dư ngân hàng.

Xác thực bằng Gmail App Password (yêu cầu bật 2-Step Verification).
Deduplication tầng 1: gắn nhãn Gmail 'Bot-Processed' sau khi xử lý xong,
mỗi phiên quét chỉ lấy email CHƯA có nhãn này (lọc phía Gmail server
qua lệnh tìm kiếm X-GM-RAW).
"""

import email
import email.utils
import html
import imaplib
import json
import logging
import os
import re
from email.header import decode_header

logger = logging.getLogger(__name__)

IMAP_HOST = "imap.gmail.com"

_CONFIG_PATH = os.path.join(os.path.dirname(__file__), "bank_config.json")


def load_bank_config():
    """Đọc file cấu hình ngân hàng (config-driven, NFR-04)."""
    with open(_CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def _connect(gmail_address: str, app_password: str) -> imaplib.IMAP4_SSL:
    imap = imaplib.IMAP4_SSL(IMAP_HOST)
    imap.login(gmail_address, app_password)
    return imap


def _select_scan_folder(imap: imaplib.IMAP4_SSL) -> str:
    """
    Chọn thư mục để quét và trả về tên đã select.

    Quét trên 'All Mail' (cờ đặc biệt \\All) thay vì chỉ INBOX, để bắt được cả
    email ngân hàng đã bị bộ lọc Gmail tự động lưu trữ (archive) khỏi INBOX —
    ví dụ biên lai VCBDigibank. Tìm theo cờ \\All nên không phụ thuộc ngôn ngữ
    giao diện Gmail. Nếu không tìm thấy thì fallback về INBOX.
    """
    folder = "INBOX"
    try:
        typ, boxes = imap.list()
        if typ == "OK" and boxes:
            for b in boxes:
                line = b.decode("utf-8", "replace") if isinstance(b, (bytes, bytearray)) else str(b)
                if "\\All" in line:
                    m = re.search(r'"([^"]+)"\s*$', line)
                    if m:
                        folder = m.group(1)
                        break
    except Exception as e:
        logger.warning(f"Không liệt kê được mailbox, dùng INBOX: {e}")
    imap.select(f'"{folder}"')
    return folder


def check_connection(gmail_address: str, app_password: str) -> bool:
    """Kiểm tra kết nối Gmail (dùng cho /email_status và lúc khởi động)."""
    try:
        imap = _connect(gmail_address, app_password)
        imap.logout()
        return True
    except Exception as e:
        logger.error(f"Không kết nối được Gmail: {e}")
        return False


def _decode_mime_header(value: str) -> str:
    """Decode header MIME (subject, from) về chuỗi unicode."""
    if not value:
        return ""
    parts = []
    for text, charset in decode_header(value):
        if isinstance(text, bytes):
            parts.append(text.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(text)
    return "".join(parts)


def _html_to_text(html_content: str) -> str:
    """Chuyển HTML đơn giản về plain text để parser xử lý."""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_content,
                  flags=re.DOTALL | re.IGNORECASE)
    # Giữ xuống dòng ở các thẻ block để không dính chữ
    text = re.sub(r"<\s*(br|/p|/div|/tr|/li|/table)[^>]*>", "\n", text,
                  flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    # Gọn khoảng trắng nhưng giữ xuống dòng
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _get_body(msg: email.message.Message) -> str:
    """Lấy nội dung email: ưu tiên text/plain, fallback text/html."""
    plain, html_body = "", ""
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        if part.get("Content-Disposition", "").startswith("attachment"):
            continue
        try:
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            content = payload.decode(charset, errors="replace")
        except Exception:
            continue
        if ctype == "text/plain" and not plain:
            plain = content
        elif ctype == "text/html" and not html_body:
            html_body = content
    if plain.strip():
        return plain.strip()
    if html_body:
        return _html_to_text(html_body)
    return ""


def fetch_bank_emails(gmail_address: str, app_password: str):
    """
    Lấy danh sách email ngân hàng CHƯA xử lý (chưa có nhãn Bot-Processed).

    Lọc phía Gmail server bằng X-GM-RAW (FR-02):
      from:(domain1 OR domain2 ...) -label:Bot-Processed newer_than:7d

    Returns:
        list[dict]: mỗi dict gồm message_id, sender, subject, body,
                    received_at (datetime), sắp xếp theo thời gian nhận.
    """
    config = load_bank_config()
    domains = [d for bank in config["banks"] for d in bank["domains"]]
    label = config.get("label_name", "Bot-Processed")
    max_age = config.get("max_age_days", 7)

    query = "from:({}) -label:{} newer_than:{}d".format(
        " OR ".join(domains), label, max_age
    )

    imap = _connect(gmail_address, app_password)
    results = []
    try:
        _select_scan_folder(imap)
        status, data = imap.uid("SEARCH", "X-GM-RAW", f'"{query}"')
        if status != "OK":
            logger.error(f"Gmail search thất bại: {status}")
            return []

        uids = data[0].split() if data and data[0] else []
        logger.info(f"[EmailScanner] Tìm thấy {len(uids)} email ngân hàng chưa xử lý.")

        for uid in uids:
            status, msg_data = imap.uid("FETCH", uid, "(RFC822)")
            if status != "OK" or not msg_data or msg_data[0] is None:
                logger.warning(f"Không fetch được email UID {uid}")
                continue
            msg = email.message_from_bytes(msg_data[0][1])

            received_at = None
            try:
                received_at = email.utils.parsedate_to_datetime(msg.get("Date"))
            except Exception:
                pass

            results.append({
                "message_id": (msg.get("Message-ID") or "").strip(),
                "sender": email.utils.parseaddr(msg.get("From", ""))[1].lower(),
                "subject": _decode_mime_header(msg.get("Subject", "")),
                "body": _get_body(msg),
                "received_at": received_at,
            })
    finally:
        try:
            imap.logout()
        except Exception:
            pass

    results.sort(key=lambda e: (e["received_at"] is None, e["received_at"]))
    return results


def mark_processed(gmail_address: str, app_password: str, message_id: str) -> bool:
    """
    Gắn nhãn 'Bot-Processed' lên email theo Message-ID (FR-09, dedup tầng 1).

    Lỗi gắn nhãn KHÔNG được chặn quy trình chính (AC-08) — caller chỉ cần
    log cảnh báo; Message-ID trong Sheets (tầng 2) vẫn đảm bảo chống trùng.
    """
    if not message_id:
        return False
    config = load_bank_config()
    label = config.get("label_name", "Bot-Processed")
    try:
        imap = _connect(gmail_address, app_password)
        try:
            # Tạo label nếu chưa có (Gmail map IMAP folder <-> label)
            try:
                imap.create(label)
            except Exception:
                pass

            _select_scan_folder(imap)
            status, data = imap.uid(
                "SEARCH", "HEADER", "Message-ID", f'"{message_id}"'
            )
            if status != "OK" or not data or not data[0]:
                logger.warning(f"Không tìm thấy email để gắn nhãn: {message_id}")
                return False

            for uid in data[0].split():
                imap.uid("STORE", uid, "+X-GM-LABELS", f'("{label}")')
            logger.info(f"[EmailScanner] Đã gắn nhãn '{label}' cho {message_id}")
            return True
        finally:
            try:
                imap.logout()
            except Exception:
                pass
    except Exception as e:
        logger.warning(f"Gắn nhãn Gmail thất bại (không chặn quy trình): {e}")
        return False
