"""M-PESA statement summary bot (unofficial, not affiliated with Safaricom)."""
import asyncio
import io
import logging
import os
import random
import re
import time
from collections import Counter, defaultdict
from datetime import date

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      InputMediaPhoto, Update)
from telegram.error import NetworkError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # keeps the token out of logs

HELP = """📄 How to request your M-PESA statement

*334# method:
1. Dial *334#
2. My Account > M-PESA Statement
3. Request / Full Statement, then pick the period
4. Enter your email and M-PESA PIN

App method: open the M-PESA app > M-PESA Statements > choose dates > generate.

Then:
• Download the PDF from your email or app
• Here, tap the 📎 icon > File > Internal storage > Download, then tap your statement PDF
  (from email it is usually in Download; search "pdf" if you can't see it)
• Send the statement code from the SMS (NOT your M-PESA PIN). Some older statements use your ID number.

🔒 The file is processed in memory and not saved. Delete your messages afterwards if you like."""

ROW = re.compile(r"\b([A-Z0-9]{10})\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})")
MONEY = re.compile(r"-?\d{1,3}(?:,\d{3})*\.\d{2}")
COLORS = ["#aedca8", "#ffee99", "#d8daf0", "#33aa33"]


WAIT_SECONDS = 15
AD_LINKS = [
    "https://omg10.com/4/11326073",
    "https://uplcm.com/4/11936004",
    "https://uplcm.com/4/11338650",
    "https://uplcm.com/4/12553458",
    "https://uplcm.com/4/11672683",
    "https://uplcm.com/4/11782964",
    "https://uplcm.com/4/12403694",
    "https://uplcm.com/4/11338587",
    "https://uplcm.com/4/11311493",
]


class BadPassword(Exception):
    pass


def read_pdf(data, password):
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(password):
        raise BadPassword
    return "\n".join(p.extract_text() or "" for p in reader.pages)


def category(details):
    d = details.lower()
    if "funds received" in d:
        return "Send Money"
    if "deposit of funds" in d:
        return "Cash In"
    if "international" in d:
        return "International Transfer"
    if ("m-shwari withdraw" in d or "kcb m-pesa withdraw" in d or
            ("business payment from" in d and re.search(r"bank|sacco", d))):
        return "FSI Withdraw"
    if "overdraft" in d:
        return "Fuliza"
    if "business payment" in d:
        return "Business Payments"
    return "Other"


def out_category(details):
    d = details.lower()
    if "charge" in d:
        return "Charges"
    if "unit trust" in d or "ziidi" in d:
        return "Unit Trust Invest"
    if "pay bill" in d or "paybill" in d:
        return "Paybill"
    if "merchant payment" in d:
        return "Buy Goods"
    if "withdraw" in d and "agent" in d:
        return "Cash Withdrawal"
    if "airtime" in d or "bundle" in d:
        return "Airtime & Bundles"
    if "customer transfer" in d or "send money" in d:
        return "Send Money"
    return "Other"


def savings_name(details):
    d = details.lower()
    if "loan" in d or "charge" in d:
        return None
    for key, name in (("ziidi", "Ziidi"), ("unit trust", "Unit Trust"),
                      ("m-shwari", "M-Shwari"), ("kcb m-pesa", "KCB M-PESA")):
        if key in d:
            return name
    return None


def parse(text):
    txns, seen = [], set()
    rows = list(ROW.finditer(text))
    for i, m in enumerate(rows):
        end = rows[i + 1].start() if i + 1 < len(rows) else len(text)
        block = " ".join(text[m.end():end].split())
        status = re.search(r"\bcompleted\b", block, re.I)
        if not status:
            continue
        amounts = [float(x.replace(",", ""))
                   for x in MONEY.findall(block[status.end():])]
        moved = [x for x in amounts[:-1] if x]  # last one is the balance
        key = (m[1], block)
        if not moved or key in seen:
            continue
        seen.add(key)
        details = block[:status.start()] + block[status.end():]
        txns.append((m[2][:10], details, moved[0]))
    return txns


def total_by(pairs):
    totals = defaultdict(float)
    for name, value in pairs:
        totals[name] += value
    return totals


