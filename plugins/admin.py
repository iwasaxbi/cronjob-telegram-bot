import asyncio
import html
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from config import LOGGER, MESSAGES, OWNER_ID
from database import db
from ui_helper import edit_or_anchor_menu, send_anchor_menu, styled_btn, sync_bot_commands
log = LOGGER(__name__)
router = Router(name="admin")

_TEXT_LABELS = {
    "START": "sᴛᴀʀᴛ ᴛᴇxᴛ",
    "FSUB": "ꜰsᴜʙ ᴛᴇxᴛ",
    "ABOUT": "ᴀʙᴏᴜᴛ ᴛᴇxᴛ",
}

_PHOTO_LABELS = {
    "START_PHOTO": "sᴛᴀʀᴛ ɪᴍᴀɢᴇ",
    "FSUB_PHOTO": "ꜰsᴜʙ ɪᴍᴀɢᴇ",
}


class SettingsStates(StatesGroup):
    waiting_add_admin = State()
    waiting_rm_admin = State()
    waiting_photo = State()
    waiting_text = State()


# ============================================================
# INTERNAL HELPERS & KEYBOARDS (BLUE & RED THEME)
# ============================================================
def _status_badge(val: Optional[str]) -> str:
    return "✓ sᴇᴛ" if (val and str(val).strip()) else "✗ ɴᴏᴛ sᴇᴛ"


def _settings_photo() -> Optional[str]:
    return db.get_message("START_PHOTO") or None


def _kb_settings_main() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("✦ ꜰsᴜʙ ᴄʜᴀɴɴᴇʟs", callback_data="fsub:panel", style="primary"),
                styled_btn("◈ ᴀᴅᴍɪɴs", callback_data="admin:admins", style="primary"),
            ],
            [
                styled_btn("◈ ᴘʜᴏᴛᴏs", callback_data="admin:photos", style="primary"),
                styled_btn("◈ ᴛᴇxᴛs", callback_data="admin:texts", style="primary"),
            ],
            [
                styled_btn("◂ ʜᴏᴍᴇ", callback_data="home"),
            ],
        ]
    )


def _kb_admins_panel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("＋ ᴀᴅᴅ ᴀᴅᴍɪɴ", callback_data="admin:add_admin", style="primary"),
                styled_btn("✕ ʀᴇᴍᴏᴠᴇ ᴀᴅᴍɪɴ", callback_data="admin:rm_admin", style="danger"),
            ],
            [
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="settings"),
            ],
        ]
    )


def _kb_photos_panel() -> InlineKeyboardMarkup:
    has_start = bool(db.get_message("START_PHOTO"))
    has_fsub = bool(db.get_message("FSUB_PHOTO"))
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn(
                    "↻ ᴄʜᴀɴɢᴇ sᴛᴀʀᴛ" if has_start else "＋ sᴇᴛ sᴛᴀʀᴛ",
                    callback_data="admin:set_photo:START_PHOTO",
                    style="primary",
                ),
                styled_btn(
                    "↻ ᴄʜᴀɴɢᴇ ꜰsᴜʙ" if has_fsub else "＋ sᴇᴛ ꜰsᴜʙ",
                    callback_data="admin:set_photo:FSUB_PHOTO",
                    style="primary",
                ),
            ],
            [
                styled_btn(
                    "✕ ʀᴇᴍᴏᴠᴇ sᴛᴀʀᴛ",
                    callback_data="admin:rm_photo:START_PHOTO",
                    style="danger",
                ),
                styled_btn(
                    "✕ ʀᴇᴍᴏᴠᴇ ꜰsᴜʙ",
                    callback_data="admin:rm_photo:FSUB_PHOTO",
                    style="danger",
                ),
            ],
            [
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="settings"),
            ],
        ]
    )


