import asyncio
import html
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ChatJoinRequest,
    ChatMemberUpdated,
    InlineKeyboardMarkup,
    Message,
)

from config import LOGGER, OWNER_ID
from database import db
from ui_helper import edit_or_anchor_menu, send_anchor_menu, styled_btn

log = LOGGER(__name__)
router = Router(name="fsub")

_ACTIVE_STATUSES = {
    ChatMemberStatus.MEMBER,
    ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.CREATOR,
}

# 60-second RAM cache for verified users (cleared instantly if user leaves a channel)
_FSUB_VERIFIED_CACHE: dict[int, float] = {}
_FSUB_CACHE_TTL = 60.0

# Cooldown tracker so OWNER_ID isn't spammed if a channel loses bot admin rights
_FORBIDDEN_ALERT_TS: dict[int, float] = {}
_FORBIDDEN_COOLDOWN_SEC = 1800  # 30 minutes

DEFAULT_FSUB_MSG = (
    "<blockquote>✦ ᴡᴀɪᴛ ᴀ ᴍᴏᴍᴇɴᴛ, {first}~</blockquote>\n\n"
    "ʏᴏᴜ ɴᴇᴇᴅ ᴛᴏ ᴊᴏɪɴ ᴏᴜʀ ᴄʜᴀɴɴᴇʟs ᴛᴏ ᴜsᴇ ᴛʜᴇ 24/7 ᴜᴘᴛɪᴍᴇ ᴘɪɴɢᴇʀ\n"
    "▔▔▔▔▔▔▔▔▔▔\n"
    "<blockquote>› ᴊᴏɪɴ ᴛʜᴇ ᴄʜᴀɴɴᴇʟs ʙᴇʟᴏᴡ, ɪᴛ ᴏɴʟʏ ᴛᴀᴋᴇs ᴀ sᴇᴄᴏɴᴅ\n"
    "⌇ ᴛʜᴇɴ ᴄᴏᴍᴇ ʙᴀᴄᴋ ᴀɴᴅ ᴛᴀᴘ ɪ'ᴠᴇ ᴊᴏɪɴᴇᴅ, ɪ'ʟʟ ʙᴇ ᴡᴀɪᴛɪɴɢ ʀɪɢʜᴛ ʜᴇʀᴇ</blockquote>\n"
    "▔▔▔▔▔▔▔▔▔▔\n"
    "≡ ʏᴏᴜʀ ᴍᴏɴɪᴛᴏʀs ᴀʀᴇ ᴏɴᴇ sᴛᴇᴘ ᴀᴡᴀʏ, ᴘʀᴏᴍɪsᴇ"
)


class FSubStates(StatesGroup):
    waiting_add = State()
    waiting_remove = State()


# ============================================================
# INTERNAL HELPERS & KEYBOARDS
# ============================================================
def _settings_photo() -> Optional[str]:
    return db.get_message("START_PHOTO") or None


async def _bg_set_fsub_unlocked(user_id: int, unlocked: bool) -> None:
    try:
        await db.set_fsub_unlocked(user_id, unlocked)
    except Exception as e:
        log.warning(f"Background set_fsub_unlocked failed for {user_id}: {e}")


async def _alert_owner_fsub_forbidden(bot: Bot, cid: int, name: str) -> None:
    now = time.monotonic()
    last = _FORBIDDEN_ALERT_TS.get(cid, 0.0)
    if (now - last) < _FORBIDDEN_COOLDOWN_SEC:
        return
    _FORBIDDEN_ALERT_TS[cid] = now

    if not OWNER_ID:
        return

    try:
        await bot.send_message(
            chat_id=OWNER_ID,
            text=(
                "<b>›› ✕ ꜰsᴜʙ ᴘᴇʀᴍɪssɪᴏɴ ᴇʀʀᴏʀ</b>\n\n"
                "<blockquote>"
                f"◈ ᴄʜᴀɴɴᴇʟ : <b>{html.escape(str(name))}</b>\n"
                f"▸ ɪᴅ : <code>{cid}</code>\n"
                "▸ ɪssᴜᴇ : <code>Bot is not an admin or lost access.</code>"
                "</blockquote>\n\n"
                "› <i>Promote the bot as admin in this channel or remove it from /admin → FSub Channels.</i>"
            ),
            parse_mode="HTML",
        )
    except Exception as e:
        log.warning(f"Failed to notify owner about FSub forbidden channel {cid}: {e}")