def rank(totals):
    items = sorted(((k, v) for k, v in totals.items() if k != "Other"),
                   key=lambda x: -x[1])[:3]
    rest = sum(totals.values()) - sum(v for _, v in items)
    if rest > 0.005:
        items.append(("Everything Else", rest))
    return items


def ksh(v):
    return f"KSh {v:,.0f}"


def card(title, headline, big, note="", rows=(), bg="#06402b"):
    """rows: (label, value text, share from 0 to 1)"""
    img = Image.new("RGB", (700, 500 + 110 * len(rows)), bg)
    d = ImageDraw.Draw(img)

    def text(x, y, s, size, fill="white", anchor="la"):
        font = ImageFont.load_default(size=size)
        while d.textlength(s, font=font) > 624 and size > 16:
            size -= 2
            font = ImageFont.load_default(size=size)
        d.text((x, y), s, font=font, fill=fill, anchor=anchor)

    text(38, 60, title, 28)
    text(38, 115, headline, 46)
    d.rounded_rectangle([30, 210, 670, 410], 24, "white")
    text(60, 240, big, 62, bg)
    text(60, 340, note, 26, "#333333")
    for i, (label, value, share) in enumerate(rows):
        y = 450 + 110 * i
        color = COLORS[i % 4]
        text(38, y, label, 28)
        text(652, y, value, 26, anchor="ra")
        d.rounded_rectangle([38, y + 50, 662, y + 68], 9, "#14291f")
        d.rounded_rectangle([38, y + 50, 38 + max(624 * share, 18), y + 68], 9, color)
    text(350, img.height - 30, "Unofficial summary of your uploaded statement",
         20, "white", "mm")
    out = io.BytesIO()
    img.save(out, "PNG")
    out.seek(0)
    return out


def bars(totals):
    whole = sum(totals.values())
    return [(n, f"{ksh(v)}  {v / whole:.0%}", v / whole) for n, v in rank(totals)]


def build_report(txns):
    """Returns (list of images, text summary)."""
    images, lines = [], ["📊 Your M-PESA summary"]
    money_in = [(category(d), v) for _, d, v in txns if v > 0]
    money_out = [(day, out_category(d), -v) for day, d, v in txns if v < 0]

    for label, data, bg, verb in (
            ("Money In", money_in, "#06402b", "Received"),
            ("Money Out", [(c, v) for _, c, v in money_out], "#1f7a34", "Sent")):
        if not data:
            continue
        total = sum(v for _, v in data)
        common = Counter(c for c, _ in data).most_common(1)[0][0]
        note = f"{len(data):,} transactions"
        images.append(card(f"M-PESA - {label}", f"{verb} in total", ksh(total),
                           f"{note}, mostly {common}", bg=bg))
        heading = "Where it came from" if verb == "Received" else "Where it went"
        images.append(card(f"M-PESA - {label}", heading, ksh(total),
                           note, bars(total_by(data)), bg))
        lines += ["", f"{verb}: {ksh(total)} ({note})", f"Most common: {common}"]
        lines += [f"• {n}: {v}" for n, v, _ in bars(total_by(data))]

    if money_in:
        kind, value = max(money_in, key=lambda x: x[1])
        images.append(card("M-PESA - Highest transaction", "Biggest money in",
                           ksh(value), kind))
        lines += ["", f"Biggest money in: {ksh(value)} ({kind})"]

    if money_out:
        days = total_by((day, v) for day, _, v in money_out)
        best = max(days, key=days.get)
        today = [(c, v) for day, c, v in money_out if day == best]
        counts = Counter(c for c, _ in today)
        rows = [(f"{n} ({counts[n]}x)", ksh(v), v / days[best]) for n, v in
                sorted(total_by(today).items(), key=lambda x: -x[1])[:3]]
        nice = date.fromisoformat(best).strftime("%A, %d %b %Y")
        images.append(card("M-PESA - Money Out", "Highest spending day",
                           ksh(days[best]), f"{nice}, {len(today)} transactions",
                           rows, "#1f7a34"))
        lines += ["", f"Highest spending day: {nice}, {ksh(days[best])}"]

    saved = total_by((savings_name(d), abs(v)) for _, d, v in txns if savings_name(d))
    if saved:
        total = sum(saved.values())
        images.append(card("Savings - Money moved", "Through your savings", ksh(total),
                           "moved in and out",
                           [(n, ksh(v), v / total) for n, v in saved.items()]))
        lines += ["", f"Savings moved in and out: {ksh(total)}"]
    return images, "\n".join(lines)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(HELP)


