import html
from datetime import datetime
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from config import LOGGER
from database import db

log = LOGGER(__name__)


# ============================================================
# NATIVE COLORED INLINE BUTTON BUILDER
# ============================================================
def styled_btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    """
    Telegram Bot API native colored button builder.
    style: "primary" (Blue) | "success" (Green) | "danger" (Red) | None (Neutral)
    """
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style in ("primary", "success", "danger"):
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


# ============================================================
# SAFE MESSAGE WRAPPERS
# ============================================================
async def safe_delete_message(bot: Bot, chat_id: int, message_id: Optional[int]) -> bool:
    if not message_id:
        return False
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
        return True
    except (TelegramBadRequest, TelegramForbiddenError):
        return False
    except Exception as e:
        log.warning(f"Unexpected delete error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_text(
    bot: Bot,
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    """
    In-place text edit wrapper. Returns True if edited or unchanged (MessageNotModified).
    Returns False if message is missing/photo-based so caller can re-anchor.
    """
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        return True
    except TelegramBadRequest as e:
        if "message is not modified" in str(e).lower():
            return True
        return False
    except TelegramForbiddenError:
        return False
    except Exception as e:
        log.warning(f"Unexpected edit_text error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_media(
    bot: Bot,
    chat_id: int,
    message_id: int,
    photo: str,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    """
    In-place photo+caption edit wrapper. Returns True if edited or unchanged.
    Returns False if message is text-only or deleted so caller can re-anchor.
    """
    try:
        media = InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML")
        await bot.edit_message_media(
            chat_id=chat_id,
            message_id=message_id,
            media=media,
            reply_markup=reply_markup,
        )
        return True
    except TelegramBadRequest as e:
        if "message is not modified" in str(e).lower():
            return True
        return False
    except TelegramForbiddenError:
        return False
    except Exception as e:
        log.warning(f"Unexpected edit_media error ({chat_id}/{message_id}): {e}")
        return False


# ============================================================
# ANCHOR MENU UX (ZERO CHAT CLUTTER — TEXT & PHOTO SUPPORT)
# ============================================================
async def send_anchor_menu(
    bot: Bot,
    user_id: int,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    user_msg_id: Optional[int] = None,
    photo: Optional[str] = None,
) -> Optional[Message]:
    """
    Deletes user's raw input message (if any) + previous menu message,
    sends the fresh menu (photo or text) at the bottom, and updates last_menu_msg_id.
    """
    if user_msg_id:
        await safe_delete_message(bot, chat_id, user_msg_id)

    old_menu_id = db.get_last_menu_msg_id(user_id)
    if old_menu_id:
        await safe_delete_message(bot, chat_id, old_menu_id)

    try:
        if photo:
            try:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=photo,
                    caption=text,
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                )
                await db.set_last_menu_msg_id(user_id, sent.message_id)
                return sent
            except TelegramBadRequest as photo_err:
                log.warning(f"Photo send failed, falling back to text: {photo_err}")

        sent = await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        await db.set_last_menu_msg_id(user_id, sent.message_id)
        return sent
    except TelegramForbiddenError:
        await db.mark_inactive(user_id, reason="blocked")
        return None
    except Exception as e:
        log.error(f"Failed to send anchor menu to {user_id}: {e}")
        return None


async def edit_or_anchor_menu(
    bot: Bot,
    user_id: int,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    message_id: Optional[int] = None,
    photo: Optional[str] = None,
) -> None:
    """
    Edits the current bottom menu in-place on button taps (supports both text and photo).
    Falls back to send_anchor_menu if the message type changed or was deleted.
    """
    target_id = message_id or db.get_last_menu_msg_id(user_id)
    if target_id:
        if photo:
            ok = await safe_edit_media(bot, chat_id, target_id, photo, text, reply_markup)
        else:
            ok = await safe_edit_text(bot, chat_id, target_id, text, reply_markup)

        if ok:
            if db.get_last_menu_msg_id(user_id) != target_id:
                await db.set_last_menu_msg_id(user_id, target_id)
            return

    await send_anchor_menu(bot, user_id, chat_id, text, reply_markup, photo=photo)


# ============================================================
# KEYBOARDS (UPTIME PINGER ONLY)
# ============================================================
def kb_home(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            styled_btn("＋ ᴀᴅᴅ ᴍᴏɴɪᴛᴏʀ", callback_data="add_monitor", style="primary"),
            styled_btn("◈ ᴍʏ ᴍᴏɴɪᴛᴏʀs", callback_data="my_monitors"),
        ]
    ]
    if is_admin:
        rows.append([styled_btn("✦ sᴇᴛᴛɪɴɢs", callback_data="settings")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_cancel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data="home", style="danger")]
        ]
    )


