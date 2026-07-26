import os
import json
import base64
import tempfile
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

HEADERS = ["Ngày gửi tin", "Nội dung chi tiêu", "Số tiền chi tiêu"]

# Sheet 'Giao dịch' thống nhất cho tính năng quét email (BRD mục 7.2)
TX_HEADERS = ["Ngày giờ", "Loại", "Nội dung", "Số tiền", "Nguồn", "Flag", "Email ID"]


def _load_credentials():
    """
    Load Google credentials.
    Ưu tiên: biến môi trường GOOGLE_CREDENTIALS_BASE64 (dùng cho Railway)
    Fallback: file credentials.json ở thư mục hiện tại (dùng khi chạy local)
    """
    creds_b64 = os.getenv("GOOGLE_CREDENTIALS_BASE64")
    if creds_b64:
        # Decode từ base64 và load trực tiếp từ dict JSON
        creds_json_str = base64.b64decode(creds_b64).decode("utf-8")
        creds_dict = json.loads(creds_json_str)
        return Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
    else:
        creds_path = os.path.join(os.path.dirname(__file__), "credentials.json")
        return Credentials.from_service_account_file(creds_path, scopes=SCOPES)



def _get_worksheet(spreadsheet_id: str, sheet_name: str, cols: int = 3):
    """Kết nối Google Sheets và lấy worksheet."""
    creds = _load_credentials()
    client = gspread.authorize(creds)

    spreadsheet = client.open_by_key(spreadsheet_id)

    # Lấy sheet theo tên, tạo mới nếu chưa có
    try:
        ws = spreadsheet.worksheet(sheet_name)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=sheet_name, rows=1000, cols=cols)

    return ws


def _ensure_header(ws):
    """Ghi header nếu sheet đang trống."""
    all_values = ws.get_all_values()
    if not all_values:
        ws.append_row(HEADERS)
        # Format header: in đậm + nền màu
        ws.format("A1:C1", {
            "backgroundColor": {"red": 0.18, "green": 0.25, "blue": 0.34},
            "textFormat": {
                "bold": True,
                "foregroundColor": {"red": 1, "green": 1, "blue": 1},
                "fontSize": 12,
            },
            "horizontalAlignment": "CENTER",
        })
        # Độ rộng cột
        ws.spreadsheet.batch_update({
            "requests": [
                {"updateDimensionProperties": {
                    "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
                    "properties": {"pixelSize": 180}, "fields": "pixelSize"
                }},
                {"updateDimensionProperties": {
                    "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": 1, "endIndex": 2},
                    "properties": {"pixelSize": 300}, "fields": "pixelSize"
                }},
                {"updateDimensionProperties": {
                    "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": 2, "endIndex": 3},
                    "properties": {"pixelSize": 160}, "fields": "pixelSize"
                }},
            ]
        })


def append_expense(date_str: str, content: str, amount: float,
                   spreadsheet_id: str, sheet_name: str = "Chi tiêu"):
    """
    Ghi một dòng chi tiêu mới vào Google Sheets.

    Args:
        date_str: Ngày giờ dạng chuỗi, ví dụ "2026-03-01 21:00"
        content: Nội dung chi tiêu
        amount: Số tiền
        spreadsheet_id: ID của Google Sheet (lấy từ URL)
        sheet_name: Tên sheet (tab)
    """
    ws = _get_worksheet(spreadsheet_id, sheet_name)
    _ensure_header(ws)

    # Đếm dòng theo cột A để tránh bị lệch khi sheet có dữ liệu ở cột khác
    col_a = ws.col_values(1)  # cột A (index 1)
    next_row = len(col_a) + 1
    is_even = next_row % 2 == 0
    row_bg = (
        {"red": 0.918, "green": 0.945, "blue": 0.984}  # xanh nhạt
        if is_even else
        {"red": 1, "green": 1, "blue": 1}               # trắng
    )

    # Ghi cố định vào cột A, B, C (tránh append_row tự nhảy sang cột khác)
    ws.update(f"A{next_row}:C{next_row}", [[date_str, content, amount]])

    # Định dạng dòng vừa thêm
    ws.format(f"A{next_row}:C{next_row}", {
        "backgroundColor": row_bg,
        "textFormat": {"fontSize": 11},
    })
    # Căn phải cột số tiền
    ws.format(f"C{next_row}", {
        "horizontalAlignment": "RIGHT",
        "numberFormat": {"type": "NUMBER", "pattern": '#,##0" đ"'},
    })

    print(f"[Sheets] Đã ghi: {date_str} | {content} | {amount:,.0f}đ")


def get_daily_summary(date_str: str, spreadsheet_id: str, sheet_name: str = "Chi tiêu"):
    """Lấy tổng chi tiêu và danh sách chi tiêu trong một ngày."""
    ws = _get_worksheet(spreadsheet_id, sheet_name)
    total = 0
    rows_today = []
    
    for row in ws.get_all_values()[1:]:  # bỏ header
        if len(row) >= 3 and row[0].startswith(date_str):
            try:
                amount = float(str(row[2]).replace(",", "").replace(" đ", ""))
                total += amount
                rows_today.append(f"  • {row[1]}: {amount:,.0f}đ")
            except ValueError:
                pass
                
    return total, rows_today


