import html
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from config import (
    FSUB_MONITOR_LIMIT,
    LOGGER,
    MESSAGES,
    PING_INTERVAL_MINUTES,
)
from database import db
from pinger import check_single_monitor, validate_public_url
from plugins.fsub import DEFAULT_FSUB_MSG, build_fsub_keyboard, check_user_fsub
from ui_helper import (
    edit_or_anchor_menu,
    format_monitor_card,
    kb_cancel,
    kb_home,
    kb_how_to_use,
    kb_monitor_control,
    kb_monitors_list,
    safe_delete_message,
    send_anchor_menu,
    spawn_bg_task,
)

log = LOGGER(__name__)
router = Router(name="start_monitor")

DEFAULT_START_CAPTION = (
    "<b>↻ 24/7 ᴜᴘᴛɪᴍᴇ ᴘɪɴɢᴇʀ</b>\n\n"
    "<blockquote>◈ ᴡᴇʟᴄᴏᴍᴇ {first}, ᴋᴇᴇᴘ ʏᴏᴜʀ ᴡᴇʙ sᴇʀᴠɪᴄᴇs &amp; ʙᴏᴛs ᴏɴʟɪɴᴇ 24/7 "
    "ᴡɪᴛʜ ᴀᴜᴛᴏ-ᴘɪɴɢs ᴇᴠᴇʀʏ {interval}ᴍ &amp; ɪɴsᴛᴀɴᴛ ᴅᴏᴡɴᴛɪᴍᴇ ᴀʟᴇʀᴛs..</blockquote>"
)


class AddMonitorStates(StatesGroup):
    waiting_url = State()
    waiting_name = State()


# ============================================================
# INTERNAL HELPERS
# ============================================================
def _start_photo() -> Optional[str]:
    return db.pick_random_photo("START")


def _fsub_photo() -> Optional[str]:
    return db.pick_random_photo("FSUB")


def _should_rotate_media(category: str = "START") -> bool:
    """Use edit_message_media when pool has 2+ photos; otherwise fastest edit_message_caption."""
    return len(db.get_pool_photos(category)) > 1


async def _sync_user_bg(user_id: int, username: Optional[str], first_name: Optional[str]) -> None:
    try:
        await db.add_user(
            user_id=user_id,
            username=username,
            first_name=first_name,
        )
        await db.mark_active(user_id)
    except Exception as e:
        log.warning(f"Background user sync failed for {user_id}: {e}")


def _build_home_text(user_id: int, first_name: str) -> str:
    safe_name = html.escape(first_name or "there")
    active = db.count_user_monitors(user_id)
    limit = "∞" if db.is_admin(user_id) else db.get_user_limit(user_id)
    template = db.get_message("START") or DEFAULT_START_CAPTION
    return (
        template.replace("{first}", safe_name)
        .replace("{active}", str(active))
        .replace("{limit}", str(limit))
        .replace("{interval}", str(PING_INTERVAL_MINUTES))
    )


def _build_how_to_use_text() -> str:
    template = MESSAGES["HOW_TO_USE"]
    return template.replace("{interval}", str(PING_INTERVAL_MINUTES))


def _build_fsub_text(user_id: int, first_name: str) -> str:
    safe_name = html.escape(first_name or "there")
    active = db.count_user_monitors(user_id)
    limit = db.get_user_limit(user_id)
    template = db.get_message("FSUB") or DEFAULT_FSUB_MSG
    return (
        template.replace("{first}", safe_name)
        .replace("{active}", str(active))
        .replace("{limit}", str(limit))
        .replace("{fsub_limit}", str(FSUB_MONITOR_LIMIT))
    )


async def _enforce_fsub(
    bot: Bot,
    user_id: int,
    first_name: str,
    chat_id: int,
    message_id: Optional[int] = None,
    user_msg_id: Optional[int] = None,
    is_callback: bool = False,
) -> bool:
    """
    Fast RAM-cached FSub gate.
    Returns True if allowed; returns False and renders FSub gate if unjoined.
    """
    if db.is_admin(user_id) or not db.get_fsub_channels():
        return True

    all_joined, unjoined = await check_user_fsub(bot, user_id)
    if all_joined:
        return True

    text = _build_fsub_text(user_id, first_name or "there")
    markup = build_fsub_keyboard(unjoined, check_callback="verify_fsub")

    if is_callback:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            message_id=message_id,
            photo=_fsub_photo(),
            media_changed=True,
        )
    else:
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            user_msg_id=user_msg_id,
            photo=_fsub_photo(),
        )
    return False