def _kb_texts_panel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("◈ sᴛᴀʀᴛ ᴛᴇxᴛ", callback_data="admin:set_text:START", style="primary"),
                styled_btn("◈ ꜰsᴜʙ ᴛᴇxᴛ", callback_data="admin:set_text:FSUB", style="primary"),
            ],
            [
                styled_btn("◈ ᴀʙᴏᴜᴛ ᴛᴇxᴛ", callback_data="admin:set_text:ABOUT", style="primary"),
            ],
            [
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="settings"),
            ],
        ]
    )


def _kb_cancel(back_cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data=back_cb, style="danger")]
        ]
    )


async def _build_settings_text(bot: Bot) -> str:
    me = await bot.get_me()
    bot_username = f"@{me.username}" if me.username else "ʙᴏᴛ"

    fsub_channels = db.get_fsub_channels()
    total_fsub = len(fsub_channels)
    req_count = sum(1 for c in fsub_channels.values() if len(c) > 2 and c[2])
    timer_count = sum(1 for c in fsub_channels.values() if len(c) > 3 and c[3] > 0)

    admins_count = len(db.get_admins())

    start_msg = db.get_message("START") or MESSAGES.get("START")
    start_img = db.get_message("START_PHOTO")
    fsub_msg = db.get_message("FSUB") or MESSAGES.get("LIMIT_REACHED")
    fsub_img = db.get_message("FSUB_PHOTO")
    about_msg = db.get_message("ABOUT")

    return (
        f"<blockquote>✦ sᴇᴛᴛɪɴɢs ᴏꜰ {html.escape(bot_username)}</blockquote>\n\n"
        f"›› <b>ꜰsᴜʙ ᴄʜᴀɴɴᴇʟs :</b> <code>{total_fsub}</code> (ʀᴇǫᴜᴇsᴛ: {req_count}, ᴛɪᴍᴇʀ: {timer_count})\n"
        f"›› <b>ᴀᴅᴍɪɴs :</b> <code>{admins_count}</code>\n"
        f"›› <b>sᴛᴀʀᴛ ᴍᴇssᴀɢᴇ :</b> <code>{_status_badge(start_msg)}</code>\n"
        f"›› <b>sᴛᴀʀᴛ ɪᴍᴀɢᴇ :</b> <code>{_status_badge(start_img)}</code>\n"
        f"›› <b>ꜰsᴜʙ ᴍᴇssᴀɢᴇ :</b> <code>{_status_badge(fsub_msg)}</code>\n"
        f"›› <b>ꜰsᴜʙ ɪᴍᴀɢᴇ :</b> <code>{_status_badge(fsub_img)}</code>\n"
        f"›› <b>ᴀʙᴏᴜᴛ ᴍᴇssᴀɢᴇ :</b> <code>{_status_badge(about_msg)}</code>"
    )


def _build_admins_text() -> str:
    admin_ids = ", ".join(f"<code>{aid}</code>" for aid in db.get_admins())
    return (
        "<blockquote>✦ ᴀᴅᴍɪɴ sᴇᴛᴛɪɴɢs</blockquote>\n\n"
        f"<b>ᴀᴅᴍɪɴ ɪᴅs :</b> {admin_ids}\n\n"
        "<i>ᴜsᴇ ᴛʜᴇ ʙᴜᴛᴛᴏɴs ʙᴇʟᴏᴡ ᴛᴏ ᴀᴅᴅ ᴏʀ ʀᴇᴍᴏᴠᴇ ᴀᴅᴍɪɴs.</i>"
    )


def _build_photos_text() -> str:
    start_img = db.get_message("START_PHOTO")
    fsub_img = db.get_message("FSUB_PHOTO")
    return (
        "<blockquote>✦ ᴘʜᴏᴛᴏs sᴇᴛᴛɪɴɢs</blockquote>\n\n"
        f"›› <b>sᴛᴀʀᴛ ɪᴍᴀɢᴇ :</b> <code>{_status_badge(start_img)}</code>\n"
        f"›› <b>ꜰsᴜʙ ɪᴍᴀɢᴇ :</b> <code>{_status_badge(fsub_img)}</code>\n\n"
        "<i>sᴇɴᴅ ᴀ ᴛᴇʟᴇɢʀᴀᴍ ᴘʜᴏᴛᴏ ᴏʀ ɪᴍᴀɢᴇ ᴜʀʟ ᴛᴏ ᴜᴘᴅᴀᴛᴇ.</i>"
    )


