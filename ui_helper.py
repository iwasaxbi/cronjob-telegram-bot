import asyncio
import html
from datetime import datetime
from typing import Coroutine, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from config import LOGGER
from database import db

log = LOGGER(__name__)

# Strong-reference registry to prevent GC from dropping fire-and-forget tasks
background_tasks: set[asyncio.Task] = set()


def spawn_bg_task(coro: Coroutine) -> asyncio.Task:
    """Create a background task with a strong reference until completion."""
    task = asyncio.create_task(coro)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return task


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
    style: "primary" (Blue) | "danger" (Red) | None (Neutral)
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
# SAFE MESSAGE WRAPPERS (ZERO-FLICKER & CASE-INSENSITIVE GUARD)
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
        if "not modified" in str(e).lower():
            return True
        return False
    except TelegramForbiddenError:
        return False
    except Exception as e:
        log.warning(f"Unexpected edit_text error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_caption(
    bot: Bot,
    chat_id: int,
    message_id: int,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    """Fastest zero-flicker in-place edit when the banner photo stays the same."""
    try:
        await bot.edit_message_caption(
            chat_id=chat_id,
            message_id=message_id,
            caption=caption,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
        return True
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return True
        return False
    except TelegramForbiddenError:
        return False
    except Exception as e:
        log.warning(f"Unexpected edit_caption error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_media(
    bot: Bot,
    chat_id: int,
    message_id: int,
    photo: str,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    """Zero-flicker in-place photo swap (FSub -> Start or Random Pool rotation)."""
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
        if "not modified" in str(e).lower():
            return True
        return False
    except TelegramForbiddenError:
        return False
    except Exception as e:
        log.warning(f"Unexpected edit_media error ({chat_id}/{message_id}): {e}")
        return False


# ============================================================
# ANCHOR MENU UX (SEND-FIRST, BACKGROUND-DELETE — ZERO FLICKER)
# ============================================================
async def _cleanup_and_track_bg(
    bot: Bot,
    user_id: int,
    chat_id: int,
    new_msg_id: int,
    old_menu_id: Optional[int],
    user_msg_id: Optional[int],
) -> None:
    try:
        await db.set_last_menu_msg_id(user_id, new_msg_id)
    except Exception as e:
        log.warning(f"Background set_last_menu_msg_id failed for {user_id}: {e}")

    if old_menu_id and old_menu_id != new_msg_id:
        await safe_delete_message(bot, chat_id, old_menu_id)
    if user_msg_id:
        await safe_delete_message(bot, chat_id, user_msg_id)


async def send_anchor_menu(
    bot: Bot,
    user_id: int,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    user_msg_id: Optional[int] = None,
    photo: Optional[str] = None,
) -> Optional[Message]:
    old_menu_id = db.get_last_menu_msg_id(user_id)

    # If no new user message pushed the menu up, edit the existing anchor in place
    if user_msg_id is None and old_menu_id:
        ok = (
            await safe_edit_media(bot, chat_id, old_menu_id, photo, text, reply_markup)
            if photo
            else await safe_edit_text(bot, chat_id, old_menu_id, text, reply_markup)
        )
        if ok:
            return None

    # A new user message was sent (or in-place edit failed): send new menu FIRST,
    # then clean up old menu + user message in the background.
    try:
        sent: Optional[Message] = None
        if photo:
            try:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=photo,
                    caption=text,
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                )
            except TelegramBadRequest as photo_err:
                log.warning(f"Photo send failed, falling back to text: {photo_err}")

        if sent is None:
            sent = await bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="HTML",
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )

        spawn_bg_task(
            _cleanup_and_track_bg(
                bot, user_id, chat_id, sent.message_id, old_menu_id, user_msg_id
            )
        )
        return sent
    except TelegramForbiddenError:
        spawn_bg_task(db.mark_inactive(user_id, reason="blocked"))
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
    media_changed: bool = False,
) -> None:
    target_id = message_id or db.get_last_menu_msg_id(user_id)
    if target_id:
        if photo:
            if media_changed:
                ok = await safe_edit_media(bot, chat_id, target_id, photo, text, reply_markup)
            else:
                ok = await safe_edit_caption(bot, chat_id, target_id, text, reply_markup)
                if not ok:
                    ok = await safe_edit_media(bot, chat_id, target_id, photo, text, reply_markup)
        else:
            ok = await safe_edit_text(bot, chat_id, target_id, text, reply_markup)

        if ok:
            if db.get_last_menu_msg_id(user_id) != target_id:
                spawn_bg_task(db.set_last_menu_msg_id(user_id, target_id))
            return

    # Fallback: only delete & resend if edit genuinely failed (e.g. old msg / bad file_id)
    await send_anchor_menu(bot, user_id, chat_id, text, reply_markup, photo=photo)