async def got_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if doc.file_size > 10 * 1024 * 1024:
        await update.message.reply_text("File too big (max 10 MB).")
        return
    context.user_data.clear()
    status = await update.message.reply_text("📥 PDF detected. Downloading, please wait...")
    for attempt in range(3):
        try:
            f = await doc.get_file(read_timeout=60)
            data = await f.download_as_bytearray(read_timeout=120, connect_timeout=30)
            break
        except NetworkError:  # includes TimedOut
            if attempt == 2:
                await status.edit_text("❌ Network is slow. Please upload the PDF again.")
                return
            await asyncio.sleep(3)
    context.user_data["pdf"] = bytes(data)
    await status.edit_text(
        "✅ PDF received.\n🔑 Now send the statement PIN/code from the SMS "
        "(not your M-PESA PIN).")


async def got_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = context.user_data.get("pdf")
    if not data:
        await update.message.reply_text(HELP)
        return
    password = update.message.text.strip()
    chat = update.effective_chat
    try:
        await update.message.delete()  # remove the code from the chat
    except Exception:
        pass
    status = await chat.send_message("⏳ Processing your statement, please wait...")
    try:
        txns = await asyncio.to_thread(lambda: parse(read_pdf(data, password)))
    except BadPassword:
        await status.edit_text("❌ Wrong code. Try again, or /start over.")
        return
    except Exception as e:
        logging.warning("PDF failed: %s", type(e).__name__)
        context.user_data.clear()
        await status.edit_text("❌ I couldn't read that PDF. Please upload it again.")
        return
    context.user_data.clear()
    if not txns:
        await status.edit_text("No transactions found. Is this a full M-PESA statement?")
        return
    context.user_data["result"] = build_report(txns)
    context.user_data["offered"] = time.monotonic()
    await status.edit_text(
        "✅ Your results are ready.\n1. Tap View ads to continue.\n2. Come back and tap Show my results.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📺 View ads to continue", url=next_ad(context, update.effective_user.id))],
            [InlineKeyboardButton("📊 Show my results", callback_data="show")]]))


def next_ad(context, user):
    """A random link, never the same one twice in a row for a user."""
    last = context.bot_data.setdefault("last_ad", {})
    link = random.choice([u for u in AD_LINKS if u != last.get(user)])
    last[user] = link
    return link


async def show_results(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    result = context.user_data.get("result")
    if not result:
        await query.answer("Results expired. Upload your PDF again.", show_alert=True)
        return
    # Telegram does not report link visits, so this only enforces a short wait
    if time.monotonic() - context.user_data["offered"] < WAIT_SECONDS:
        await query.answer("View the ad page first, then tap again in a few seconds.",
                           show_alert=True)
        return
    await query.answer()
    context.user_data.pop("result")  # stops a double tap sending twice
    images, report = result
    chat = update.effective_chat
    try:
        if len(images) > 1:
            await chat.send_media_group([InputMediaPhoto(i) for i in images])
        else:
            await chat.send_photo(images[0])
    except NetworkError:
        await chat.send_message("⚠️ Some images may not have arrived. Here is the text:")
    await chat.send_message("✅ Your summary is ready!\n\n" + report)
    await query.edit_message_reply_markup(None)


def main():
    app = (Application.builder().token(os.environ["BOT_TOKEN"])
           .connect_timeout(30).read_timeout(60).write_timeout(60).build())
    private = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler(["start", "help"], start, filters=private))
    app.add_handler(MessageHandler(private & filters.Document.PDF, got_pdf))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, got_text))
    app.add_handler(CallbackQueryHandler(show_results, pattern="^show$"))
    app.run_polling()


if __name__ == "__main__":
    main()
