"""
bot.py
Bot Telegram nhận tin nhắn chi tiêu và ghi vào Excel.

Định dạng tin nhắn hợp lệ:
    cafe sáng 25000
    ăn trưa 85000
    grab về nhà 35000

Nhiều dòng trong 1 tin nhắn cũng được hỗ trợ.
"""

import asyncio
import logging
import os
import re
from datetime import datetime

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

from sheets_writer import append_expense

# ─── Cấu hình logging ────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(message)s",
    level=logging.INFO,
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("bot.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

# ─── Load biến môi trường ─────────────────────────────────────────────────────
load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
SPREADSHEET_ID = os.getenv("SPREADSHEET_ID", "")
SHEET_NAME = os.getenv("SHEET_NAME", "Chi tiêu")


# ─── Hàm parse tin nhắn ──────────────────────────────────────────────────────
def parse_expense_line(line: str):
    """
    Parse 1 dòng theo định dạng: <nội dung> <số tiền>
    Số tiền có thể là: 25000 | 25,000 | 25.000 | 25k | 25K

    Trả về (content, amount) nếu hợp lệ, ngược lại trả về None.
    """
    line = line.strip()
    if not line:
        return None

    # Regex: phần cuối là số tiền (có thể kèm k/K = nghìn)
    pattern = r"^(.+?)\s+([\d.,]+)\s*([kK]?)$"
    match = re.match(pattern, line)
    if not match:
        return None

    content = match.group(1).strip()
    amount_str = match.group(2).replace(",", "").replace(".", "")
    suffix = match.group(3)

    try:
        amount = float(amount_str)
        if suffix.lower() == "k":
            amount *= 1000
    except ValueError:
        return None

    if not content or amount <= 0:
        return None

    return content, amount


# ─── Handlers ────────────────────────────────────────────────────────────────
async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lệnh /start - hướng dẫn sử dụng."""
    if update.effective_user.id != ALLOWED_USER_ID:
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return

    guide = (
        "👋 *Chào mừng đến với Bot Chi Tiêu Cá Nhân!*\n\n"
        "📝 *Cách ghi chi tiêu:*\n"
        "Gửi tin nhắn theo định dạng:\n"
        "`<nội dung> <số tiền>`\n\n"
        "Ví dụ:\n"
        "`cafe sáng 25000`\n"
        "`ăn trưa văn phòng 85k`\n"
        "`grab về nhà 35,000`\n\n"
        "📌 Có thể gửi nhiều dòng trong 1 tin nhắn.\n\n"
        "⚙️ *Lệnh hỗ trợ:*\n"
        "/start - Hướng dẫn\n"
        "/today - Xem tổng chi tiêu hôm nay\n"
        "/help - Trợ giúp"
    )
    await update.message.reply_text(guide, parse_mode="Markdown")


async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lệnh /help."""
    await start_handler(update, context)


async def today_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/today - Xem tổng chi tiêu ngày hôm nay từ Excel."""
    if update.effective_user.id != ALLOWED_USER_ID:
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return

    today = datetime.now().strftime("%Y-%m-%d")
    total = 0
    rows_today = []

    try:
        import gspread
        from sheets_writer import _load_credentials
        
        creds = _load_credentials()
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(SPREADSHEET_ID)
        ws = spreadsheet.worksheet(SHEET_NAME)

        today = datetime.now().strftime("%Y-%m-%d")
        total = 0
        rows_today = []

        for row in ws.get_all_values()[1:]:  # bỏ header
            if len(row) >= 3 and row[0].startswith(today):
                try:
                    amount = float(str(row[2]).replace(",", "").replace(" đ", ""))
                    total += amount
                    rows_today.append(f"  • {row[1]}: {amount:,.0f}đ")
                except ValueError:
                    pass

        if not rows_today:
            await update.message.reply_text(f"📅 Hôm nay ({today}) chưa có chi tiêu nào được ghi.")
            return

        detail = "\n".join(rows_today)
        msg = (
            f"📅 *Chi tiêu hôm nay ({today}):*\n\n"
            f"{detail}\n\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 *Tổng: {total:,.0f}đ*"
        )
        await update.message.reply_text(msg, parse_mode="Markdown")

    except gspread.exceptions.SpreadsheetNotFound:
        await update.message.reply_text("❌ Không tìm thấy Google Sheet. Kiểm tra SPREADSHEET_ID trong .env")
    except FileNotFoundError:
        await update.message.reply_text("❌ Không tìm thấy file credentials.json")
    except Exception as e:
        logger.error(f"Lỗi đọc Excel: {e}")
        await update.message.reply_text("❌ Không thể đọc file Excel.")


async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Xử lý tin nhắn chi tiêu thường."""
    user = update.effective_user

    # Chỉ cho phép user đã cấu hình
    if user.id != ALLOWED_USER_ID:
        logger.warning(f"Tin nhắn từ user không được phép: {user.id} (@{user.username})")
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return

    text = update.message.text.strip()
    lines = text.split("\n")

    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d %H:%M")

    success_items = []
    failed_lines = []

    for line in lines:
        result = parse_expense_line(line)
        if result:
            content, amount = result
            try:
                append_expense(date_str, content, amount, SPREADSHEET_ID, SHEET_NAME)
                success_items.append((content, amount))
                logger.info(f"Đã ghi: {date_str} | {content} | {amount:,.0f}đ")
            except Exception as e:
                logger.error(f"Lỗi ghi Excel: {e}")
                failed_lines.append(f"{line} (lỗi ghi file)")
        else:
            if line.strip():
                failed_lines.append(line.strip())

    # Tạo phản hồi
    if success_items:
        lines_ok = "\n".join([f"  ✅ {c}: *{a:,.0f}đ*" for c, a in success_items])
        reply = f"💾 *Đã ghi {len(success_items)} khoản chi tiêu:*\n{lines_ok}"

        if failed_lines:
            lines_fail = "\n".join([f"  ❓ `{l}`" for l in failed_lines])
            reply += (
                f"\n\n⚠️ *Có lỗi với {len(failed_lines)} dòng sau*:\n{lines_fail}"
            )
    else:
        if failed_lines:
            lines_fail = "\n".join([f"  ❓ `{l}`" for l in failed_lines])
            reply = (
                f"❌ *Có lỗi xảy ra (không thể ghi dứ liệu) hoặc sai định dạng:*\n{lines_fail}\n\n"
                "📝 Hãy gửi theo dạng:\n"
                "`<nội dung> <số tiền>`\n\n"
                "Ví dụ:\n"
                "`cafe sáng 25000`\n"
                "`ăn trưa 85k`"
            )
        else:
            reply = (
                "❌ *Không nhận ra định dạng chi tiêu.*\n\n"
                "📝 Hãy gửi theo dạng:\n"
                "`<nội dung> <số tiền>`\n\n"
                "Ví dụ:\n"
                "`cafe sáng 25000`\n"
                "`ăn trưa 85k`"
            )

    await update.message.reply_text(reply, parse_mode="Markdown")


# ─── Main ─────────────────────────────────────────────────────────────────────
def main():
    if not BOT_TOKEN:
        logger.error("❌ Chưa cấu hình TELEGRAM_BOT_TOKEN trong file .env!")
        return

    if not SPREADSHEET_ID:
        logger.error("❌ Chưa cấu hình SPREADSHEET_ID trong file .env!")
        return

    logger.info(f"🚀 Bot đang khởi động...")
    logger.info(f"   User ID được phép: {ALLOWED_USER_ID}")
    logger.info(f"   Google Sheet ID: {SPREADSHEET_ID}")
    logger.info(f"   Sheet: {SHEET_NAME}")

    # Fix cho Python 3.10+ (không tự tạo event loop)
    asyncio.set_event_loop(asyncio.new_event_loop())

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_handler))
    app.add_handler(CommandHandler("help", help_handler))
    app.add_handler(CommandHandler("today", today_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, message_handler))

    logger.info("✅ Bot đã sẵn sàng nhận tin nhắn! (Ctrl+C để dừng)")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