def _build_texts_text() -> str:
    start_msg = db.get_message("START") or MESSAGES.get("START")
    fsub_msg = db.get_message("FSUB") or MESSAGES.get("LIMIT_REACHED")
    about_msg = db.get_message("ABOUT")
    return (
        "<blockquote>✦ ᴛᴇxᴛ ᴄᴏɴꜰɪɢᴜʀᴀᴛɪᴏɴ</blockquote>\n\n"
        f"›› <b>sᴛᴀʀᴛ :</b> <code>{_status_badge(start_msg)}</code>\n"
        f"›› <b>ꜰsᴜʙ :</b> <code>{_status_badge(fsub_msg)}</code>\n"
        f"›› <b>ᴀʙᴏᴜᴛ :</b> <code>{_status_badge(about_msg)}</code>\n\n"
        "<i>sᴇʟᴇᴄᴛ ᴀ ᴛᴇxᴛ ʙᴇʟᴏᴡ ᴛᴏ ᴄᴜsᴛᴏᴍɪᴢᴇ ᴏʀ ʀᴇsᴇᴛ.</i>"
    )


# ============================================================
# /help, /users, /stats, /ban, /unban, /broadcast COMMANDS
# ============================================================
@router.message(Command("help"))
async def cmd_help(message: Message):
    user = message.from_user
    if not user:
        return

    text = (
        "<blockquote>✦ ᴀᴠᴀɪʟᴀʙʟᴇ ᴄᴏᴍᴍᴀɴᴅs</blockquote>\n\n"
        "<b>▸ ᴜsᴇʀ ᴄᴏᴍᴍᴀɴᴅs</b>\n"
        "› <code>/start</code> — Open 24/7 Uptime Pinger\n"
        "› <code>/help</code> — Show this help menu"
    )

    if db.is_admin(user.id):
        text += (
            "\n\n<b>▸ ᴀᴅᴍɪɴ ᴄᴏᴍᴍᴀɴᴅs</b>\n"
            "› <code>/admin</code> — Open Settings Panel\n"
            "› <code>/broadcast</code> — Reply to a message to broadcast\n"
            "› <code>/users</code> | <code>/stats</code> — Bot &amp; monitor statistics\n"
            "› <code>/ban &lt;user_id&gt;</code> — Ban a user\n"
            "› <code>/unban &lt;user_id&gt;</code> — Unban a user"
        )

    await message.answer(text, parse_mode="HTML")


@router.message(Command("users", "stats"))

@router.message(Command("setcmds"))
async def cmd_setcmds(message: Message, bot: Bot):
    user = message.from_user
    if not user or not db.is_admin(user.id):
        return

    default_ok, synced_admins = await sync_bot_commands(bot)
    await sync_bot_commands(bot, target_user_id=user.id)

    await message.answer(
        "<blockquote>✓ ᴍᴇɴᴜ ᴄᴏᴍᴍᴀɴᴅs ʀᴇꜰʀᴇsʜᴇᴅ</blockquote>\n\n"
        f"▸ ᴅᴇꜰᴀᴜʟᴛ sᴄᴏᴘᴇ : <code>{'✓ ᴏᴋ' if default_ok else '✕ ꜰᴀɪʟᴇᴅ'}</code>\n"
        f"▸ ᴀᴅᴍɪɴs sʏɴᴄᴇᴅ : <code>{synced_admins}</code>\n\n"
        "<i>ɪꜰ ᴛʜᴇ ᴍᴇɴᴜ sᴛɪʟʟ sʜᴏᴡs ᴏʟᴅ ᴄᴏᴍᴍᴀɴᴅs, ʀᴇsᴛᴀʀᴛ ᴛʜᴇ ᴛᴇʟᴇɢʀᴀᴍ ᴀᴘᴘ ᴏɴᴄᴇ.</i>",
        parse_mode="HTML",
    )