# ============================================================
# /start, HOME, HOW TO USE & CLOSE NAVIGATION
# ============================================================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot):
    user = message.from_user
    if not user or user.is_bot:
        return

    user_id = user.id
    await state.clear()

    if await db.is_banned(user_id):
        await message.answer(
            "<b>✕ ʏᴏᴜ ʜᴀᴠᴇ ʙᴇᴇɴ ʙᴀɴɴᴇᴅ ꜰʀᴏᴍ ᴜsɪɴɢ ᴛʜɪs ʙᴏᴛ.</b>",
            parse_mode="HTML",
        )
        return

    # Non-blocking background DB sync (strong-referenced)
    spawn_bg_task(_sync_user_bg(user_id, user.username, user.first_name))

    # Fast FSub gate for non-admin users
    allowed = await _enforce_fsub(
        bot=bot,
        user_id=user_id,
        first_name=user.first_name or "there",
        chat_id=message.chat.id,
        user_msg_id=message.message_id,
        is_callback=False,
    )
    if not allowed:
        return

    text = _build_home_text(user_id, user.first_name or "there")
    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=text,
        reply_markup=kb_home(is_admin=db.is_admin(user_id)),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


@router.callback_query(F.data == "home")
async def cb_home(callback: CallbackQuery, state: FSMContext, bot: Bot):
    await callback.answer()
    await state.clear()

    user = callback.from_user
    allowed = await _enforce_fsub(
        bot=bot,
        user_id=user.id,
        first_name=user.first_name or "there",
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        is_callback=True,
    )
    if not allowed:
        return

    text = _build_home_text(user.id, user.first_name or "there")
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_home(is_admin=db.is_admin(user.id)),
        message_id=callback.message.message_id,
        photo=_start_photo(),
        media_changed=_should_rotate_media("START"),
    )


@router.callback_query(F.data == "how_to_use")
async def cb_how_to_use(callback: CallbackQuery, state: FSMContext, bot: Bot):
    await callback.answer()
    await state.clear()

    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=_build_how_to_use_text(),
        reply_markup=kb_how_to_use(),
        message_id=callback.message.message_id,
        photo=_start_photo(),
        media_changed=_should_rotate_media("START"),
    )


@router.callback_query(F.data == "close")
async def cb_close(callback: CallbackQuery, state: FSMContext, bot: Bot):
    await callback.answer()
    await state.clear()
    await safe_delete_message(bot, callback.message.chat.id, callback.message.message_id)


# ============================================================
# 2-STEP ADD MONITOR FLOW + DYNAMIC FORCE-SUB GATE
# ============================================================
@router.callback_query(F.data == "add_monitor")
async def cb_add_monitor(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user = callback.from_user
    user_id = user.id

    allowed = await _enforce_fsub(
        bot=bot,
        user_id=user_id,
        first_name=user.first_name or "there",
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        is_callback=True,
    )
    if not allowed:
        await callback.answer(
            "✦ ᴏᴏᴘs, ɴᴏᴛ ʏᴇᴛ ~ ᴊᴏɪɴ ᴀʟʟ ᴄʜᴀɴɴᴇʟs ꜰɪʀsᴛ ✧",
            show_alert=True,
        )
        return

    if not db.is_admin(user_id):
        active = db.count_user_monitors(user_id)
        limit = db.get_user_limit(user_id)
        if active >= limit:
            await callback.answer(
                f"✕ Limit reached ({active}/{limit}). Delete an old monitor first.",
                show_alert=True,
            )
            return

    await callback.answer()
    await state.set_state(AddMonitorStates.waiting_url)
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=MESSAGES["ADD_URL_PROMPT"],
        reply_markup=kb_cancel(),
        message_id=callback.message.message_id,
        photo=_start_photo(),
        media_changed=_should_rotate_media("START"),
    )


@router.callback_query(F.data == "verify_fsub")
async def cb_verify_fsub(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user = callback.from_user
    user_id = user.id
    all_joined, _ = await check_user_fsub(bot, user_id, force_refresh=True)

    if not all_joined:
        await callback.answer(
            "✦ ᴏᴏᴘs, ɴᴏᴛ ʏᴇᴛ ~ ᴊᴏɪɴ ᴀʟʟ ᴄʜᴀɴɴᴇʟs ꜰɪʀsᴛ ✧",
            show_alert=True,
        )
        return

    await callback.answer()
    await state.clear()

    # Zero-flicker in-place transition: FSub photo -> Start photo via edit_message_media
    text = _build_home_text(user_id, user.first_name or "there")
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_home(is_admin=db.is_admin(user_id)),
        message_id=callback.message.message_id,
        photo=_start_photo(),
        media_changed=True,
    )


