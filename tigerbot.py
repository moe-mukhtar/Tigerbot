#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tiger Properties BOT (Telegram) – CSV version (PythonAnywhere-friendly)

Features:
- Admin uploads availability (CSV/XLSX) with caption:  availability
- Natural English queries: "2 br in jvc", "below 1 million", "today availability"
- Shows Cash / On-Handover / Post-Handover + Handover date
- Sends filtered CSV of the results
- Brochures: caption "brochure: <project>"
- Studies (selling points): caption "study: <project>"
- WhatsApp CTA button under results
- Auto-detects common column names across your sheets
"""

import os
import re
import io
from datetime import datetime
from pathlib import Path

import pandas as pd
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton, InputFile
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters, ContextTypes

# =========================
# CONFIG (hardcoded)
# =========================
BOT_TOKEN = "7573224430:AAH078Wr0_yfWaLQ2GK1CEV22RJdRQWtXhs"   # Your BotFather token
ADMIN_USERNAMES = {"Moemukhtar"}                                 # Your Telegram username (no @)
WHATSAPP_NUMBER = "971555277027"
BOT_NAME = "Tiger Properties BOT"

DATA_DIR = Path("data"); DATA_DIR.mkdir(parents=True, exist_ok=True)
BROCHURES_DIR = DATA_DIR / "brochures"; BROCHURES_DIR.mkdir(exist_ok=True)
STUDIES_DIR   = DATA_DIR / "studies";   STUDIES_DIR.mkdir(exist_ok=True)
AVAIL_CSV     = DATA_DIR / "availability.csv"   # inventory stored as CSV (PythonAnywhere-friendly)

# Column auto-detection (flexible names)
COLUMN_HINTS = {
    "project":     ["project", "project name", "tower", "building"],
    "area":        ["area", "community", "location"],
    "unit":        ["unit", "unit no", "unit number"],
    "type":        ["type", "unit type", "bedrooms", "br", "bed", "typology"],
    "size":        ["size", "net area", "area (sq", "sqft", "built-up", "bua"],
    "price_cash":  ["full cash", "cash", "cash price", "full cash payment", "24%"],
    "price_on":    ["on-handover", "on handover", "onhandover", "on ho"],
    "price_post":  ["post-handover", "post handover", "posthandover", "phpp", "post ho"],
    "handover":    ["handover", "handover date", "completion", "ready", "delivery"]
}

# ---------- Helpers ----------
def is_admin(update: Update) -> bool:
    u = update.effective_user
    return bool(u and (u.username or "").lower() in {x.lower() for x in ADMIN_USERNAMES})

def human_money(x):
    try:
        v = float(str(x).replace(",", "").replace(" ", ""))
    except Exception:
        return str(x)
    return f"AED {v/1_000_000:.2f}M" if v >= 1_000_000 else f"AED {int(v):,}"

def normalize_cols(df: pd.DataFrame) -> dict:
    low = [str(c).strip().lower() for c in df.columns]
    colmap = {}
    for key, hints in COLUMN_HINTS.items():
        found = None
        for i, name in enumerate(low):
            if any(h in name for h in hints):
                found = df.columns[i]
                break
        colmap[key] = found
    return colmap

def load_availability():
    if not AVAIL_CSV.exists():
        return pd.DataFrame(), {}
    df = pd.read_csv(AVAIL_CSV)
    return df, normalize_cols(df)

def whatsapp_kb():
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("Contact RM on WhatsApp", url=f"https://wa.me/{WHATSAPP_NUMBER}")]]
    )

def save_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)

def pick_price_col(colmap, df):
    for key in ("price_cash", "price_on", "price_post"):
        c = colmap.get(key)
        if c in df.columns:
            return c
    return None

# ---------- Query parsing & filtering ----------
def parse_query(q: str, df: pd.DataFrame, colmap: dict) -> dict:
    ql = q.lower()

    # Bedrooms
    bedroom = None
    if re.search(r"\b(studio|std)\b", ql):
        bedroom = "studio"
    m = re.search(r"\b([1-5])\s*br\b|\b([1-5])\s*bed", ql)
    if m:
        bedroom = (m.group(1) or m.group(2)) + "br"

    # Area
    area = None
    acol = colmap.get("area")
    if acol and acol in df.columns:
        # match by substring (case-insensitive)
        for a in set(df[acol].dropna().astype(str).str.lower()):
            if a and a in ql:
                area = a
                break

    # Price threshold
    price_limit = None
    m = re.search(r"(below|under|<=|<)\s*([\d\.,]+)\s*(m|million|k|000)?", ql)
    if m:
        num = float(m.group(2).replace(",", ""))
        unit = (m.group(3) or "").lower()
        if unit in ("m", "million"):
            num *= 1_000_000
        elif unit in ("k", "000"):
            num *= 1_000
        price_limit = num

    return {"bedroom": bedroom, "area": area, "price_limit": price_limit}

def filter_units(df: pd.DataFrame, colmap: dict, q: str) -> pd.DataFrame:
    if df.empty:
        return df
    parsed = parse_query(q, df, colmap)
    m = pd.Series(True, index=df.index)

    # type/bedroom
    tcol = colmap.get("type")
    if parsed["bedroom"] and tcol:
        m &= df[tcol].astype(str).str.lower().str.contains(parsed["bedroom"], na=False)

    # area/community
    acol = colmap.get("area")
    if parsed["area"] and acol:
        m &= df[acol].astype(str).str.lower().str.contains(parsed["area"], na=False)

    # price
    pcol = pick_price_col(colmap, df)
    if parsed["price_limit"] is not None and pcol:
        vals = pd.to_numeric(df[pcol].astype(str).str.replace(",", ""), errors="coerce")
        m &= vals <= parsed["price_limit"]

    return df[m].copy()

def preview_markdown(df: pd.DataFrame, colmap: dict, max_rows=10) -> str:
    if df.empty:
        return "_No matching units found._"

    cols, headers = [], []
    def add(key, title):
        c = colmap.get(key)
        if c and c in df.columns:
            cols.append(c); headers.append(title)

    add("project", "Project")
    add("unit", "Unit")
    add("type", "Type")
    add("size", "Size (sqft)")
    add("price_cash", "Cash")
    add("price_on", "On-HO")
    add("price_post", "Post-HO")
    add("handover", "Handover")

    if not cols:
        cols = list(df.columns)[:7]
        headers = [str(c) for c in cols]

    show = df[cols].head(max_rows).copy()

    # Format money
    for key in ("price_cash", "price_on", "price_post"):
        c = colmap.get(key)
        if c in show.columns:
            show[c] = show[c].map(human_money)

    # Format size as integer
    sc = colmap.get("size")
    if sc in show.columns:
        def fmt(x):
            try:
                return f"{float(str(x).replace(',', '')):.0f}"
            except:
                return x
        show[sc] = show[sc].map(fmt)

    header = " | ".join(headers)
    rows = [" | ".join(str(v) for v in show.loc[i, cols].tolist()) for i in show.index]
    return "`" + header + "`\n" + "\n".join("`" + r + "`" for r in rows)

def send_csv(df: pd.DataFrame, name: str, context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    b = io.BytesIO()
    df.to_csv(b, index=False)
    b.seek(0)
    context.bot.send_document(chat_id=chat_id, document=InputFile(b, filename=name))

# ---------- Handlers ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    txt = (
        f"Welcome to *{BOT_NAME}* 👋\n\n"
        "Ask me in normal English (even broken English):\n"
        "• show me today’s availability\n"
        "• 2 br in jvc\n"
        "• below 1 million\n"
        "• volga brochure\n"
        "• selling points of volga\n\n"
        "_For offers and bookings, contact RM on WhatsApp._"
    )
    await update.message.reply_text(txt, parse_mode="Markdown", reply_markup=whatsapp_kb())

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Admin uploads (send as *document* with caption):\n"
        "• availability  — CSV/XLSX with all units\n"
        "• brochure: <project>\n"
        "• study: <project>\n\n"
        "Users can ask: show availability, 2 br in jvc, under 1m, volga brochure, selling points of volga.",
        parse_mode="Markdown"
    )

async def upload_doc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return await update.message.reply_text("You are not authorized to upload files.")

    doc = update.message.document
    caption = (update.message.caption or "").strip().lower()
    if not doc:
        return

    file = await doc.get_file()
    data = await file.download_as_bytearray()

    # Availability import
    if caption == "availability":
        name = (doc.file_name or "").lower()
        try:
            if name.endswith(".xlsx") or name.endswith(".xls"):
                df = pd.read_excel(io.BytesIO(data))   # openpyxl installed via requirements
            else:
                df = pd.read_csv(io.BytesIO(data))
        except Exception as e:
            return await update.message.reply_text(f"Failed to read file: {e}")

        df.to_csv(AVAIL_CSV, index=False)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M")
        return await update.message.reply_text(f"✅ Availability imported: {len(df):,} rows (updated {ts}).")

    # Brochure upload
    m = re.match(r"brochure\s*:\s*(.+)", caption)
    if m:
        proj = re.sub(r"\s+", " ", m.group(1)).strip().lower()
        save_bytes(BROCHURES_DIR / f"{proj}.pdf", bytes(data))
        return await update.message.reply_text(f"✅ Brochure saved for: {proj.title()}")

    # Study upload
    m = re.match(r"study\s*:\s*(.+)", caption)
    if m:
        proj = re.sub(r"\s+", " ", m.group(1)).strip().lower()
        save_bytes(STUDIES_DIR / f"{proj}.pdf", bytes(data))
        return await update.message.reply_text(f"✅ Study saved for: {proj.title()}")

    return await update.message.reply_text("Add a caption:\n• availability\n• brochure: <project>\n• study: <project>")

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = (update.message.text or "").strip()
    low = q.lower()

    # Quick intents
    if "today" in low and "availability" in low:
        df, colmap = load_availability()
        if df.empty:
            return await update.message.reply_text("No availability uploaded yet.")
        await update.message.reply_text("Here is today’s availability (CSV attached).")
        send_csv(df, "availability.csv", context, update.effective_chat.id)
        return

    if "brochure" in low:
        proj = re.sub(r"[^\w\s-]", "", low.replace("brochure", "")).strip()
        if not proj:
            return await update.message.reply_text("Please specify the project name, e.g. *Volga brochure*.", parse_mode="Markdown")
        path = BROCHURES_DIR / f"{proj}.pdf"
        if path.exists():
            await update.message.reply_document(document=InputFile(path.open("rb"), filename=f"{proj}_brochure.pdf"))
        else:
            await update.message.reply_text(f"No brochure found for {proj.title()}.")
        return

    if "selling points" in low or low.startswith("why "):
        m = re.search(r"(selling points of|why (choose )?)(.*)", low)
        proj = m.group(3).strip().lower() if m else None
        if not proj:
            return await update.message.reply_text("Which project? e.g. *What are the selling points of Volga?*", parse_mode="Markdown")
        path = STUDIES_DIR / f"{proj}.pdf"
        if path.exists():
            await update.message.reply_text(
                f"*{proj.title()} — Key Selling Points*\n"
                "• Prime location\n• Fully furnished\n• Flexible post-handover plan\n• High ROI potential\n• Strong resale demand\n\n"
                "📎 Full study attached. For offers, contact RM on WhatsApp.",
                parse_mode="Markdown",
                reply_markup=whatsapp_kb()
            )
            await update.message.reply_document(document=InputFile(path.open("rb"), filename=f"{proj}_study.pdf"))
        else:
            await update.message.reply_text(f"I don't have a study for {proj.title()} yet. Upload with caption: `study: {proj}`", parse_mode="Markdown")
        return

    # General filtering
    df, colmap = load_availability()
    if df.empty:
        return await update.message.reply_text("No availability uploaded yet. (Admin: send file with caption `availability`)")

    filt = filter_units(df, colmap, low)
    if filt.empty:
        return await update.message.reply_text("No matching units found. Try another area / bed / price.")

    prev = preview_markdown(filt, colmap, max_rows=10)
    await update.message.reply_text(prev, parse_mode="Markdown")
    send_csv(filt, "filtered_units.csv", context, update.effective_chat.id)
    await update.message.reply_text("_For offers and bookings, contact RM on WhatsApp._", parse_mode="Markdown", reply_markup=whatsapp_kb())

# =========================
# MAIN (ApplicationBuilder — no Updater)
# =========================
def main():
    if not BOT_TOKEN:
        raise RuntimeError("Missing BOT_TOKEN")
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(MessageHandler(filters.Document.ALL, upload_doc))   # admin uploads
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()