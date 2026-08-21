"""
bot.py
Bot Telegram nhận tin nhắn chi tiêu và ghi vào Google Sheets.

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
from datetime import datetime, timezone, timedelta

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


class SensitiveDataFilter(logging.Filter):
    """Filter ẩn bot token khỏi log — phòng trường hợp token lọt vào record bất kỳ."""
    def filter(self, record):
        if BOT_TOKEN:
            msg = str(record.getMessage())
            if BOT_TOKEN in msg:
                record.msg = str(record.msg).replace(BOT_TOKEN, "***TOKEN***")
                if isinstance(record.args, tuple):
                    record.args = tuple(
                        str(a).replace(BOT_TOKEN, "***TOKEN***") if isinstance(a, str) else a
                        for a in record.args
                    )
                elif isinstance(record.args, dict):
                    record.args = {
                        k: str(v).replace(BOT_TOKEN, "***TOKEN***") if isinstance(v, str) else v
                        for k, v in record.args.items()
                    }
        return True


logger.addFilter(SensitiveDataFilter())

# Tắt log của httpx/httpcore để tránh ghi URL kèm token Telegram vào file log
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("telegram.vendor.ptb_urllib3.urllib3").setLevel(logging.WARNING)

# ─── Load biến môi trường ─────────────────────────────────────────────────────
load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
SPREADSHEET_ID = os.getenv("SPREADSHEET_ID", "")
SHEET_NAME = os.getenv("SHEET_NAME", "Chi tiêu")

# Múi giờ Việt Nam (dùng nhất quán toàn bộ bot)
VN_TZ = timezone(timedelta(hours=7))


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
    """/today - Xem tổng chi tiêu ngày hôm nay từ Google Sheets."""
    if update.effective_user.id != ALLOWED_USER_ID:
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return

    # Dùng giờ Việt Nam để tránh lọc sai ngày khi server chạy UTC
    today = datetime.now(VN_TZ).strftime("%Y-%m-%d")

    try:
        from sheets_writer import get_daily_summary

        total, rows_today = get_daily_summary(today, SPREADSHEET_ID, SHEET_NAME)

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

    except Exception as e:
        logger.error(f"Lỗi đọc Google Sheets: {e}")
        await update.message.reply_text("❌ Không thể đọc dữ liệu chi tiêu.")


async def send_daily_summary(context: ContextTypes.DEFAULT_TYPE):
    """Gửi tổng kết chi tiêu hàng ngày vào 23:00."""
    try:
        from sheets_writer import get_daily_summary, get_monthly_summary

        # Dùng giờ Việt Nam để tránh lọc sai ngày khi server chạy UTC
        now = datetime.now(VN_TZ)
        today_str = now.strftime("%Y-%m-%d")
        month_str = now.strftime("%B %Y")  # VD: March 2026

        # Lấy dữ liệu
        daily_total, rows_today = get_daily_summary(today_str, SPREADSHEET_ID, SHEET_NAME)
        income, monthly_expense, balance = get_monthly_summary(month_str, SPREADSHEET_ID, "Payment")

        detail = "\n".join(rows_today) if rows_today else "  Không có khoản chi nào trong ngày."

        msg = (
            f"📊 *TỔNG KẾT CHI TIÊU HÀNG NGÀY*\n"
            f"📅 Hôm nay: {today_str}\n\n"
            f"📝 *Chi tiết hôm nay:*\n{detail}\n\n"
            f"━━━━━━━━━━━━━━━\n"
            f"💰 *Tổng chi hôm nay:* {daily_total:,.0f}đ\n"
            f"📅 *Tổng chi tháng ({month_str}):* {monthly_expense:,.0f}đ\n"
            f"⚖️ *Dư nợ thu chi:* {balance:,.0f}đ\n"
        )
        await context.bot.send_message(chat_id=ALLOWED_USER_ID, text=msg, parse_mode="Markdown")
        logger.info("Đã gửi báo cáo tổng kết ngày thành công.")
    except Exception as e:
        logger.error(f"Lỗi khi gửi báo cáo ngày: {e}")


async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Xử lý tin nhắn chi tiêu."""
    user = update.effective_user

    # Chỉ cho phép user đã cấu hình
    if user.id != ALLOWED_USER_ID:
        logger.warning(f"Tin nhắn từ user không được phép: {user.id} (@{user.username})")
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return

    text = update.message.text.strip()
    lines = text.split("\n")

    # Dùng giờ Việt Nam
    now = datetime.now(VN_TZ)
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
                logger.error(f"Lỗi ghi Google Sheets: {e}")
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
                f"❌ *Có lỗi xảy ra (không thể ghi dữ liệu) hoặc sai định dạng:*\n{lines_fail}\n\n"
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

    # Lên lịch gửi báo cáo lúc 23:00 giờ Việt Nam (GMT+7)
    from datetime import time
    t = time(hour=23, minute=0, tzinfo=VN_TZ)
    app.job_queue.run_daily(send_daily_summary, time=t)

    logger.info("✅ Bot đã sẵn sàng, đang lắng nghe tin nhắn...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