@router.message(AddMonitorStates.waiting_url)
async def msg_receive_url(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    raw_text = (message.text or "").strip()

    is_valid, result = await validate_public_url(raw_text)
    if not is_valid:
        err_text = (
            f"<b>›› ✕ ɪɴᴠᴀʟɪᴅ ᴜʀʟ</b>\n\n"
            f"<blockquote>▸ {result}</blockquote>\n"
            f"› ᴘᴀsᴛᴇ ᴀ ᴠᴀʟɪᴅ ᴘᴜʙʟɪᴄ <code>http://</code> ᴏʀ <code>https://</code> ᴜʀʟ."
        )
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=message.chat.id,
            text=err_text,
            reply_markup=kb_cancel(),
            user_msg_id=message.message_id,
            photo=_start_photo(),
        )
        return

    if db.has_duplicate_url(user_id, result):
        dup_text = (
            "<b>›› ✕ ᴅᴜᴘʟɪᴄᴀᴛᴇ ᴜʀʟ</b>\n\n"
            "<blockquote>▸ ᴛʜɪs ᴜʀʟ ɪs ᴀʟʀᴇᴀᴅʏ ɪɴ ʏᴏᴜʀ ᴍᴏɴɪᴛᴏʀs.</blockquote>\n"
            "› ᴘᴀsᴛᴇ ᴀ ᴅɪꜰꜰᴇʀᴇɴᴛ ᴜʀʟ ᴏʀ ᴛᴀᴘ ᴄᴀɴᴄᴇʟ."
        )
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=message.chat.id,
            text=dup_text,
            reply_markup=kb_cancel(),
            user_msg_id=message.message_id,
            photo=_start_photo(),
        )
        return

    await state.update_data(url=result)
    await state.set_state(AddMonitorStates.waiting_name)

    prompt = MESSAGES["ADD_NAME_PROMPT"].format(url=html.escape(result))
    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=prompt,
        reply_markup=kb_cancel(),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


@router.message(AddMonitorStates.waiting_name)
async def msg_receive_name(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    name = (message.text or "").strip()

    if not name or len(name) > 32:
        err_text = (
            "<b>›› ✕ ɪɴᴠᴀʟɪᴅ ɴᴀᴍᴇ</b>\n\n"
            "<blockquote>▸ ɴᴀᴍᴇ ᴍᴜsᴛ ʙᴇ 1–32 ᴄʜᴀʀᴀᴄᴛᴇʀs ʟᴏɴɢ.</blockquote>\n"
            "› sᴇɴᴅ ᴀ sʜᴏʀᴛ ᴘʀᴏᴊᴇᴄᴛ ɴᴀᴍᴇ."
        )
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=message.chat.id,
            text=err_text,
            reply_markup=kb_cancel(),
            user_msg_id=message.message_id,
            photo=_start_photo(),
        )
        return

    data = await state.get_data()
    url = data.get("url")
    await state.clear()

    if not url:
        text = _build_home_text(user_id, message.from_user.first_name or "there")
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=message.chat.id,
            text=text,
            reply_markup=kb_home(is_admin=db.is_admin(user_id)),
            user_msg_id=message.message_id,
            photo=_start_photo(),
        )
        return

    # Final race-condition guard (blocks multi-device slot limit bypass)
    if not db.is_admin(user_id):
        active = db.count_user_monitors(user_id)
        limit = db.get_user_limit(user_id)
        if active >= limit:
            limit_text = (
                "<b>›› ✕ ᴍᴏɴɪᴛᴏʀ ʟɪᴍɪᴛ ʀᴇᴀᴄʜᴇᴅ</b>\n\n"
                f"<blockquote>▸ ᴄᴜʀʀᴇɴᴛ ʟɪᴍɪᴛ : <code>{active} / {limit}</code></blockquote>\n"
                "› ᴅᴇʟᴇᴛᴇ ᴀɴ ᴏʟᴅ ᴍᴏɴɪᴛᴏʀ ᴛᴏ ᴀᴅᴅ ᴀ ɴᴇᴡ ᴏɴᴇ."
            )
            await send_anchor_menu(
                bot=bot,
                user_id=user_id,
                chat_id=message.chat.id,
                text=limit_text,
                reply_markup=kb_home(is_admin=db.is_admin(user_id)),
                user_msg_id=message.message_id,
                photo=_start_photo(),
            )
            return

    mon = await db.add_monitor(user_id=user_id, name=name, url=url)
    await check_single_monitor(bot, mon, send_alerts=False)
    updated_mon = db.get_monitor(mon["_id"]) or mon

    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=format_monitor_card(updated_mon),
        reply_markup=kb_monitor_control(updated_mon["_id"], updated_mon["is_active"]),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