async def cmd_stats(message: Message):
    user = message.from_user
    if not user or not db.is_admin(user.id):
        return

    users = await db.get_user_counts()
    mons = db.get_monitor_stats()
    up_count = max(0, mons["active"] - mons["down"])

    text = (
        "<blockquote>✦ ʙᴏᴛ &amp; ᴍᴏɴɪᴛᴏʀ sᴛᴀᴛs</blockquote>\n\n"
        "<b>▸ ᴜsᴇʀs</b>\n"
        f"◈ ᴛᴏᴛᴀʟ : <code>{users['total']}</code>\n"
        f"✓ ᴀᴄᴛɪᴠᴇ : <code>{users['active']}</code>\n"
        f"✕ ʙʟᴏᴄᴋᴇᴅ : <code>{users['inactive']}</code>\n\n"
        "<b>▸ ᴍᴏɴɪᴛᴏʀs</b>\n"
        f"◈ ᴛᴏᴛᴀʟ : <code>{mons['total']}</code>\n"
        f"✓ ᴀᴄᴛɪᴠᴇ : <code>{mons['active']}</code> (ᴜᴘ: {up_count} | ᴅᴏᴡɴ: {mons['down']})\n"
        f"✕ ᴘᴀᴜsᴇᴅ : <code>{mons['paused']}</code>"
    )
    await message.answer(text, parse_mode="HTML")


@router.message(Command("ban"))
async def cmd_ban(message: Message):
    user = message.from_user
    if not user or not db.is_admin(user.id):
        return

    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            "<b>›› ✕ ᴜsᴀɢᴇ :</b> <code>/ban &lt;user_id&gt;</code>",
            parse_mode="HTML",
        )
        return

    target_id = int(parts[1])
    if target_id == OWNER_ID or db.is_admin(target_id):
        await message.answer(
            "<b>›› ✕ ᴄᴀɴɴᴏᴛ ʙᴀɴ ᴏᴡɴᴇʀ ᴏʀ ᴀᴅᴍɪɴs.</b>",
            parse_mode="HTML",
        )
        return

    await db.ban_user(target_id)
    await message.answer(
        f"<b>›› ✓ ᴜsᴇʀ <code>{target_id}</code> ʜᴀs ʙᴇᴇɴ ʙᴀɴɴᴇᴅ.</b>",
        parse_mode="HTML",
    )


@router.message(Command("unban"))
async def cmd_unban(message: Message):
    user = message.from_user
    if not user or not db.is_admin(user.id):
        return

    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer(
            "<b>›› ✕ ᴜsᴀɢᴇ :</b> <code>/unban &lt;user_id&gt;</code>",
            parse_mode="HTML",
        )
        return

    target_id = int(parts[1])
    await db.unban_user(target_id)
    await message.answer(
        f"<b>›› ✓ ᴜsᴇʀ <code>{target_id}</code> ʜᴀs ʙᴇᴇɴ ᴜɴʙᴀɴɴᴇᴅ.</b>",
        parse_mode="HTML",
    )


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, bot: Bot):
    user = message.from_user
    if not user or not db.is_admin(user.id):
        return

    reply_msg = message.reply_to_message
    if not reply_msg:
        await message.answer(
            "<b>›› ✕ ʀᴇᴘʟʏ ᴛᴏ ᴀɴʏ ᴍᴇssᴀɢᴇ, ᴘʜᴏᴛᴏ, ᴏʀ ᴘᴏsᴛ ᴡɪᴛʜ <code>/broadcast</code>.</b>",
            parse_mode="HTML",
        )
        return

    target_users = await db.active_userbase()
    status_msg = await message.answer(
        f"<blockquote>◈ ʙʀᴏᴀᴅᴄᴀsᴛɪɴɢ ᴛᴏ <code>{len(target_users)}</code> ᴀᴄᴛɪᴠᴇ ᴜsᴇʀs...</blockquote>",
        parse_mode="HTML",
    )

    sent_count = 0
    blocked_count = 0
    failed_count = 0

    for target_id in target_users:
        try:
            await bot.copy_message(
                chat_id=target_id,
                from_chat_id=reply_msg.chat.id,
                message_id=reply_msg.message_id,
            )
            sent_count += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 0.5)
            try:
                await bot.copy_message(
                    chat_id=target_id,
                    from_chat_id=reply_msg.chat.id,
                    message_id=reply_msg.message_id,
                )
                sent_count += 1
            except Exception:
                failed_count += 1
        except TelegramForbiddenError:
            await db.mark_inactive(target_id, reason="blocked")
            blocked_count += 1
        except Exception as e:
            log.warning(f"Broadcast failed for {target_id}: {e}")
            failed_count += 1

        await asyncio.sleep(0.05)

    report = (
        "<blockquote>✓ ʙʀᴏᴀᴅᴄᴀsᴛ ᴄᴏᴍᴘʟᴇᴛᴇ</blockquote>\n\n"
        f"◈ ᴛᴏᴛᴀʟ ᴜsᴇʀs : <code>{len(target_users)}</code>\n"
        f"✓ sᴇɴᴛ : <code>{sent_count}</code>\n"
        f"✕ ʙʟᴏᴄᴋᴇᴅ : <code>{blocked_count}</code>\n"
        f"✦ ꜰᴀɪʟᴇᴅ : <code>{failed_count}</code>"
    )
    try:
        await status_msg.edit_text(report, parse_mode="HTML")
    except Exception:
        await message.answer(report, parse_mode="HTML")