async def is_bot_channel_admin(bot: Bot, channel_id: int) -> tuple[bool, Optional[str]]:
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id=channel_id, user_id=me.id)
        if member.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR):
            return False, "ʙᴏᴛ ɪs ɴᴏᴛ ᴀɴ ᴀᴅᴍɪɴ ɪɴ ᴛʜɪs ᴄʜᴀɴɴᴇʟ."
        if member.status == ChatMemberStatus.ADMINISTRATOR and not getattr(
            member, "can_invite_users", False
        ):
            return False, "ʙᴏᴛ ɴᴇᴇᴅs <code>ᴄᴀɴ_ɪɴᴠɪᴛᴇ_ᴜsᴇʀs</code> ᴘᴇʀᴍɪssɪᴏɴ."
        return True, None
    except TelegramForbiddenError:
        return False, "ʙᴏᴛ ʜᴀs ɴᴏ ᴀᴄᴄᴇss ᴛᴏ ᴛʜɪs ᴄʜᴀɴɴᴇʟ."
    except TelegramBadRequest as e:
        return False, html.escape(str(e))
    except Exception as e:
        return False, html.escape(str(e))


def _kb_fsub_admin() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("＋ ᴀᴅᴅ ᴄʜᴀɴɴᴇʟ", callback_data="fsub:add", style="primary"),
                styled_btn("✕ ʀᴇᴍᴏᴠᴇ", callback_data="fsub:rm", style="danger"),
            ],
            [
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="settings"),
            ],
        ]
    )


def _kb_fsub_cancel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data="fsub:panel", style="danger")]
        ]
    )


def _build_fsub_panel_text() -> str:
    channels = db.get_fsub_channels()
    if channels:
        lines = []
        for cid, cdata in channels.items():
            name = html.escape(str(cdata[0])) if len(cdata) > 0 else "Unknown"
            req_flag = "✓" if (len(cdata) > 2 and cdata[2]) else "✕"
            timer_val = cdata[3] if len(cdata) > 3 else 0
            timer_str = f"{timer_val}ᴍ" if timer_val > 0 else "∞"
            lines.append(
                f"▸ <b>{name}</b> (<code>{cid}</code>)\n"
                f"   ʀᴇǫᴜᴇsᴛ : <code>{req_flag}</code>  |  ᴛɪᴍᴇʀ : <code>{timer_str}</code>"
            )
        body = "\n".join(lines)
    else:
        body = "▸ <i>ɴᴏ ꜰᴏʀᴄᴇ-sᴜʙ ᴄʜᴀɴɴᴇʟs ᴄᴏɴꜰɪɢᴜʀᴇᴅ.</i>"

    return (
        "<b>›› ◈ ꜰᴏʀᴄᴇ-sᴜʙ sᴇᴛᴛɪɴɢs</b>\n\n"
        f"<blockquote>{body}</blockquote>\n"
        "› ᴀᴅᴅ ᴏʀ ʀᴇᴍᴏᴠᴇ ᴄʜᴀɴɴᴇʟs ʙᴇʟᴏᴡ."
    )


