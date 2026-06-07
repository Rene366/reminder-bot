#!/usr/bin/env python3
"""
Telegram Reminder Bot - volledig knoppenmenu
Flow: typ afspraak → kies datum → kies tijd → kies hoe ver van tevoren
"""

import logging
import os
from dotenv import load_dotenv
load_dotenv()
import re
import sqlite3
from datetime import datetime, timedelta, date
from pathlib import Path

from dateparser.search import search_dates
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ContextTypes,
)

# ── CONFIG ────────────────────────────────────────────────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DB_PATH   = Path(__file__).parent / "reminders.db"

REMIND_OPTIONS = [
    ("⚡ 15 min voor",  15),
    ("🕐 30 min voor",  30),
    ("🕑 1 uur voor",   60),
    ("🕒 2 uur voor",  120),
    ("🕓 3 uur voor",  180),
    ("📅 1 dag voor", 1440),
]

TIMES = [
    "07:00","08:00","09:00","10:00",
    "11:00","12:00","13:00","14:00",
    "15:00","16:00","17:00","18:00",
    "19:00","20:00","21:00","22:00",
]

DAY_NL = ["Ma","Di","Wo","Do","Vr","Za","Zo"]
# ─────────────────────────────────────────────────────────────────────────────

logging.basicConfig(format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)


