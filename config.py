import os
import logging
from logging.handlers import RotatingFileHandler

# Core Server & Bot Settings
LOG_FILE_NAME = "bot.log"
PORT = int(os.environ.get("PORT", "8080"))
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))
ADMINS = [OWNER_ID] if OWNER_ID else []

# Required Credentials (Set in Render Environment Variables)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
DB_URI = os.environ.get("DATABASE_URI", "").strip()
DB_NAME = os.environ.get("DB_NAME", "axbi_uptime_pinger").strip()

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN environment variable is not set.")
if not DB_URI:
    raise ValueError("DATABASE_URI environment variable is not set.")

# Render Webhook Configuration
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").strip().rstrip("/")
WEBHOOK_PATH = os.environ.get("WEBHOOK_PATH", "/webhook").strip()
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()

# Force-Sub Bonus Configuration (Optional)
FSUB_CHANNEL_ID = int(os.environ.get("FSUB_CHANNEL_ID", "0"))
FSUB_CHANNEL_URL = os.environ.get("FSUB_CHANNEL_URL", "").strip()

# Monitor Limits & Pinger Engine Settings
FREE_MONITOR_LIMIT = int(os.environ.get("FREE_MONITOR_LIMIT", "2"))
FSUB_MONITOR_LIMIT = int(os.environ.get("FSUB_MONITOR_LIMIT", "5"))
PING_INTERVAL_MINUTES = int(os.environ.get("PING_INTERVAL_MINUTES", "10"))
PING_TIMEOUT_SECONDS = int(os.environ.get("PING_TIMEOUT_SECONDS", "15"))
MAX_CONSECUTIVE_FAILS = int(os.environ.get("MAX_CONSECUTIVE_FAILS", "50"))

# Media Efficiency (Telegram file_id only — never upload from disk)
START_BANNER_FILE_ID = os.environ.get("START_BANNER_FILE_ID", "").strip()

# Messages Configuration (Monochrome Small Caps Theme)
MESSAGES = {
    "START": (
        "<b>›› ʜᴇʏ {first}</b>\n\n"
        "<blockquote>"
        "◈ <b>24/7 ᴋᴇᴇᴘ-ᴀʟɪᴠᴇ ᴜᴘᴛɪᴍᴇ ᴘɪɴɢᴇʀ</b>\n"
        "▸ ᴀᴄᴛɪᴠᴇ ᴍᴏɴɪᴛᴏʀs : <code>{active} / {limit}</code>\n"
        "▸ sʏsᴛᴇᴍ sᴛᴀᴛᴜs : <code>ᴏɴʟɪɴᴇ ({interval}ᴍ ɪɴᴛᴇʀᴠᴀʟ)</code>"
        "</blockquote>\n"
        "› ᴛᴀᴘ ʙᴇʟᴏᴡ ᴛᴏ ᴀᴅᴅ ᴏʀ ᴍᴀɴᴀɢᴇ ʏᴏᴜʀ ᴜʀʟs."
    ),
    "ADD_URL_PROMPT": (
        "<b>›› ᴀᴅᴅ ᴍᴏɴɪᴛᴏʀ (1/2)</b>\n\n"
        "<blockquote>"
        "◈ ᴘᴀsᴛᴇ ʏᴏᴜʀ ᴘᴜʙʟɪᴄ <code>http://</code> ᴏʀ <code>https://</code> ᴜʀʟ.\n"
        "▸ sᴜᴘᴘᴏʀᴛs ʀᴇɴᴅᴇʀ, ᴋᴏʏᴇʙ, ʀᴀɪʟᴡᴀʏ & ᴘᴜʙʟɪᴄ ᴇɴᴅᴘᴏɪɴᴛs."
        "</blockquote>"
    ),
    "ADD_NAME_PROMPT": (
        "<b>›› ᴀᴅᴅ ᴍᴏɴɪᴛᴏʀ (2/2)</b>\n\n"
        "<blockquote>"
        "◈ ᴜʀʟ ᴠᴇʀɪꜰɪᴇᴅ.\n"
        "▸ ᴜʀʟ : <code>{url}</code>\n"
        "› sᴇɴᴅ ᴀ sʜᴏʀᴛ ᴘʀᴏᴊᴇᴄᴛ ɴᴀᴍᴇ (ᴍᴀx 32 ᴄʜᴀʀs)."
        "</blockquote>"
    ),
    "LIMIT_REACHED": (
        "<blockquote>✦ ᴍᴏɴɪᴛᴏʀ ʟɪᴍɪᴛ ʀᴇᴀᴄʜᴇᴅ</blockquote>\n\n"
        "▸ ᴄᴜʀʀᴇɴᴛ ʟɪᴍɪᴛ : <code>{active} / {limit}</code>\n"
        "› ᴊᴏɪɴ ᴏᴜʀ ᴄʜᴀɴɴᴇʟ ᴛᴏ ᴜɴʟᴏᴄᴋ <b>{fsub_limit}</b> ᴍᴏɴɪᴛᴏʀ sʟᴏᴛs."
    ),
    "ALERT_DOWN": (
        "<b>›› ✕ ᴍᴏɴɪᴛᴏʀ ᴅᴏᴡɴ</b>\n\n"
        "<blockquote>"
        "◈ <b>{name}</b>\n"
        "▸ ᴜʀʟ : <code>{url}</code>\n"
        "▸ sᴛᴀᴛᴜs : <code>{status}</code>\n"
        "▸ ᴛɪᴍᴇ : <code>{checked_at}</code>"
        "</blockquote>"
    ),
    "ALERT_RECOVERY": (
        "<b>›› ✓ ᴍᴏɴɪᴛᴏʀ ʀᴇᴄᴏᴠᴇʀᴇᴅ</b>\n\n"
        "<blockquote>"
        "◈ <b>{name}</b>\n"
        "▸ ᴜʀʟ : <code>{url}</code>\n"
        "▸ sᴛᴀᴛᴜs : <code>{status} ({latency} ᴍs)</code>\n"
        "▸ ᴛɪᴍᴇ : <code>{checked_at}</code>"
        "</blockquote>"
    ),
    "ALERT_AUTOPAUSED": (
        "<b>›› ✦ ᴍᴏɴɪᴛᴏʀ ᴀᴜᴛᴏ-ᴘᴀᴜsᴇᴅ</b>\n\n"
        "<blockquote>"
        "◈ <b>{name}</b>\n"
        "▸ ᴜʀʟ : <code>{url}</code>\n"
        "▸ ʀᴇᴀsᴏɴ : <code>{fails}+ ᴄᴏɴsᴇᴄᴜᴛɪᴠᴇ ꜰᴀɪʟᴜʀᴇs</code>\n"
        "› ʀᴇ-ᴇɴᴀʙʟᴇ ᴀɴʏᴛɪᴍᴇ ꜰʀᴏᴍ ◈ ᴍʏ ᴍᴏɴɪᴛᴏʀs."
        "</blockquote>"
    ),
}


def LOGGER(name: str, client_name: str = "axbi_pinger") -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        formatter = logging.Formatter(
            f"[%(asctime)s - %(levelname)s] - {client_name} - %(name)s - %(message)s",
            datefmt="%d-%b-%y %H:%M:%S",
        )
        file_handler = RotatingFileHandler(
            LOG_FILE_NAME, maxBytes=10_000_000, backupCount=3
        )
        file_handler.setFormatter(formatter)
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        logger.setLevel(logging.INFO)
        logger.addHandler(file_handler)
        logger.addHandler(stream_handler)
    return logger