# ============================================================
# PUBLIC FSUB CHECKER (FAST RAM-CACHED + NON-BLOCKING DB)
# ============================================================
async def _check_single_channel(
    bot: Bot, user_id: int, cid: int, cdata: list
) -> Optional[dict]:
    """
    Returns None if user is subscribed (or has a valid pending join request).
    Returns {"channel_id": cid, "name": name, "link": invite_link} if NOT subscribed.
    """
    name = cdata[0] if len(cdata) > 0 else "Channel"
    stored_link = cdata[1] if len(cdata) > 1 else None
    is_request = bool(cdata[2]) if len(cdata) > 2 else False
    timer = int(cdata[3]) if len(cdata) > 3 else 0

    is_member = False
    try:
        member = await bot.get_chat_member(chat_id=cid, user_id=user_id)
        if member.status in _ACTIVE_STATUSES:
            is_member = True
            if is_request and db.has_submitted_join_request(user_id, cid):
                if db.get_join_request_status(user_id, cid) != "approved":
                    asyncio.create_task(db.update_join_request_status(user_id, cid, "approved"))
    except TelegramBadRequest:
        is_member = False
    except TelegramForbiddenError:
        log.error(
            f"[FSUB FORBIDDEN] Bot is not an admin or lost access in channel '{name}' ({cid})."
        )
        asyncio.create_task(_alert_owner_fsub_forbidden(bot, cid, name))
        return None
    except Exception as e:
        log.warning(f"FSub check error for {user_id} in {cid}: {e}")
        return None

    if is_member:
        return None

    # Not a member — check pending join request if request-mode is enabled
    if is_request and db.has_submitted_join_request(user_id, cid):
        req_status = db.get_join_request_status(user_id, cid)
        if req_status == "pending":
            return None
        if req_status == "approved":
            asyncio.create_task(db.remove_join_request(user_id, cid))

    # Generate fresh timed link if timer > 0, else use stored static link
    invite_link = stored_link
    if timer > 0 or not invite_link:
        try:
            expire_dt = (
                datetime.now(timezone.utc) + timedelta(minutes=timer)
                if timer > 0
                else None
            )
            link_obj = await bot.create_chat_invite_link(
                chat_id=cid,
                expire_date=expire_dt,
                creates_join_request=is_request,
            )
            invite_link = link_obj.invite_link
        except Exception as e:
            log.warning(f"Failed to create invite link for {name} ({cid}): {e}")

    return {"channel_id": cid, "name": name, "link": invite_link}


