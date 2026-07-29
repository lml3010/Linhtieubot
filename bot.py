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
from datetime import datetime, timezone, timedelta

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

from sheets_writer import (
    append_expense,
    append_transaction,
    message_id_exists,
    get_auto_transactions_today,
)
import email_parser
import email_scanner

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

# ─── Cấu hình quét email biến động số dư ─────────────────────────────────────
GMAIL_ADDRESS = os.getenv("GMAIL_ADDRESS", "").strip()
# App Password Google hiển thị dạng "xxxx xxxx xxxx xxxx" — bỏ khoảng trắng
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "")
TRANSACTION_SHEET_NAME = os.getenv("TRANSACTION_SHEET_NAME", "Giao dịch")
# Sheet chi tiêu chính (hiển thị cho người dùng). Giao dịch email được xác nhận
# sẽ ghi thẳng vào đây (cột A/B/C: Ngày giờ | Nội dung | Số tiền).
PAYMENT_SHEET_NAME = os.getenv("PAYMENT_SHEET_NAME", "Payment")
EMAIL_SCAN_ENABLED = bool(GMAIL_ADDRESS and GMAIL_APP_PASSWORD)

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
        "/help - Trợ giúp\n\n"
        "📧 *Quét email ngân hàng (tự động 12:00 & 22:00):*\n"
        "/scan_now - Quét email ngay\n"
        "/auto_today - Giao dịch tự động hôm nay\n"
        "/email_status - Trạng thái kết nối email\n"
        "/email_pause - Tạm dừng quét\n"
        "/email_resume - Bật lại quét"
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
        logger.error(f"Lỗi đọc Excel: {e}")
        await update.message.reply_text("❌ Không thể đọc file Excel.")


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


# ─── Quét email biến động số dư (BRD Email Scanner v1.3) ────────────────────

def _get_email_stats(bot_data):
    """Thống kê phiên quét theo ngày (reset khi sang ngày mới, giờ VN)."""
    today = datetime.now(VN_TZ).strftime("%Y-%m-%d")
    stats = bot_data.get("email_stats")
    if not stats or stats.get("date") != today:
        stats = {"date": today, "emails_processed": 0, "auto_written": 0}
        bot_data["email_stats"] = stats
    return stats


def _format_tx_message(tx: dict, position: int, total: int) -> str:
    """Tin nhắn xác nhận giao dịch theo format FR-06."""
    loai = "Chi" if tx["transaction_type"] == "debit" else "Thu"
    icon = "💸" if loai == "Chi" else "💰"
    lines = [
        f"📧 *Giao dịch mới từ email* ({position}/{total})",
        f"🏦 Nguồn: {tx['bank_name']}",
        f"{icon} Loại: *{loai}*",
        f"💵 Số tiền: *{tx['amount']:,.0f}đ*",
        f"📝 Nội dung: {tx['description']}",
    ]
    if tx.get("transaction_time"):
        lines.append(f"🕐 Thời gian: {tx['transaction_time']}")
    if tx.get("account_last4"):
        lines.append(f"💳 TK/Thẻ: ...{tx['account_last4']}")
    lines.append("\n❓ *Xác nhận ghi? Y = Lưu / N = Bỏ qua*")
    return "\n".join(lines)


async def _label_email_processed(message_id: str):
    """Gắn nhãn Bot-Processed (FR-09). Thất bại chỉ log, không chặn (AC-08)."""
    try:
        await asyncio.to_thread(
            email_scanner.mark_processed, GMAIL_ADDRESS, GMAIL_APP_PASSWORD, message_id
        )
    except Exception as e:
        logger.warning(f"Không gắn được nhãn Gmail cho {message_id}: {e}")


