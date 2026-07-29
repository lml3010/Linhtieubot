"""
Test email_parser theo tiêu chí chấp nhận AC-03 (BRD Email Scanner v1.3).
"""

import sys
import os
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import email_parser


def _email(sender, subject, body, received_at=None):
    return {
        "message_id": "<test123@mail.gmail.com>",
        "sender": sender,
        "subject": subject,
        "body": body,
        "received_at": received_at or datetime(2026, 7, 2, 10, 30),
    }


# ─── Nhận diện ngân hàng ─────────────────────────────────────────────────────

def test_identify_bank_mbbank():
    bank = email_parser.identify_bank("no-reply@mbbank.com.vn")
    assert bank is not None
    assert bank["name"] == "MB Bank"


def test_identify_bank_subdomain():
    bank = email_parser.identify_bank("alert@notify.vietcombank.com.vn")
    assert bank is not None
    assert bank["name"] == "Vietcombank"


def test_identify_bank_unknown():
    assert email_parser.identify_bank("spam@random-domain.com") is None


# ─── AC-03: Parse email biến động số dư ──────────────────────────────────────

def test_parse_mbbank_debit():
    """AC-03: email MB Bank bị trừ 250,000 VND tại The Coffee House."""
    em = _email(
        "no-reply@mbbank.com.vn",
        "Thong bao bien dong so du",
        "Tài khoản của bạn bị trừ 250,000 VND mua hàng tại The Coffee House. "
        "Số dư khả dụng: 2,500,000 VND.",
    )
    bank = email_parser.identify_bank(em["sender"])
    tx = email_parser.parse_transaction(em, bank)

    assert tx is not None
    assert tx["amount"] == 250000
    assert tx["transaction_type"] == "debit"
    assert tx["bank_name"] == "MB Bank"
    assert tx["balance_after"] == 2500000


def test_parse_techcombank_visa():
    """AC-03: email hoá đơn thẻ Techcombank Visa 350,000 VND tại Shopee."""
    em = _email(
        "alert@techcombank.com.vn",
        "Thong bao giao dich the",
        "Giao dịch thẻ Techcombank Visa *1234: 350,000 VND tại Shopee.",
    )
    bank = email_parser.identify_bank(em["sender"])
    tx = email_parser.parse_transaction(em, bank)

    assert tx is not None
    assert tx["amount"] == 350000
    assert tx["transaction_type"] == "debit"  # giao dịch thẻ luôn là Chi
    assert tx["account_last4"] == "1234"


def test_parse_credit_salary():
    """Giao dịch CREDIT (nhận lương) phải ra Loại = Thu."""
    em = _email(
        "no-reply@vietcombank.com.vn",
        "Bien dong so du",
        "Số dư tài khoản 9876 vừa tăng 5,000,000 VND. "
        "Nội dung: CTY ABC chuyen luong thang 6. Số dư: 12,000,000 VND.",
    )
    bank = email_parser.identify_bank(em["sender"])
    tx = email_parser.parse_transaction(em, bank)

    assert tx is not None
    assert tx["amount"] == 5000000
    assert tx["transaction_type"] == "credit"
    assert "luong" in tx["description"].lower()


def test_parse_negative_amount_is_valid_debit():
    """BR-03: số tiền âm là DEBIT hợp lệ, lấy |amount|, KHÔNG được bỏ qua."""
    em = _email(
        "notify@tpbank.vn",
        "Bien dong so du",
        "Số tiền giao dịch: -1,500,000 VND. Nội dung: Chuyen tien di.",
    )
    bank = email_parser.identify_bank(em["sender"])
    tx = email_parser.parse_transaction(em, bank)

    assert tx is not None
    assert tx["amount"] == 1500000  # giá trị tuyệt đối
    assert tx["transaction_type"] == "debit"


def test_parse_zero_amount_skipped():
    """BR-03: |amount| = 0 → bỏ qua (trả về None)."""
    em = _email(
        "notify@acb.com.vn",
        "Thong bao",
        "Số tiền giao dịch: 0 VND.",
    )
    bank = email_parser.identify_bank(em["sender"])
    assert email_parser.parse_transaction(em, bank) is None


