"""
excel_writer.py
Xử lý việc ghi dữ liệu chi tiêu vào file Excel.
"""

import os
from datetime import datetime
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter


HEADERS = ["Ngày gửi tin", "Nội dung chi tiêu", "Số tiền chi tiêu"]


def _get_or_create_workbook(file_path: str, sheet_name: str):
    """Mở file Excel có sẵn hoặc tạo mới nếu chưa tồn tại."""
    if os.path.exists(file_path):
        wb = openpyxl.load_workbook(file_path)
        if sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
        else:
            ws = wb.create_sheet(title=sheet_name)
            _write_header(ws)
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = sheet_name
        _write_header(ws)

    return wb, ws


def _write_header(ws):
    """Ghi dòng tiêu đề với định dạng nổi bật."""
    header_fill = PatternFill(start_color="2E4057", end_color="2E4057", fill_type="solid")
    header_font = Font(name="Calibri", bold=True, color="FFFFFF", size=12)
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)

    thin_border = Border(
        left=Side(style="thin", color="FFFFFF"),
        right=Side(style="thin", color="FFFFFF"),
        top=Side(style="thin", color="FFFFFF"),
        bottom=Side(style="thin", color="FFFFFF"),
    )

    col_widths = [22, 40, 20]

    for col_idx, (header, width) in enumerate(zip(HEADERS, col_widths), start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align
        cell.border = thin_border
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.row_dimensions[1].height = 28


def _format_data_row(ws, row_idx: int):
    """Áp dụng định dạng cho dòng dữ liệu."""
    # Màu xen kẽ
    if row_idx % 2 == 0:
        fill = PatternFill(start_color="EAF1FB", end_color="EAF1FB", fill_type="solid")
    else:
        fill = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")

    data_font = Font(name="Calibri", size=11)
    thin_border = Border(
        left=Side(style="thin", color="CCCCCC"),
        right=Side(style="thin", color="CCCCCC"),
        top=Side(style="thin", color="CCCCCC"),
        bottom=Side(style="thin", color="CCCCCC"),
    )

    for col_idx in range(1, 4):
        cell = ws.cell(row=row_idx, column=col_idx)
        cell.fill = fill
        cell.font = data_font
        cell.border = thin_border

    # Căn giữa ngày
    ws.cell(row=row_idx, column=1).alignment = Alignment(horizontal="center", vertical="center")
    # Căn trái nội dung
    ws.cell(row=row_idx, column=2).alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    # Căn phải + định dạng số tiền
    amount_cell = ws.cell(row=row_idx, column=3)
    amount_cell.alignment = Alignment(horizontal="right", vertical="center")
    amount_cell.number_format = '#,##0 "đ"'

    ws.row_dimensions[row_idx].height = 22


def append_expense(date_str: str, content: str, amount: float, file_path: str, sheet_name: str = "Chi tiêu"):
    """
    Ghi một dòng chi tiêu mới vào file Excel.

    Args:
        date_str: Chuỗi ngày giờ (ví dụ: "2026-03-01 21:00")
        content: Nội dung chi tiêu
        amount: Số tiền chi tiêu
        file_path: Đường dẫn file Excel
        sheet_name: Tên sheet
    """
    wb, ws = _get_or_create_workbook(file_path, sheet_name)

    # Tìm dòng trống tiếp theo
    next_row = ws.max_row + 1

    # Ghi dữ liệu
    ws.cell(row=next_row, column=1, value=date_str)
    ws.cell(row=next_row, column=2, value=content)
    ws.cell(row=next_row, column=3, value=amount)

    # Định dạng dòng vừa ghi
    _format_data_row(ws, next_row)

    # Lưu file
    wb.save(file_path)
    print(f"[Excel] Đã ghi: {date_str} | {content} | {amount:,.0f}đ → {file_path}")


if __name__ == "__main__":
    # Test nhanh
    test_path = "./test_chi_tieu.xlsx"
    append_expense("2026-03-01 21:00", "Cafe sáng", 25000, test_path)
    append_expense("2026-03-01 12:30", "Ăn trưa văn phòng", 65000, test_path)
    append_expense("2026-03-01 18:00", "Grab về nhà", 45000, test_path)
    print("✅ Test xong! Mở file test_chi_tieu.xlsx để kiểm tra.")
