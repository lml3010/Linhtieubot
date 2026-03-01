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


def _load_credentials():
    """
    Load Google credentials.
    Ưu tiên: biến môi trường GOOGLE_CREDENTIALS_BASE64 (dùng cho Railway)
    Fallback: file credentials.json ở thư mục hiện tại (dùng khi chạy local)
    """
    creds_b64 = os.getenv("GOOGLE_CREDENTIALS_BASE64")
    if creds_b64:
        # Decode từ base64 và ghi ra file tạm thời
        creds_json = base64.b64decode(creds_b64).decode("utf-8")
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            f.write(creds_json)
            return Credentials.from_service_account_file(f.name, scopes=SCOPES)
    else:
        creds_path = os.path.join(os.path.dirname(__file__), "credentials.json")
        return Credentials.from_service_account_file(creds_path, scopes=SCOPES)



def _get_worksheet(spreadsheet_id: str, sheet_name: str):
    """Kết nối Google Sheets và lấy worksheet."""
    creds = _load_credentials()
    client = gspread.authorize(creds)

    spreadsheet = client.open_by_key(spreadsheet_id)

    # Lấy sheet theo tên, tạo mới nếu chưa có
    try:
        ws = spreadsheet.worksheet(sheet_name)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=sheet_name, rows=1000, cols=3)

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

    # Màu xen kẽ dòng
    all_rows = ws.get_all_values()
    next_row = len(all_rows) + 1
    is_even = next_row % 2 == 0
    row_bg = (
        {"red": 0.918, "green": 0.945, "blue": 0.984}  # xanh nhạt
        if is_even else
        {"red": 1, "green": 1, "blue": 1}               # trắng
    )

    ws.append_row([date_str, content, amount])

    # Định dạng dòng vừa thêm
    row_range = f"A{next_row}:C{next_row}"
    ws.format(row_range, {
        "backgroundColor": row_bg,
        "textFormat": {"fontSize": 11},
    })
    # Căn phải cột số tiền
    ws.format(f"C{next_row}", {
        "horizontalAlignment": "RIGHT",
        "numberFormat": {"type": "NUMBER", "pattern": '#,##0" đ"'},
    })

    print(f"[Sheets] Đã ghi: {date_str} | {content} | {amount:,.0f}đ")


if __name__ == "__main__":
    import os
    sid = os.getenv("SPREADSHEET_ID", "")
    if not sid:
        print("Thiếu SPREADSHEET_ID. Điền vào .env rồi chạy lại.")
    else:
        append_expense("2026-03-01 21:00", "Cafe sáng test", 25000, sid)
        print("✅ Test xong! Mở Google Sheet để kiểm tra.")