def kb_monitors_list(monitors: list[dict]) -> InlineKeyboardMarkup:
    rows = []
    for mon in monitors:
        glyph = "✓" if mon.get("is_active", False) else "✕"
        if mon.get("is_active") and mon.get("status") == "down":
            glyph = "✦"
        label = f"{glyph} {mon['name']}"
        rows.append([styled_btn(label, callback_data=f"mon:{mon['_id']}")])

    rows.append(
        [
            styled_btn("＋ ᴀᴅᴅ ᴍᴏɴɪᴛᴏʀ", callback_data="add_monitor", style="primary"),
            styled_btn("◂ ʙᴀᴄᴋ", callback_data="home"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_monitor_control(mon_id: str, is_active: bool) -> InlineKeyboardMarkup:
    if is_active:
        toggle_btn = styled_btn(
            "✓ ᴘɪɴɢɪɴɢ : ᴏɴ", callback_data=f"toggle:{mon_id}", style="success"
        )
    else:
        toggle_btn = styled_btn(
            "✕ ᴘᴀᴜsᴇᴅ", callback_data=f"toggle:{mon_id}", style="danger"
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                toggle_btn,
                styled_btn("↻ ᴘɪɴɢ ɴᴏᴡ", callback_data=f"ping:{mon_id}", style="primary"),
            ],
            [
                styled_btn("✕ ᴅᴇʟᴇᴛᴇ", callback_data=f"del:{mon_id}", style="danger"),
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="my_monitors"),
            ],
        ]
    )


# ============================================================
# MONITOR CARD FORMATTER
# ============================================================
def format_monitor_card(mon: dict) -> str:
    name = html.escape(mon.get("name", "Unnamed"))
    url = html.escape(mon.get("url", ""))
    is_active = mon.get("is_active", False)
    status = mon.get("status", "pending")
    code = mon.get("last_code")
    latency = mon.get("last_latency_ms")
    last_checked = mon.get("last_checked")

    if not is_active:
        state_text = "✕ ᴘᴀᴜsᴇᴅ"
    elif status == "up":
        state_text = "✓ ᴏɴʟɪɴᴇ"
    elif status == "down":
        state_text = "✕ ᴅᴏᴡɴ"
    else:
        state_text = "◈ ᴘᴇɴᴅɪɴɢ"

    code_text = str(code) if code is not None else "—"
    latency_text = f"{latency} ᴍs" if latency is not None else "—"

    if isinstance(last_checked, datetime):
        checked_text = last_checked.strftime("%d %b, %H:%M ᴜᴛᴄ")
    else:
        checked_text = "ɴᴏᴛ ᴄʜᴇᴄᴋᴇᴅ ʏᴇᴛ"

    return (
        f"<b>›› ◈ {name}</b>\n\n"
        f"<blockquote>"
        f"▸ ᴜʀʟ : <code>{url}</code>\n"
        f"▸ sᴛᴀᴛᴜs : <code>{state_text}</code>\n"
        f"▸ ʜᴛᴛᴘ ᴄᴏᴅᴇ : <code>{code_text}</code>\n"
        f"▸ ʟᴀᴛᴇɴᴄʏ : <code>{latency_text}</code>\n"
        f"▸ ʟᴀsᴛ ᴄʜᴇᴄᴋ : <code>{checked_text}</code>"
        f"</blockquote>"
    )