async def run_email_scan(context: ContextTypes.DEFAULT_TYPE) -> tuple:
    """
    Chạy 1 phiên quét email (FR-02, UC-01).

    Returns:
        (số email lấy về, số giao dịch mới chờ xác nhận)

    Raises:
        Exception nếu không kết nối / tìm kiếm Gmail được (caller lo retry).
    """
    bot_data = context.bot_data
    stats = _get_email_stats(bot_data)

    emails = await asyncio.to_thread(
        email_scanner.fetch_bank_emails, GMAIL_ADDRESS, GMAIL_APP_PASSWORD
    )
    bot_data["last_scan"] = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M")

    pending = bot_data.setdefault("pending_tx", [])
    new_count = 0

    # Chữ ký (số tiền, thời gian) của các giao dịch đã có trong phiên — dùng để
    # bỏ qua biên lai trùng với biến động của cùng 1 giao dịch (chống ghi 2 lần).
    batch_sigs = {(round(p["amount"]), p.get("transaction_time", "")) for p in pending}

    for em in emails:
        stats["emails_processed"] += 1
        msg_id = em.get("message_id", "")

        # Email đang chờ xác nhận rồi thì không hỏi lại
        if msg_id and any(p["message_id"] == msg_id for p in pending):
            continue

        bank = email_parser.identify_bank(em["sender"])
        tx = email_parser.parse_transaction(em, bank) if bank else None

        # Biên lai trùng số tiền + thời gian với 1 giao dịch đã có → bỏ qua
        # (VCB gửi cả 'biến động' lẫn 'biên lai' cho cùng 1 giao dịch).
        if tx is not None and tx.get("is_receipt"):
            sig = (round(tx["amount"]), tx.get("transaction_time", ""))
            if sig in batch_sigs:
                logger.info(f"[EmailScan] Bỏ qua biên lai trùng biến động cùng phiên: {msg_id}")
                await _label_email_processed(msg_id)
                continue

        if tx is None:
            # Luồng ngoại lệ E1 / BR-08: gửi tóm tắt để xử lý thủ công
            logger.warning(f"[EmailScan] UNKNOWN_SOURCE / parse thất bại: {msg_id} | {em.get('subject')}")
            snippet = (em.get("body") or "")[:300]
            await context.bot.send_message(
                chat_id=ALLOWED_USER_ID,
                text=(
                    "⚠️ *Không nhận ra định dạng email, vui lòng kiểm tra thủ công:*\n"
                    f"📮 Từ: `{em.get('sender')}`\n"
                    f"📋 Tiêu đề: {em.get('subject')}\n"
                    f"📄 Nội dung: {snippet}..."
                ),
                parse_mode="Markdown",
            )
            await _label_email_processed(msg_id)
            continue

        # Dedup tầng 2: Message-ID đã có trong Sheets (AC-07)
        try:
            exists = await asyncio.to_thread(
                message_id_exists, msg_id, SPREADSHEET_ID, TRANSACTION_SHEET_NAME
            )
        except Exception as e:
            logger.error(f"Lỗi kiểm tra dedup Sheets: {e}")
            exists = False
        if exists:
            logger.info(f"[EmailScan] Bỏ qua email trùng (đã có trong Sheets): {msg_id}")
            await _label_email_processed(msg_id)
            continue

        pending.append(tx)
        batch_sigs.add((round(tx["amount"]), tx.get("transaction_time", "")))
        new_count += 1

    # Gửi tin nhắn xác nhận cho từng giao dịch (FR-06)
    total = len(pending)
    for i, tx in enumerate(pending[-new_count:] if new_count else []):
        await context.bot.send_message(
            chat_id=ALLOWED_USER_ID,
            text=_format_tx_message(tx, total - new_count + i + 1, total),
            parse_mode="Markdown",
        )

    logger.info(f"[EmailScan] Phiên quét xong: {len(emails)} email, {new_count} giao dịch chờ xác nhận.")
    return len(emails), new_count


async def email_scan_job(context: ContextTypes.DEFAULT_TYPE):
    """Job quét email theo lịch 12:00 & 22:00 VN. Lỗi kết nối → retry 5 phút, tối đa 3 lần (FR-02)."""
    if not EMAIL_SCAN_ENABLED:
        return
    if context.bot_data.get("email_paused"):
        logger.info("[EmailScan] Đang tạm dừng (/email_pause), bỏ qua phiên quét.")
        return

    attempt = (context.job.data or {}).get("attempt", 0) if context.job else 0
    try:
        await run_email_scan(context)
    except Exception as e:
        logger.error(f"[EmailScan] Phiên quét lỗi (lần {attempt + 1}): {e}")
        if attempt < 3:
            context.job_queue.run_once(
                email_scan_job, when=300, data={"attempt": attempt + 1}
            )
        else:
            try:
                await context.bot.send_message(
                    chat_id=ALLOWED_USER_ID,
                    text="🚨 Không thể kết nối Gmail sau 3 lần thử. Bot sẽ quét lại ở phiên kế tiếp.",
                )
            except Exception:
                pass