# ============================================================
# /admin COMMAND & MAIN SETTINGS PANEL
# ============================================================
@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, bot: Bot):
    user = message.from_user
    if not user or not db.is_admin(user.id):
        return

    await state.clear()
    text = await _build_settings_text(bot)
    await send_anchor_menu(
        bot=bot,
        user_id=user.id,
        chat_id=message.chat.id,
        text=text,
        reply_markup=_kb_settings_main(),
        user_msg_id=message.message_id,
        photo=_settings_photo(),
    )


@router.callback_query(F.data.in_({"settings", "admin:panel"}))
async def cb_settings_panel(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not db.is_admin(user_id):
        await callback.answer("✗ ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)
        return

    await callback.answer()
    await state.clear()
    text = await _build_settings_text(bot)
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=_kb_settings_main(),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


# ============================================================
# MULTI-ADMIN MANAGEMENT (OWNER ONLY)
# ============================================================
@router.callback_query(F.data == "admin:admins")
async def cb_admins_panel(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if user_id != OWNER_ID:
        await callback.answer("✗ ᴏɴʟʏ ᴏᴡɴᴇʀ ᴄᴀɴ ᴍᴀɴᴀɢᴇ ᴀᴅᴍɪɴs.", show_alert=True)
        return

    await callback.answer()
    await state.clear()
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=_build_admins_text(),
        reply_markup=_kb_admins_panel(),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.callback_query(F.data == "admin:add_admin")
async def cb_add_admin(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if user_id != OWNER_ID:
        await callback.answer("✗ ᴏɴʟʏ ᴏᴡɴᴇʀ ᴄᴀɴ ᴀᴅᴅ ᴀᴅᴍɪɴs.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(SettingsStates.waiting_add_admin)
    prompt = (
        "<blockquote>＋ ᴀᴅᴅ ᴀᴅᴍɪɴ</blockquote>\n\n"
        "▸ sᴇɴᴅ ᴜsᴇʀ ɪᴅ(s) sᴇᴘᴀʀᴀᴛᴇᴅ ʙʏ sᴘᴀᴄᴇ.\n"
        "› ᴇxᴀᴍᴘʟᴇ : <code>123456789 987654321</code>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=prompt,
        reply_markup=_kb_cancel("admin:admins"),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.message(SettingsStates.waiting_add_admin)
async def msg_add_admin(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    if user_id != OWNER_ID:
        await state.clear()
        return

    tokens = (message.text or "").strip().split()
    added = 0
    for token in tokens:
        if token.isdigit():
            if await db.add_admin(int(token)):
                added += 1

    await state.clear()
    note = f"✓ ᴀᴅᴅᴇᴅ <code>{added}</code> ɴᴇᴡ ᴀᴅᴍɪɴ(s).\n\n" if added else ""
    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=note + _build_admins_text(),
        reply_markup=_kb_admins_panel(),
        user_msg_id=message.message_id,
        photo=_settings_photo(),
    )


@router.callback_query(F.data == "admin:rm_admin")
async def cb_rm_admin(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if user_id != OWNER_ID:
        await callback.answer("✗ ᴏɴʟʏ ᴏᴡɴᴇʀ ᴄᴀɴ ʀᴇᴍᴏᴠᴇ ᴀᴅᴍɪɴs.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(SettingsStates.waiting_rm_admin)
    prompt = (
        "<blockquote>✕ ʀᴇᴍᴏᴠᴇ ᴀᴅᴍɪɴ</blockquote>\n\n"
        "▸ sᴇɴᴅ ᴀᴅᴍɪɴ ᴜsᴇʀ ɪᴅ(s) sᴇᴘᴀʀᴀᴛᴇᴅ ʙʏ sᴘᴀᴄᴇ.\n"
        "› ᴏᴡɴᴇʀ ɪᴅ ᴄᴀɴɴᴏᴛ ʙᴇ ʀᴇᴍᴏᴠᴇᴅ."
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=prompt,
        reply_markup=_kb_cancel("admin:admins"),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.message(SettingsStates.waiting_rm_admin)
async def msg_rm_admin(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    if user_id != OWNER_ID:
        await state.clear()
        return

    tokens = (message.text or "").strip().split()
    removed = 0
    for token in tokens:
        if token.isdigit():
            if await db.remove_admin(int(token)):
                removed += 1

    await state.clear()
    note = f"✓ ʀᴇᴍᴏᴠᴇᴅ <code>{removed}</code> ᴀᴅᴍɪɴ(s).\n\n" if removed else ""
    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=note + _build_admins_text(),
        reply_markup=_kb_admins_panel(),
        user_msg_id=message.message_id,
        photo=_settings_photo(),
    )


# ============================================================
# DYNAMIC PHOTOS MANAGEMENT
# ============================================================
@router.callback_query(F.data == "admin:photos")
async def cb_photos_panel(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not db.is_admin(user_id):
        await callback.answer("✗ ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)
        return

    await callback.answer()
    await state.clear()
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=_build_photos_text(),
        reply_markup=_kb_photos_panel(),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.callback_query(F.data.startswith("admin:set_photo:"))
async def cb_set_photo(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not db.is_admin(user_id):
        await callback.answer("✗ ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)
        return

    key = callback.data.split(":")[-1]
    if key not in _PHOTO_LABELS:
        await callback.answer("✗ Invalid photo key.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(SettingsStates.waiting_photo)
    await state.update_data(photo_key=key)

    prompt = (
        f"<blockquote>✦ sᴇᴛ {_PHOTO_LABELS[key]}</blockquote>\n\n"
        "▸ sᴇɴᴅ ᴀ ᴘʜᴏᴛᴏ ᴅɪʀᴇᴄᴛʟʏ ᴏʀ ᴀɴ <code>http://</code> / <code>https://</code> ɪᴍᴀɢᴇ ᴜʀʟ."
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=prompt,
        reply_markup=_kb_cancel("admin:photos"),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.message(SettingsStates.waiting_photo)
async def msg_receive_photo(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    if not db.is_admin(user_id):
        await state.clear()
        return

    data = await state.get_data()
    key = data.get("photo_key")
    if key not in _PHOTO_LABELS:
        await state.clear()
        return

    new_val = ""
    if message.photo:
        new_val = message.photo[-1].file_id
    elif message.text and message.text.strip().startswith(("http://", "https://")):
        new_val = message.text.strip()
    else:
        err = (
            "<blockquote>✕ ɪɴᴠᴀʟɪᴅ ɪᴍᴀɢᴇ</blockquote>\n\n"
            "▸ sᴇɴᴅ ᴀ ᴛᴇʟᴇɢʀᴀᴍ ᴘʜᴏᴛᴏ ᴏʀ ᴠᴀʟɪᴅ <code>http/https</code> ᴜʀʟ."
        )
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=message.chat.id,
            text=err,
            reply_markup=_kb_cancel("admin:photos"),
            user_msg_id=message.message_id,
            photo=_settings_photo(),
        )
        return

    await db.set_message(key, new_val)
    await state.clear()

    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=f"✓ {_PHOTO_LABELS[key]} ᴜᴘᴅᴀᴛᴇᴅ.\n\n" + _build_photos_text(),
        reply_markup=_kb_photos_panel(),
        user_msg_id=message.message_id,
        photo=_settings_photo(),
    )


@router.callback_query(F.data.startswith("admin:rm_photo:"))
async def cb_rm_photo(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    if not db.is_admin(user_id):
        await callback.answer("✗ ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)
        return

    key = callback.data.split(":")[-1]
    if key not in _PHOTO_LABELS:
        await callback.answer("✗ Invalid photo key.", show_alert=True)
        return

    await db.set_message(key, "")
    await callback.answer("✓ Photo removed.")
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=_build_photos_text(),
        reply_markup=_kb_photos_panel(),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


# ============================================================
# DYNAMIC TEXTS MANAGEMENT
# ============================================================
@router.callback_query(F.data == "admin:texts")
async def cb_texts_panel(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not db.is_admin(user_id):
        await callback.answer("✗ ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)
        return

    await callback.answer()
    await state.clear()
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=_build_texts_text(),
        reply_markup=_kb_texts_panel(),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.callback_query(F.data.startswith("admin:set_text:"))
async def cb_set_text(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not db.is_admin(user_id):
        await callback.answer("✗ ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)
        return

    key = callback.data.split(":")[-1]
    if key not in _TEXT_LABELS:
        await callback.answer("✗ Invalid text key.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(SettingsStates.waiting_text)
    await state.update_data(text_key=key)

    prompt = (
        f"<blockquote>✦ ᴇᴅɪᴛ {_TEXT_LABELS[key]}</blockquote>\n\n"
        "▸ sᴇɴᴅ ᴛʜᴇ ɴᴇᴡ ᴛᴇxᴛ (ʜᴛᴍʟ sᴜᴘᴘᴏʀᴛᴇᴅ).\n"
        "› sᴇɴᴅ <code>default</code> ᴛᴏ ʀᴇsᴛᴏʀᴇ ᴅᴇꜰᴀᴜʟᴛ.\n"
        "› sᴇɴᴅ <code>0</code> ᴛᴏ ᴄᴀɴᴄᴇʟ."
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=prompt,
        reply_markup=_kb_cancel("admin:texts"),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.message(SettingsStates.waiting_text)
async def msg_receive_text(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    if not db.is_admin(user_id):
        await state.clear()
        return

    data = await state.get_data()
    key = data.get("text_key")
    await state.clear()

    if key not in _TEXT_LABELS:
        return

    raw = (message.text or "").strip()
    if not raw or raw == "0":
        note = f"› {_TEXT_LABELS[key]} ᴡᴀs ɴᴏᴛ ᴄʜᴀɴɢᴇᴅ.\n\n"
    elif raw.lower() == "default":
        await db.set_message(key, "")
        note = f"✓ {_TEXT_LABELS[key]} ʀᴇsᴛᴏʀᴇᴅ ᴛᴏ ᴅᴇꜰᴀᴜʟᴛ.\n\n"
    else:
        await db.set_message(key, raw)
        note = f"✓ {_TEXT_LABELS[key]} ᴜᴘᴅᴀᴛᴇᴅ.\n\n"

    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=note + _build_texts_text(),
        reply_markup=_kb_texts_panel(),
        user_msg_id=message.message_id,
        photo=_settings_photo(),
    )