# ============================================================
# KEYBOARDS (BLUE & RED THEME)
# ============================================================
def kb_home(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            styled_btn("＋ ᴀᴅᴅ ᴍᴏɴɪᴛᴏʀ", callback_data="add_monitor", style="primary"),
            styled_btn("◈ ᴍʏ ᴍᴏɴɪᴛᴏʀs", callback_data="my_monitors", style="primary"),
        ],
        [
            styled_btn("✦ ʜᴏᴡ ᴛᴏ ᴜsᴇ", callback_data="how_to_use", style="primary"),
            styled_btn("◈ ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟ", url="https://t.me/AxbiOfficial", style="primary"),
        ],
    ]
    if is_admin:
        rows.append([styled_btn("✦ sᴇᴛᴛɪɴɢs", callback_data="settings", style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_how_to_use() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("◂ ʙᴀᴄᴋ", callback_data="home")]
        ]
    )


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
            "✓ ᴘɪɴɢɪɴɢ : ᴏɴ", callback_data=f"toggle:{mon_id}", style="primary"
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


# ============================================================
# TELEGRAM MENU COMMANDS SYNC (DELETE + SET FORCE REFRESH)
# ============================================================
USER_BOT_COMMANDS = [
    BotCommand(command="start", description="Open 24/7 Uptime Pinger"),
    BotCommand(command="help", description="Show available commands"),
]

ADMIN_BOT_COMMANDS = [
    BotCommand(command="start", description="Open 24/7 Uptime Pinger"),
    BotCommand(command="admin", description="Open Settings Panel"),
    BotCommand(command="broadcast", description="Reply to broadcast to all users"),
    BotCommand(command="users", description="View user & monitor stats"),
    BotCommand(command="stats", description="View bot statistics"),
    BotCommand(command="ban", description="Ban a user by ID"),
    BotCommand(command="unban", description="Unban a user by ID"),
    BotCommand(command="setcmds", description="Force refresh menu commands"),
    BotCommand(command="help", description="Show available commands"),
]


async def sync_bot_commands(bot: Bot, target_user_id: Optional[int] = None) -> tuple[bool, int]:
    """
    If target_user_id is given -> refreshes menu commands for that specific user/admin.
    Otherwise -> clears & re-registers default + all admin chat scopes globally.
    """
    if target_user_id is not None:
        cmds = ADMIN_BOT_COMMANDS if db.is_admin(target_user_id) else USER_BOT_COMMANDS
        scope = BotCommandScopeChat(chat_id=target_user_id)
        try:
            await bot.delete_my_commands(scope=scope)
            await bot.set_my_commands(cmds, scope=scope)
            return True, 1
        except Exception as e:
            log.warning(f"Failed to sync commands for {target_user_id}: {e}")
            return False, 0

    default_ok = False
    try:
        await bot.delete_my_commands(scope=BotCommandScopeDefault())
        await bot.set_my_commands(USER_BOT_COMMANDS, scope=BotCommandScopeDefault())
        default_ok = True
    except Exception as e:
        log.warning(f"Failed to sync default commands: {e}")

    synced_admins = 0
    for admin_id in db.get_admins():
        scope = BotCommandScopeChat(chat_id=admin_id)
        try:
            await bot.delete_my_commands(scope=scope)
            await bot.set_my_commands(ADMIN_BOT_COMMANDS, scope=scope)
            synced_admins += 1
        except Exception as e:
            log.warning(f"Failed to sync admin commands for {admin_id}: {e}")

    return default_ok, synced_admins