async def _handle_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE, answer: str):
    """Xử lý phản hồi Y/N cho giao dịch đang chờ, theo thứ tự FIFO (FR-06)."""
    pending = context.bot_data.get("pending_tx", [])
    tx = pending[0]
    loai = "Chi" if tx["transaction_type"] == "debit" else "Thu"

    if answer == "y":
        date_str = tx.get("transaction_time") or datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M")
        try:
            await asyncio.to_thread(
                append_transaction,
                date_str, loai, tx["description"], tx["amount"],
                tx["bank_name"], "auto", tx["message_id"],
                SPREADSHEET_ID, TRANSACTION_SHEET_NAME,
            )
        except Exception as e:
            # E2: ghi Sheets thất bại → KHÔNG gắn nhãn để phiên sau thử lại
            logger.error(f"Lỗi ghi Sheets cho giao dịch email: {e}")
            pending.pop(0)
            await update.message.reply_text(
                "❌ Ghi Google Sheets thất bại. Giao dịch sẽ được quét lại ở phiên kế tiếp."
            )
            return

        # Ghi thẳng vào sheet Payment (sổ chi tiêu chính) — chỉ với khoản Chi.
        # Sheet 'Giao dịch' phía trên đóng vai trò sổ chống trùng nội bộ (Email ID)
        # nên ghi Payment lỗi KHÔNG chặn quy trình, chỉ log cảnh báo.
        if loai == "Chi":
            try:
                await asyncio.to_thread(
                    append_expense,
                    date_str, tx["description"], tx["amount"],
                    SPREADSHEET_ID, PAYMENT_SHEET_NAME,
                )
            except Exception as e:
                logger.error(
                    f"Lỗi ghi sheet Payment (đã lưu ở '{TRANSACTION_SHEET_NAME}'): {e}"
                )

        pending.pop(0)
        _get_email_stats(context.bot_data)["auto_written"] += 1
        await _label_email_processed(tx["message_id"])
        await update.message.reply_text(
            f"✅ *Đã lưu thành công:* [{loai}] {tx['description']} - {tx['amount']:,.0f}đ",
            parse_mode="Markdown",
        )
        logger.info(f"[EmailScan] Đã ghi (Y): {tx['message_id']} | {loai} | {tx['amount']:,.0f}đ")
    else:  # answer == "n" — BR-05: không ghi, không quét lại
        pending.pop(0)
        await _label_email_processed(tx["message_id"])
        await update.message.reply_text("🚫 Đã bỏ qua giao dịch này.")
        logger.info(f"[EmailScan] Người dùng từ chối (N): {tx['message_id']}")

    # Nhắc giao dịch kế tiếp nếu còn
    if pending:
        await update.message.reply_text(
            _format_tx_message(pending[0], 1, len(pending)), parse_mode="Markdown"
        )


async def scan_now_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/scan_now - quét email thủ công ngay lập tức (hỗ trợ test/vận hành)."""
    if update.effective_user.id != ALLOWED_USER_ID:
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return
    if not EMAIL_SCAN_ENABLED:
        await update.message.reply_text(
            "⚠️ Chưa cấu hình Gmail. Điền GMAIL_ADDRESS và GMAIL_APP_PASSWORD vào file .env."
        )
        return

    await update.message.reply_text("🔍 Đang quét email biến động số dư...")
    try:
        n_emails, n_new = await run_email_scan(context)
        if n_emails == 0:
            await update.message.reply_text("📭 Không có email ngân hàng mới.")
        elif n_new == 0:
            await update.message.reply_text(
                f"📬 Đã xử lý {n_emails} email, không có giao dịch mới cần xác nhận."
            )
    except Exception as e:
        logger.error(f"Lỗi /scan_now: {e}")
        await update.message.reply_text("❌ Không kết nối được Gmail. Kiểm tra lại App Password.")


async def email_status_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/email_status - trạng thái kết nối email (FR-08, UC-02)."""
    if update.effective_user.id != ALLOWED_USER_ID:
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return

    if not EMAIL_SCAN_ENABLED:
        await update.message.reply_text(
            "📧 *Trạng thái email:* Chưa cấu hình\n\n"
            "Cách kết nối:\n"
            "1. Bật 2-Step Verification cho Google Account\n"
            "2. Tạo App Password: https://myaccount.google.com/apppasswords\n"
            "3. Điền `GMAIL_ADDRESS` và `GMAIL_APP_PASSWORD` vào file .env\n"
            "4. Khởi động lại bot",
            parse_mode="Markdown",
        )
        return

    connected = await asyncio.to_thread(
        email_scanner.check_connection, GMAIL_ADDRESS, GMAIL_APP_PASSWORD
    )
    stats = _get_email_stats(context.bot_data)
    pending = context.bot_data.get("pending_tx", [])
    paused = context.bot_data.get("email_paused", False)

    msg = (
        f"📧 *TRẠNG THÁI QUÉT EMAIL*\n\n"
        f"🔌 Kết nối Gmail: {'✅ OK' if connected else '❌ Lỗi'}\n"
        f"▶️ Trạng thái: {'⏸ Tạm dừng' if paused else '🟢 Đang hoạt động'}\n"
        f"🕐 Lần quét gần nhất: {context.bot_data.get('last_scan', 'Chưa quét')}\n"
        f"📬 Email đã xử lý hôm nay: {stats['emails_processed']}\n"
        f"💾 Giao dịch tự động đã ghi hôm nay: {stats['auto_written']}\n"
        f"⏳ Giao dịch đang chờ xác nhận: {len(pending)}\n\n"
        f"🗓 Lịch quét: 12:00 và 22:00 hàng ngày (giờ VN)"
    )
    await update.message.reply_text(msg, parse_mode="Markdown")