def test_parse_unparseable_returns_none():
    """BR-08: email không có số tiền → None để đi luồng fallback thủ công."""
    em = _email(
        "marketing@bidv.com.vn",
        "Uu dai mua he",
        "Chương trình khuyến mãi hè 2026 dành riêng cho bạn!",
    )
    bank = email_parser.identify_bank(em["sender"])
    assert email_parser.parse_transaction(em, bank) is None


def test_parse_dot_thousand_separator():
    """Số tiền kiểu VN '250.000 đ' phải hiểu là 250 nghìn."""
    em = _email(
        "no-reply@sacombank.com.vn",
        "Bien dong so du",
        "Tài khoản bị trừ số tiền: 250.000 VND. Nội dung: An trua.",
    )
    bank = email_parser.identify_bank(em["sender"])
    tx = email_parser.parse_transaction(em, bank)

    assert tx is not None
    assert tx["amount"] == 250000


def test_transaction_time_normalized():
    """Thời gian trong email dd/mm/yyyy → chuẩn hoá YYYY-MM-DD HH:MM."""
    em = _email(
        "no-reply@mbbank.com.vn",
        "Bien dong so du",
        "Tài khoản bị trừ 100,000 VND lúc 14:25 01/07/2026. Nội dung: Grab.",
    )
    bank = email_parser.identify_bank(em["sender"])
    tx = email_parser.parse_transaction(em, bank)

    assert tx is not None
    assert tx["transaction_time"] == "2026-07-01 14:25"


def test_parse_vcb_receipt_card_format():
    """Biên lai VCB 'QUA TÀI KHOẢN/THẺ' (chỉ có biên lai, không có biến động)
    phải bóc được số tiền từ 'Số tiền trích nợ' và tên người hưởng làm nội dung."""
    body = (
        "BIÊN LAI CHUYỂN TIỀN QUA TÀI KHOẢN/ THẺ\n(Payment Receipt)\n"
        "Ngày, giờ giao dịch\nTrans. Date, Time\n19:54 Thứ Ba 28/07/2026\n"
        "Tên người hưởng\nBeneficiary Name\nNGUYEN XUAN LUONG\n"
        "Tên ngân hàng hưởng\nBeneficiary Bank Name\nVietcombank\n"
        "Số tiền trích nợ\nDebit Amount\n95,000 VND\n"
        "Số tiền ghi có\nCredit Amount\n95,000 VND\n"
        "Số tiền phí\nCharge Amount\n0 VND\n"
        "Nội dung chuyển tiền\nDetails of Payment\nKOVQR 6S0DVV"
    )
    em = _email("vcbdigibank@info.vietcombank.com.vn",
                "Biên lai chuyển tiền qua tài khoản", body,
                received_at=datetime(2026, 7, 28, 19, 55))
    bank = email_parser.identify_bank(em["sender"])
    tx = email_parser.parse_transaction(em, bank)

    assert tx is not None
    assert tx["amount"] == 95000            # lấy 'trích nợ', không lấy phí 0đ
    assert tx["transaction_type"] == "debit"
    assert tx["description"] == "NGUYEN XUAN LUONG"
    assert tx["transaction_time"] == "2026-07-28 19:54"
    assert tx.get("is_receipt") is True


def test_receipt_helper_ignores_non_receipt():
    """_parse_receipt chỉ xử lý biên lai có 'trích nợ'; văn bản biến động thường → None
    (không can thiệp luồng parse bình thường, tránh bắt nhầm)."""
    assert email_parser._parse_receipt(
        "Tài khoản bị trừ 250,000 VND tại The Coffee House. Số dư: 2,000,000 VND."
    ) is None


def test_transaction_time_fallback_received_at():
    """Không có thời gian trong email → dùng thời điểm nhận email."""
    em = _email(
        "no-reply@mbbank.com.vn",
        "Bien dong so du",
        "Tài khoản bị trừ 100,000 VND. Nội dung: Grab.",
        received_at=datetime(2026, 7, 2, 12, 5),
    )
    bank = email_parser.identify_bank(em["sender"])
    tx = email_parser.parse_transaction(em, bank)

    assert tx is not None
    assert tx["transaction_time"] == "2026-07-02 12:05"