# ============================================================
# MY MONITORS & CONTROL PANEL
# ============================================================
async def _render_monitors_list(bot: Bot, user_id: int, chat_id: int, message_id: int):
    monitors = db.get_user_monitors(user_id)
    limit = "∞" if db.is_admin(user_id) else db.get_user_limit(user_id)

    if not monitors:
        text = (
            "<b>›› ◈ ᴍʏ ᴍᴏɴɪᴛᴏʀs</b>\n\n"
            "<blockquote>▸ ɴᴏ ᴍᴏɴɪᴛᴏʀs ᴀᴅᴅᴇᴅ ʏᴇᴛ.</blockquote>\n"
            "› ᴛᴀᴘ <b>＋ ᴀᴅᴅ ᴍᴏɴɪᴛᴏʀ</b> ᴛᴏ sᴛᴀʀᴛ 24/7 ᴘɪɴɢɪɴɢ."
        )
    else:
        text = (
            f"<b>›› ◈ ᴍʏ ᴍᴏɴɪᴛᴏʀs ({len(monitors)} / {limit})</b>\n\n"
            f"<blockquote>"
            f"▸ <code>✓</code> ᴏɴʟɪɴᴇ  |  <code>✦</code> ᴅᴏᴡɴ  |  <code>✕</code> ᴘᴀᴜsᴇᴅ\n"
            f"› sᴇʟᴇᴄᴛ ᴀ ᴍᴏɴɪᴛᴏʀ ᴛᴏ ᴍᴀɴᴀɢᴇ ᴏʀ ᴘɪɴɢ ɴᴏᴡ."
            f"</blockquote>"
        )

    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_monitors_list(monitors),
        message_id=message_id,
        photo=_start_photo(),
        media_changed=_should_rotate_media("START"),
    )


@router.callback_query(F.data == "my_monitors")
async def cb_my_monitors(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user = callback.from_user
    allowed = await _enforce_fsub(
        bot=bot,
        user_id=user.id,
        first_name=user.first_name or "there",
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        is_callback=True,
    )
    if not allowed:
        await callback.answer(
            "✦ ᴏᴏᴘs, ɴᴏᴛ ʏᴇᴛ ~ ᴊᴏɪɴ ᴀʟʟ ᴄʜᴀɴɴᴇʟs ꜰɪʀsᴛ ✧",
            show_alert=True,
        )
        return

    await callback.answer()
    await state.clear()
    await _render_monitors_list(
        bot=bot,
        user_id=user.id,
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
    )


@router.callback_query(F.data.startswith("mon:"))
async def cb_view_monitor(callback: CallbackQuery, state: FSMContext, bot: Bot):
    await callback.answer()
    await state.clear()

    mon_id = callback.data.split(":", 1)[1]
    mon = db.get_monitor(mon_id)
    if not mon or mon["user_id"] != callback.from_user.id:
        await _render_monitors_list(
            bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id
        )
        return

    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=format_monitor_card(mon),
        reply_markup=kb_monitor_control(mon["_id"], mon["is_active"]),
        message_id=callback.message.message_id,
        photo=_start_photo(),
        media_changed=_should_rotate_media("START"),
    )


@router.callback_query(F.data.startswith("toggle:"))
async def cb_toggle_monitor(callback: CallbackQuery, bot: Bot):
    mon_id = callback.data.split(":", 1)[1]
    mon = await db.toggle_monitor(mon_id, callback.from_user.id)

    if not mon:
        await callback.answer("✕ Monitor not found.", show_alert=True)
        return

    toast = "✓ Pinging resumed." if mon["is_active"] else "✕ Monitor paused."
    await callback.answer(toast)

    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=format_monitor_card(mon),
        reply_markup=kb_monitor_control(mon["_id"], mon["is_active"]),
        message_id=callback.message.message_id,
        photo=_start_photo(),
    )


@router.callback_query(F.data.startswith("ping:"))
async def cb_ping_now(callback: CallbackQuery, bot: Bot):
    mon_id = callback.data.split(":", 1)[1]
    mon = db.get_monitor(mon_id)

    if not mon or mon["user_id"] != callback.from_user.id:
        await callback.answer("✕ Monitor not found.", show_alert=True)
        return

    await callback.answer("↻ Pinging...")
    await check_single_monitor(bot, mon, send_alerts=False)
    updated_mon = db.get_monitor(mon_id) or mon

    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=format_monitor_card(updated_mon),
        reply_markup=kb_monitor_control(updated_mon["_id"], updated_mon["is_active"]),
        message_id=callback.message.message_id,
        photo=_start_photo(),
    )


@router.callback_query(F.data.startswith("del:"))
async def cb_delete_monitor(callback: CallbackQuery, bot: Bot):
    mon_id = callback.data.split(":", 1)[1]
    deleted = await db.delete_monitor(mon_id, callback.from_user.id)

    if deleted:
        await callback.answer("✕ Monitor deleted.")
    else:
        await callback.answer("✕ Monitor not found.", show_alert=True)

    await _render_monitors_list(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
    )