async def auto_today_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/auto_today - danh sách giao dịch tự động ghi trong ngày (FR-07)."""
    if update.effective_user.id != ALLOWED_USER_ID:
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return

    today = datetime.now(VN_TZ).strftime("%Y-%m-%d")
    try:
        chi_rows, thu_rows, total_chi, total_thu = await asyncio.to_thread(
            get_auto_transactions_today, today, SPREADSHEET_ID, TRANSACTION_SHEET_NAME
        )
    except Exception as e:
        logger.error(f"Lỗi đọc sheet Giao dịch: {e}")
        await update.message.reply_text("❌ Không đọc được sheet 'Giao dịch'.")
        return

    if not chi_rows and not thu_rows:
        await update.message.reply_text(
            f"📅 Hôm nay ({today}) chưa có giao dịch tự động nào từ email."
        )
        return

    parts = [f"🤖 *Giao dịch tự động hôm nay ({today}):*\n"]
    if chi_rows:
        parts.append("💸 *Chi:*\n" + "\n".join(chi_rows))
    if thu_rows:
        parts.append("💰 *Thu:*\n" + "\n".join(thu_rows))
    parts.append(
        "━━━━━━━━━━━━━━━\n"
        f"💸 Tổng Chi: {total_chi:,.0f}đ\n"
        f"💰 Tổng Thu: {total_thu:,.0f}đ"
    )
    await update.message.reply_text("\n\n".join(parts), parse_mode="Markdown")


async def email_pause_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/email_pause - tạm dừng quét email (FR-08)."""
    if update.effective_user.id != ALLOWED_USER_ID:
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return
    context.bot_data["email_paused"] = True
    await update.message.reply_text("⏸ Đã tạm dừng quét email. Gõ /email_resume để quét lại.")


async def email_resume_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/email_resume - tiếp tục quét email (FR-08)."""
    if update.effective_user.id != ALLOWED_USER_ID:
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return
    context.bot_data["email_paused"] = False
    await update.message.reply_text("▶️ Đã bật lại quét email theo lịch 12:00 & 22:00.")


async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Xử lý tin nhắn chi tiêu thường."""
    user = update.effective_user

    # Chỉ cho phép user đã cấu hình
    if user.id != ALLOWED_USER_ID:
        logger.warning(f"Tin nhắn từ user không được phép: {user.id} (@{user.username})")
        await update.message.reply_text("⛔ Bạn không có quyền sử dụng bot này.")
        return

    text = update.message.text.strip()

    # Ưu tiên flow xác nhận Y/N nếu có giao dịch email đang chờ (FR-06, AC-04)
    if context.bot_data.get("pending_tx"):
        answer = text.lower()
        if answer in ("y", "n"):
            await _handle_confirmation(update, context, answer)
        else:
            await update.message.reply_text(
                "⏳ Có giao dịch từ email đang chờ xác nhận.\n"
                "Vui lòng trả lời *Y* để lưu hoặc *N* để bỏ qua.",
                parse_mode="Markdown",
            )
        return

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
    app.add_handler(CommandHandler("scan_now", scan_now_handler))
    app.add_handler(CommandHandler("email_status", email_status_handler))
    app.add_handler(CommandHandler("auto_today", auto_today_handler))
    app.add_handler(CommandHandler("email_pause", email_pause_handler))
    app.add_handler(CommandHandler("email_resume", email_resume_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, message_handler))

    # Lên lịch gửi báo cáo lúc 23:00 giờ Việt Nam (GMT+7)
    from datetime import time
    t = time(hour=23, minute=0, tzinfo=VN_TZ)
    app.job_queue.run_daily(send_daily_summary, time=t)

    # Lịch quét email biến động số dư: 12:00 và 22:00 giờ VN (BR-07)
    if EMAIL_SCAN_ENABLED:
        for hour in (12, 22):
            app.job_queue.run_daily(
                email_scan_job, time=time(hour=hour, minute=0, tzinfo=VN_TZ)
            )
        logger.info("   📧 Quét email: BẬT (12:00 & 22:00 giờ VN)")
    else:
        logger.info("   📧 Quét email: TẮT (chưa cấu hình GMAIL_ADDRESS / GMAIL_APP_PASSWORD)")

    logger.info("✅ Bot đã sẵn sàng, đang lắng nghe tin nhắn...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