# ── DATABASE ──────────────────────────────────────────────────────────────────

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id    INTEGER NOT NULL,
                event_name TEXT    NOT NULL,
                event_dt   TEXT    NOT NULL,
                remind_dt  TEXT    NOT NULL,
                sent       INTEGER DEFAULT 0
            )
        """)

def save_reminder(chat_id, event_name, event_dt, remind_dt):
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute(
            "INSERT INTO reminders (chat_id, event_name, event_dt, remind_dt) VALUES (?,?,?,?)",
            (chat_id, event_name, event_dt.isoformat(), remind_dt.isoformat()),
        )
        return cur.lastrowid

def mark_sent(reminder_id):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE reminders SET sent=1 WHERE id=?", (reminder_id,))

def get_pending():
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(
            "SELECT id,chat_id,event_name,event_dt,remind_dt FROM reminders WHERE sent=0"
        ).fetchall()

def get_pending_for_chat(chat_id):
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(
            "SELECT event_name,event_dt,remind_dt FROM reminders "
            "WHERE chat_id=? AND sent=0 ORDER BY event_dt", (chat_id,)
        ).fetchall()

def clear_reminders(chat_id):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE reminders SET sent=1 WHERE chat_id=? AND sent=0", (chat_id,))


# ── NLP PARSER ────────────────────────────────────────────────────────────────

_TIME_FIX = [
    (re.compile(r'\b(\d{1,2})h(\d{2})\b', re.I), r'\1:\2'),
    (re.compile(r'\b(\d{1,2})h\b',         re.I), r'\1:00'),
]
_DATE_WORDS = re.compile(
    r'\b(at|on|next|this)\b'
    r'|\b\d{1,2}:\d{2}(\s*(am|pm))?\b'
    r'|\b\d{1,2}\s*(am|pm)\b'
    r'|\b(today|tomorrow|yesterday)\b'
    r'|\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b'
    r'|\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\s*\d{0,2}\b',
    re.I,
)
_HAS_TIME = re.compile(
    r'\b\d{1,2}:\d{2}\b|\b\d{1,2}\s*(am|pm)\b|\b\d{1,2}h\b', re.I
)

def _normalize(text):
    for p, r in _TIME_FIX:
        text = p.sub(r, text)
    return text

def _event_name(text, date_str=""):
    name = text.replace(date_str, ' ') if date_str else text
    name = _DATE_WORDS.sub(' ', name)
    name = re.sub(r'\s{2,}', ' ', name).strip(' ,;-')
    return name if name else text.strip()

def parse_message(text):
    """Returns (event_name, event_dt, has_time) or (event_name, None, False)."""
    normalized = _normalize(text)
    has_time   = bool(_HAS_TIME.search(text))
    now        = datetime.now()

    results = search_dates(
        normalized,
        settings={"PREFER_DATES_FROM": "future", "RETURN_AS_TIMEZONE_AWARE": False},
    )

    if not results:
        return _event_name(normalized), None, False

    date_str, parsed_dt = max(results, key=lambda r: len(r[0]))

    if parsed_dt <= now:
        candidate = parsed_dt + timedelta(days=1)
        parsed_dt = candidate if candidate > now else None

    event_name = _event_name(normalized, date_str)
    return event_name, parsed_dt, has_time


# ── KEYBOARDS ─────────────────────────────────────────────────────────────────

def date_keyboard():
    today = datetime.now().date()
    rows  = []

    # Rij 1: vandaag / morgen / overmorgen
    rows.append([
        InlineKeyboardButton("📅 Vandaag",    callback_data=f"date:{today.isoformat()}"),
        InlineKeyboardButton("📅 Morgen",     callback_data=f"date:{(today+timedelta(1)).isoformat()}"),
        InlineKeyboardButton("📅 Overmorgen", callback_data=f"date:{(today+timedelta(2)).isoformat()}"),
    ])

    # Rij 2-3: komende weekdagen (dag 3 t/m 9)
    week = []
    for i in range(3, 10):
        d = today + timedelta(i)
        week.append(InlineKeyboardButton(
            f"{DAY_NL[d.weekday()]} {d.strftime('%d/%m')}",
            callback_data=f"date:{d.isoformat()}"
        ))
    rows.append(week[:4])
    rows.append(week[4:])

    return InlineKeyboardMarkup(rows)

def time_keyboard():
    rows = []
    for i in range(0, len(TIMES), 4):
        rows.append([
            InlineKeyboardButton(t, callback_data=f"time:{t}")
            for t in TIMES[i:i+4]
        ])
    return InlineKeyboardMarkup(rows)

def remind_keyboard():
    rows = []
    for i in range(0, len(REMIND_OPTIONS), 2):
        rows.append([
            InlineKeyboardButton(label, callback_data=f"remind:{mins}")
            for label, mins in REMIND_OPTIONS[i:i+2]
        ])
    return InlineKeyboardMarkup(rows)


# ── REMINDER SENDER ───────────────────────────────────────────────────────────

async def fire_reminder(context: ContextTypes.DEFAULT_TYPE):
    d           = context.job.data
    event_dt    = datetime.fromisoformat(d["event_dt"])
    delta       = event_dt - datetime.now()
    total_s     = max(int(delta.total_seconds()), 0)
    h, rem      = divmod(total_s, 3600)
    m           = rem // 60
    time_left   = (f"in {h}h {m}m" if h else f"in {m} minuten") if (h or m) else "nu!"

    await context.bot.send_message(
        chat_id=d["chat_id"],
        text=(
            f"🔔 *Reminder:* {d['event_name']}\n"
            f"📅 {event_dt.strftime('%A, %d %b om %H:%M')} ({time_left})"
        ),
        parse_mode="Markdown",
    )
    mark_sent(d["reminder_id"])

def schedule_job(job_queue, reminder_id, chat_id, event_name, event_dt, remind_dt):
    run_at = remind_dt if remind_dt > datetime.now() else datetime.now() + timedelta(seconds=5)
    job_queue.run_once(
        fire_reminder, when=run_at,
        data={"chat_id": chat_id, "reminder_id": reminder_id,
              "event_name": event_name, "event_dt": event_dt.isoformat()},
        name=f"r_{reminder_id}",
    )


# ── HELPERS ───────────────────────────────────────────────────────────────────

async def show_date_picker(update_or_query, event_name, chat_id, context):
    context.user_data["pending"] = {"event_name": event_name, "chat_id": chat_id, "step": "date"}
    text = f"📌 *{event_name}*\n\n📅 Kies een datum:"
    if hasattr(update_or_query, 'message'):
        await update_or_query.message.reply_text(text, parse_mode="Markdown", reply_markup=date_keyboard())
    else:
        await update_or_query.edit_message_text(text, parse_mode="Markdown", reply_markup=date_keyboard())

async def show_time_picker(query, context):
    pending = context.user_data["pending"]
    pending["step"] = "time"
    event_name = pending["event_name"]
    date_str   = pending["date"]
    d          = datetime.fromisoformat(date_str)
    await query.edit_message_text(
        f"📌 *{event_name}*\n"
        f"📅 {d.strftime('%A, %d %b')}\n\n"
        f"🕐 Kies een tijdstip:",
        parse_mode="Markdown",
        reply_markup=time_keyboard(),
    )

async def show_remind_picker(query, context, event_dt: datetime):
    pending = context.user_data["pending"]
    pending["step"]     = "remind"
    pending["event_dt"] = event_dt.isoformat()
    event_name = pending["event_name"]
    await query.edit_message_text(
        f"📌 *{event_name}*\n"
        f"📅 {event_dt.strftime('%A, %d %b om %H:%M')}\n\n"
        f"🔔 Hoe ver van tevoren wil je een herinnering?",
        parse_mode="Markdown",
        reply_markup=remind_keyboard(),
    )


# ── BOT HANDLERS ──────────────────────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 *Hey! Ik ben jouw reminder bot.*\n\n"
        "Stuur me gewoon wat je wil onthouden:\n\n"
        "• `call tomorrow 18h with ozy` — ik herken datum & tijd automatisch\n"
        "• `call with ozy` — ik vraag je dan datum en tijd via knoppen\n\n"
        "/list — toon aankomende reminders\n"
        "/clear — verwijder alle reminders",
        parse_mode="Markdown",
    )

async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = get_pending_for_chat(update.message.chat_id)
    if not rows:
        await update.message.reply_text("📭 Geen aankomende reminders.")
        return
    lines = ["📋 *Jouw reminders:*\n"]
    for event_name, event_dt_str, remind_dt_str in rows:
        ed = datetime.fromisoformat(event_dt_str)
        rd = datetime.fromisoformat(remind_dt_str)
        lines.append(
            f"• *{event_name}*\n"
            f"  📅 {ed.strftime('%A, %d %b om %H:%M')}\n"
            f"  🔔 Reminder om {rd.strftime('%H:%M op %d %b')}"
        )
    await update.message.reply_text("\n\n".join(lines), parse_mode="Markdown")

async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_reminders(update.message.chat_id)
    await update.message.reply_text("🗑️ Alle reminders verwijderd.")

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text    = update.message.text.strip()
    chat_id = update.message.chat_id

    event_name, event_dt, has_time = parse_message(text)

    if event_dt and has_time:
        # Datum én tijd gevonden → direct naar remind-picker
        context.user_data["pending"] = {
            "event_name": event_name, "chat_id": chat_id,
            "event_dt": event_dt.isoformat(), "step": "remind",
        }
        await update.message.reply_text(
            f"📌 *{event_name}*\n"
            f"📅 {event_dt.strftime('%A, %d %b om %H:%M')}\n\n"
            f"🔔 Hoe ver van tevoren wil je een herinnering?",
            parse_mode="Markdown",
            reply_markup=remind_keyboard(),
        )
    elif event_dt:
        # Alleen datum gevonden → tijdspicker
        context.user_data["pending"] = {
            "event_name": event_name, "chat_id": chat_id,
            "date": event_dt.date().isoformat(), "step": "time",
        }
        await show_time_picker_direct(update, context, event_name, event_dt.date())
    else:
        # Geen datum/tijd → datumspicker
        await show_date_picker(update, event_name, chat_id, context)

async def show_time_picker_direct(update, context, event_name, d):
    context.user_data["pending"]["step"] = "time"
    await update.message.reply_text(
        f"📌 *{event_name}*\n"
        f"📅 {d.strftime('%A, %d %b') if hasattr(d,'strftime') else d}\n\n"
        f"🕐 Kies een tijdstip:",
        parse_mode="Markdown",
        reply_markup=time_keyboard(),
    )

async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data    = query.data
    pending = context.user_data.get("pending", {})
    step    = pending.get("step")

    # ── DATUM gekozen ─────────────────────────────────────────────────────────
    if data.startswith("date:"):
        chosen_date = data.split(":", 1)[1]
        pending["date"] = chosen_date
        await show_time_picker(query, context)

    # ── TIJD gekozen ──────────────────────────────────────────────────────────
    elif data.startswith("time:"):
        chosen_time = data.split(":", 1)[1]
        d_str = pending.get("date")
        if not d_str:
            await query.edit_message_text("❌ Iets ging fout. Stuur je reminder opnieuw.")
            return
        event_dt = datetime.fromisoformat(f"{d_str}T{chosen_time}:00")
        await show_remind_picker(query, context, event_dt)

    # ── REMINDER-INTERVAL gekozen ─────────────────────────────────────────────
    elif data.startswith("remind:"):
        minutes    = int(data.split(":", 1)[1])
        event_name = pending.get("event_name", "Afspraak")
        chat_id    = pending.get("chat_id", query.message.chat_id)
        event_dt_s = pending.get("event_dt")
        if not event_dt_s:
            await query.edit_message_text("❌ Iets ging fout. Stuur je reminder opnieuw.")
            return

        event_dt  = datetime.fromisoformat(event_dt_s)
        now       = datetime.now()
        remind_dt = event_dt - timedelta(minutes=minutes)
        if remind_dt <= now:
            remind_dt = now + timedelta(seconds=30)

        reminder_id = save_reminder(chat_id, event_name, event_dt, remind_dt)
        schedule_job(context.job_queue, reminder_id, chat_id, event_name, event_dt, remind_dt)
        context.user_data.pop("pending", None)

        label = next((l for l, m in REMIND_OPTIONS if m == minutes), f"{minutes} min voor")
        await query.edit_message_text(
            f"✅ *Reminder ingesteld!*\n\n"
            f"📌 {event_name}\n"
            f"📅 {event_dt.strftime('%A, %d %b om %H:%M')}\n"
            f"🔔 {label} → om {remind_dt.strftime('%H:%M op %d %b')}",
            parse_mode="Markdown",
        )


# ── STARTUP ───────────────────────────────────────────────────────────────────

async def post_init(application: Application):
    pending = get_pending()
    for rid, chat_id, event_name, event_dt_str, remind_dt_str in pending:
        event_dt  = datetime.fromisoformat(event_dt_str)
        remind_dt = datetime.fromisoformat(remind_dt_str)
        schedule_job(application.job_queue, rid, chat_id, event_name, event_dt, remind_dt)
    if pending:
        logger.info("Restored %d pending reminder(s).", len(pending))

def main():
    init_db()
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("list",  cmd_list))
    app.add_handler(CommandHandler("clear", cmd_clear))
    app.add_handler(CallbackQueryHandler(handle_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    logger.info("Bot draait!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