def get_monthly_summary(month_str: str, spreadsheet_id: str, sheet_name: str = "Payment"):
    """Lấy tổng thu, tổng chi và dư nợ của một tháng từ sheet Payment."""
    try:
        ws = _get_worksheet(spreadsheet_id, sheet_name)
    except Exception as e:
        print(f"Error accessing sheet {sheet_name}: {e}")
        return 0, 0, 0
        
    income = 0
    expense = 0
    balance = 0
    
    for row in ws.get_all_values()[1:]:
        if len(row) >= 9:
            # Cột F (index 5): Tháng (VD: "March 2026")
            # Cột G (index 6): Thu
            # Cột H (index 7): Chi
            # Cột I (index 8): Dư nợ
            if month_str.lower() in str(row[5]).lower():
                try:
                    income = float(str(row[6]).replace(",", "").replace(" đ", ""))
                except ValueError: pass
                try:
                    expense = float(str(row[7]).replace(",", "").replace(" đ", ""))
                except ValueError: pass
                try:
                    balance = float(str(row[8]).replace(",", "").replace(" đ", ""))
                except ValueError: pass
                break
                
    return income, expense, balance

# ─── Sheet 'Giao dịch' — tính năng quét email (BRD Email Scanner) ────────────

def _ensure_tx_header(ws):
    """Ghi header 7 cột cho sheet 'Giao dịch' nếu sheet đang trống."""
    all_values = ws.get_all_values()
    if not all_values:
        ws.append_row(TX_HEADERS)
        ws.format("A1:G1", {
            "backgroundColor": {"red": 0.18, "green": 0.25, "blue": 0.34},
            "textFormat": {
                "bold": True,
                "foregroundColor": {"red": 1, "green": 1, "blue": 1},
                "fontSize": 12,
            },
            "horizontalAlignment": "CENTER",
        })


def append_transaction(date_str: str, tx_type: str, content: str, amount: float,
                       source: str, flag: str, email_id: str,
                       spreadsheet_id: str, sheet_name: str = "Giao dịch"):
    """
    Ghi 1 giao dịch vào sheet 'Giao dịch' thống nhất (FR-05).

    Args:
        date_str: Ngày giờ giao dịch, ví dụ "2026-07-02 12:05"
        tx_type: "Chi" hoặc "Thu"
        content: Nội dung giao dịch
        amount: Số tiền (VND, giá trị tuyệt đối)
        source: Nguồn — tên ngân hàng hoặc "Thủ công"
        flag: "auto" (từ email) hoặc "manual" (nhập tay)
        email_id: Message-ID email để chống trùng (trống nếu nhập tay)
    """
    ws = _get_worksheet(spreadsheet_id, sheet_name, cols=7)
    _ensure_tx_header(ws)

    col_a = ws.col_values(1)
    next_row = len(col_a) + 1

    ws.update(f"A{next_row}:G{next_row}",
              [[date_str, tx_type, content, amount, source, flag, email_id]])

    ws.format(f"D{next_row}", {
        "horizontalAlignment": "RIGHT",
        "numberFormat": {"type": "NUMBER", "pattern": '#,##0" đ"'},
    })

    print(f"[Sheets] Đã ghi giao dịch: {date_str} | {tx_type} | {content} | {amount:,.0f}đ | {source} | {flag}")


def message_id_exists(email_id: str, spreadsheet_id: str,
                      sheet_name: str = "Giao dịch") -> bool:
    """
    Kiểm tra Message-ID đã tồn tại trong cột G chưa (dedup tầng 2, BR-02/AC-07).
    """
    if not email_id:
        return False
    ws = _get_worksheet(spreadsheet_id, sheet_name, cols=7)
    return email_id in ws.col_values(7)


def get_auto_transactions_today(date_prefix: str, spreadsheet_id: str,
                                sheet_name: str = "Giao dịch"):
    """
    Lấy giao dịch tự động (Flag='auto') trong ngày cho lệnh /auto_today (FR-07).

    Returns:
        (chi_rows, thu_rows, total_chi, total_thu)
    """
    ws = _get_worksheet(spreadsheet_id, sheet_name, cols=7)
    chi_rows, thu_rows = [], []
    total_chi, total_thu = 0.0, 0.0

    for row in ws.get_all_values()[1:]:
        if len(row) < 6 or not row[0].startswith(date_prefix):
            continue
        if row[5].strip().lower() != "auto":
            continue
        try:
            amount = float(str(row[3]).replace(",", "").replace(" đ", ""))
        except ValueError:
            continue
        source = row[4] or "?"
        line = f"  • [{row[1]}] {source} - {row[2]}: {amount:,.0f}đ"
        if row[1].strip().lower() == "thu":
            thu_rows.append(line)
            total_thu += amount
        else:
            chi_rows.append(line)
            total_chi += amount

    return chi_rows, thu_rows, total_chi, total_thu


if __name__ == "__main__":
    import os
    sid = os.getenv("SPREADSHEET_ID", "")
    if not sid:
        print("Thiếu SPREADSHEET_ID. Điền vào .env rồi chạy lại.")
    else:
        append_expense("2026-03-01 21:00", "Cafe sáng test", 25000, sid)
        print("✅ Test xong! Mở Google Sheet để kiểm tra.")