async def check_user_fsub(
    bot: Bot, user_id: int, force_refresh: bool = False
) -> tuple[bool, list[dict]]:
    """
    Checks all dynamic FSub channels concurrently with a 60s RAM cache for verified users.
    Returns (all_subscribed: bool, unjoined_channels: list[dict]).
    """
    channels = db.get_fsub_channels()
    if not channels:
        return True, []

    now = time.monotonic()
    if not force_refresh:
        cached_ts = _FSUB_VERIFIED_CACHE.get(user_id)
        if cached_ts and (now - cached_ts) < _FSUB_CACHE_TTL:
            return True, []

    tasks = [
        _check_single_channel(bot, user_id, cid, cdata)
        for cid, cdata in channels.items()
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    unjoined = [r for r in results if isinstance(r, dict) and r.get("link")]

    all_joined = len(unjoined) == 0
    if all_joined:
        _FSUB_VERIFIED_CACHE[user_id] = now
    else:
        _FSUB_VERIFIED_CACHE.pop(user_id, None)

    asyncio.create_task(_bg_set_fsub_unlocked(user_id, all_joined))
    return all_joined, unjoined


def build_fsub_keyboard(
    unjoined: list[dict], check_callback: str = "verify_fsub"
) -> InlineKeyboardMarkup:
    """Exact axbi-filestore FSub layout: 2-col Join buttons + Blue 'I've Joined' button."""
    join_btns = [
        styled_btn(f"✦ ᴊᴏɪɴ {idx}", url=ch["link"])
        for idx, ch in enumerate(unjoined, start=1)
        if ch.get("link")
    ]
    rows = [join_btns[i : i + 2] for i in range(0, len(join_btns), 2)]
    rows.append(
        [styled_btn("↻ ɪ'ᴠᴇ ᴊᴏɪɴᴇᴅ", callback_data=check_callback, style="primary")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ============================================================
# REAL-TIME JOIN REQUEST & MEMBER UPDATE LISTENERS
# ============================================================
@router.chat_join_request()
async def on_chat_join_request(join_request: ChatJoinRequest):
    cid = join_request.chat.id
    if cid not in db.get_fsub_channels():
        return

    user = join_request.from_user
    if not user or user.is_bot:
        return
    if await db.is_banned(user.id):
        return

    try:
        if not await db.present_user(user.id):
            await db.add_user(
                user_id=user.id,
                username=user.username,
                first_name=user.first_name,
            )
        await db.add_join_request(user.id, cid)
    except Exception as e:
        log.error(f"Join request handler error ({user.id} in {cid}): {e}")


@router.chat_member()
async def on_chat_member_updated(event: ChatMemberUpdated):
    cid = event.chat.id
    if cid not in db.get_fsub_channels():
        return

    user = event.new_chat_member.user
    if not user or user.is_bot:
        return

    old_status = event.old_chat_member.status
    new_status = event.new_chat_member.status

    try:
        if new_status in _ACTIVE_STATUSES and old_status not in _ACTIVE_STATUSES:
            if db.has_submitted_join_request(user.id, cid):
                await db.update_join_request_status(user.id, cid, "approved")
        elif old_status in _ACTIVE_STATUSES and new_status not in _ACTIVE_STATUSES:
            _FSUB_VERIFIED_CACHE.pop(user.id, None)
            if db.has_submitted_join_request(user.id, cid):
                await db.remove_join_request(user.id, cid)
            await db.set_fsub_unlocked(user.id, False)
    except Exception as e:
        log.error(f"Chat member update error ({user.id} in {cid}): {e}")


# ============================================================
# ADMIN FSUB MANAGEMENT PANEL
# ============================================================
@router.callback_query(F.data == "fsub:panel")
async def cb_fsub_panel(callback: CallbackQuery, state: FSMContext, bot: Bot):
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
        text=_build_fsub_panel_text(),
        reply_markup=_kb_fsub_admin(),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.callback_query(F.data == "fsub:add")
async def cb_fsub_add(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not db.is_admin(user_id):
        await callback.answer("✗ ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)
        return

    await callback.answer()
    await state.set_state(FSubStates.waiting_add)
    prompt = (
        "<b>›› ＋ ᴀᴅᴅ ꜰsᴜʙ ᴄʜᴀɴɴᴇʟ</b>\n\n"
        "<blockquote>"
        "◈ sᴇɴᴅ : <code>channel_id request timer</code>\n"
        "▸ ᴇxᴀᴍᴘʟᴇ : <code>-1001234567890 yes 5</code>\n\n"
        "› <code>request</code> : <code>yes</code> / <code>no</code> (ᴊᴏɪɴ ʀᴇǫᴜᴇsᴛ ᴍᴏᴅᴇ)\n"
        "› <code>timer</code> : <code>0</code> (ᴘᴇʀᴍᴀɴᴇɴᴛ ʟɪɴᴋ) ᴏʀ ᴍɪɴᴜᴛᴇs (&gt;0)"
        "</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=prompt,
        reply_markup=_kb_fsub_cancel(),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.message(FSubStates.waiting_add)
async def msg_fsub_add(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    if not db.is_admin(user_id):
        await state.clear()
        return

    parts = (message.text or "").strip().split()
    if len(parts) != 3:
        err = (
            "<b>›› ✕ ɪɴᴠᴀʟɪᴅ ꜰᴏʀᴍᴀᴛ</b>\n\n"
            "<blockquote>▸ ᴜsᴇ : <code>-1001234567890 yes 0</code></blockquote>"
        )
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return

    raw_cid, raw_req, raw_timer = parts
    try:
        cid = int(raw_cid)
        if cid >= 0:
            raise ValueError("Channel ID must be a negative integer.")
    except ValueError:
        err = (
            "<b>›› ✕ ɪɴᴠᴀʟɪᴅ ᴄʜᴀɴɴᴇʟ ɪᴅ</b>\n\n"
            "<blockquote>▸ ᴄʜᴀɴɴᴇʟ ɪᴅ ᴍᴜsᴛ ʙᴇ ᴀ ɴᴇɢᴀᴛɪᴠᴇ ɪɴᴛᴇɢᴇʀ (ᴇ.ɢ. <code>-100...</code>).</blockquote>"
        )
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return

    if cid in db.get_fsub_channels():
        err = (
            "<b>›› ✕ ᴀʟʀᴇᴀᴅʏ ᴇxɪsᴛs</b>\n\n"
            "<blockquote>▸ ʀᴇᴍᴏᴠᴇ ᴛʜɪs ᴄʜᴀɴɴᴇʟ ꜰɪʀsᴛ ᴛᴏ ᴄʜᴀɴɢᴇ ɪᴛs ᴄᴏɴꜰɪɢ.</blockquote>"
        )
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return

    req_lower = raw_req.lower()
    if req_lower in ("yes", "true", "on", "1"):
        is_request = True
    elif req_lower in ("no", "false", "off", "0"):
        is_request = False
    else:
        err = (
            "<b>›› ✕ ɪɴᴠᴀʟɪᴅ ʀᴇǫᴜᴇsᴛ ᴠᴀʟᴜᴇ</b>\n\n"
            "<blockquote>▸ ᴜsᴇ <code>yes</code> ᴏʀ <code>no</code>.</blockquote>"
        )
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return

    if not raw_timer.isdigit():
        err = (
            "<b>›› ✕ ɪɴᴠᴀʟɪᴅ ᴛɪᴍᴇʀ</b>\n\n"
            "<blockquote>▸ ᴛɪᴍᴇʀ ᴍᴜsᴛ ʙᴇ <code>0</code> ᴏʀ ᴀ ᴘᴏsɪᴛɪᴠᴇ ɪɴᴛᴇɢᴇʀ.</blockquote>"
        )
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return
    timer = int(raw_timer)

    ok, reason = await is_bot_channel_admin(bot, cid)
    if not ok:
        err = f"<b>›› ✕ ᴘᴇʀᴍɪssɪᴏɴ ᴇʀʀᴏʀ</b>\n\n<blockquote>▸ {reason}</blockquote>"
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return

    try:
        chat = await bot.get_chat(cid)
        title = (chat.title or "Channel").strip()
        if timer > 0:
            link = None
        else:
            inv = await bot.create_chat_invite_link(
                chat_id=cid, creates_join_request=is_request
            )
            link = inv.invite_link
    except Exception as e:
        err = (
            "<b>›› ✕ ᴄʜᴀɴɴᴇʟ ᴇʀʀᴏʀ</b>\n\n"
            f"<blockquote>▸ <code>{html.escape(str(e))}</code></blockquote>"
        )
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return

    _FSUB_VERIFIED_CACHE.clear()
    await db.add_fsub_channel(cid, [title, link, is_request, timer])
    await state.clear()

    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=_build_fsub_panel_text(),
        reply_markup=_kb_fsub_admin(),
        user_msg_id=message.message_id,
        photo=_settings_photo(),
    )


@router.callback_query(F.data == "fsub:rm")
async def cb_fsub_rm(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not db.is_admin(user_id):
        await callback.answer("✗ ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs!", show_alert=True)
        return

    if not db.get_fsub_channels():
        await callback.answer("✕ No channels configured.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(FSubStates.waiting_remove)
    prompt = (
        "<b>›› ✕ ʀᴇᴍᴏᴠᴇ ꜰsᴜʙ ᴄʜᴀɴɴᴇʟ</b>\n\n"
        "<blockquote>▸ sᴇɴᴅ ᴛʜᴇ ɴᴇɢᴀᴛɪᴠᴇ ᴄʜᴀɴɴᴇʟ ɪᴅ ᴛᴏ ʀᴇᴍᴏᴠᴇ.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=prompt,
        reply_markup=_kb_fsub_cancel(),
        message_id=callback.message.message_id,
        photo=_settings_photo(),
    )


@router.message(FSubStates.waiting_remove)
async def msg_fsub_rm(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    if not db.is_admin(user_id):
        await state.clear()
        return

    try:
        cid = int((message.text or "").strip())
    except ValueError:
        err = (
            "<b>›› ✕ ɪɴᴠᴀʟɪᴅ ᴄʜᴀɴɴᴇʟ ɪᴅ</b>\n\n"
            "<blockquote>▸ sᴇɴᴅ ᴀ ᴠᴀʟɪᴅ ɴᴇɢᴀᴛɪᴠᴇ ɪɴᴛᴇɢᴇʀ ɪᴅ.</blockquote>"
        )
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return

    removed = await db.remove_fsub_channel(cid)
    if not removed:
        err = (
            "<b>›› ✕ ɴᴏᴛ ꜰᴏᴜɴᴅ</b>\n\n"
            "<blockquote>▸ ᴛʜɪs ᴄʜᴀɴɴᴇʟ ɪᴅ ɪs ɴᴏᴛ ɪɴ ᴛʜᴇ ꜰsᴜʙ ʟɪsᴛ.</blockquote>"
        )
        await send_anchor_menu(
            bot,
            user_id,
            message.chat.id,
            err,
            _kb_fsub_cancel(),
            message.message_id,
            photo=_settings_photo(),
        )
        return

    _FSUB_VERIFIED_CACHE.clear()
    await state.clear()
    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=_build_fsub_panel_text(),
        reply_markup=_kb_fsub_admin(),
        user_msg_id=message.message_id,
        photo=_settings_photo(),
    )