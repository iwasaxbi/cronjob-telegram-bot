import asyncio

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from config import ADMINS, LOGGER, OWNER_ID
from database import db
from ui_helper import edit_or_anchor_menu, send_anchor_menu, styled_btn

log = LOGGER(__name__)
router = Router(name="admin")


class AdminStates(StatesGroup):
    waiting_broadcast = State()


# ============================================================
# INTERNAL HELPERS & KEYBOARDS
# ============================================================
def _is_admin(user_id: int) -> bool:
    return user_id == OWNER_ID or user_id in ADMINS


def _kb_admin_panel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("↻ ʀᴇꜰʀᴇsʜ", callback_data="admin:panel", style="primary"),
                styled_btn("◈ ʙʀᴏᴀᴅᴄᴀsᴛ", callback_data="admin:broadcast", style="primary"),
            ],
            [
                styled_btn("✦ ꜰᴏʀᴄᴇ-sᴜʙ", callback_data="fsub:panel", style="primary"),
                styled_btn("◂ ʜᴏᴍᴇ", callback_data="home"),
            ],
        ]
    )


def _kb_admin_cancel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data="admin:panel", style="danger")]
        ]
    )


async def _build_admin_stats_text() -> str:
    users = await db.get_user_counts()
    mons = db.get_monitor_stats()
    fsub_count = len(db.get_fsub_channels())

    return (
        "<b>›› ◈ ᴏᴡɴᴇʀ ᴘᴀɴᴇʟ</b>\n\n"
        "<blockquote>"
        "<b>▸ ᴜsᴇʀs</b>\n"
        f"◈ ᴛᴏᴛᴀʟ : <code>{users['total']}</code>\n"
        f"✓ ᴀᴄᴛɪᴠᴇ : <code>{users['active']}</code>\n"
        f"✕ ɪɴᴀᴄᴛɪᴠᴇ : <code>{users['inactive']}</code>\n\n"
        "<b>▸ ᴍᴏɴɪᴛᴏʀs</b>\n"
        f"◈ ᴛᴏᴛᴀʟ : <code>{mons['total']}</code>\n"
        f"✓ ᴀᴄᴛɪᴠᴇ : <code>{mons['active']}</code>\n"
        f"✦ ᴅᴏᴡɴ : <code>{mons['down']}</code>\n"
        f"✕ ᴘᴀᴜsᴇᴅ : <code>{mons['paused']}</code>\n\n"
        f"<b>▸ ꜰᴏʀᴄᴇ-sᴜʙ :</b> <code>{fsub_count} ᴄʜᴀɴɴᴇʟ(s)</code>"
        "</blockquote>"
    )


# ============================================================
# /admin COMMAND & PANEL CALLBACK
# ============================================================
@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, bot: Bot):
    user = message.from_user
    if not user or not _is_admin(user.id):
        return

    await state.clear()
    text = await _build_admin_stats_text()
    await send_anchor_menu(
        bot=bot,
        user_id=user.id,
        chat_id=message.chat.id,
        text=text,
        reply_markup=_kb_admin_panel(),
        user_msg_id=message.message_id,
    )


@router.callback_query(F.data == "admin:panel")
async def cb_admin_panel(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not _is_admin(user_id):
        await callback.answer("✕ Unauthorized.", show_alert=True)
        return

    await callback.answer()
    await state.clear()
    text = await _build_admin_stats_text()
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=_kb_admin_panel(),
        message_id=callback.message.message_id,
    )


# ============================================================
# BROADCAST FLOW
# ============================================================
@router.callback_query(F.data == "admin:broadcast")
async def cb_admin_broadcast(callback: CallbackQuery, state: FSMContext, bot: Bot):
    user_id = callback.from_user.id
    if not _is_admin(user_id):
        await callback.answer("✕ Unauthorized.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(AdminStates.waiting_broadcast)

    prompt = (
        "<b>›› ◈ ʙʀᴏᴀᴅᴄᴀsᴛ</b>\n\n"
        "<blockquote>"
        "▸ sᴇɴᴅ ᴛʜᴇ ᴍᴇssᴀɢᴇ (ᴛᴇxᴛ ᴏʀ ᴍᴇᴅɪᴀ) ʏᴏᴜ ᴡᴀɴᴛ ᴛᴏ ʙʀᴏᴀᴅᴄᴀsᴛ ᴛᴏ ᴀʟʟ ᴀᴄᴛɪᴠᴇ ᴜsᴇʀs."
        "</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=callback.message.chat.id,
        text=prompt,
        reply_markup=_kb_admin_cancel(),
        message_id=callback.message.message_id,
    )


@router.message(AdminStates.waiting_broadcast)
async def msg_execute_broadcast(message: Message, state: FSMContext, bot: Bot):
    user_id = message.from_user.id
    if not _is_admin(user_id):
        await state.clear()
        return

    await state.clear()
    target_users = await db.active_userbase()

    sent_count = 0
    blocked_count = 0
    failed_count = 0

    for target_id in target_users:
        try:
            await bot.copy_message(
                chat_id=target_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
            sent_count += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 0.5)
            try:
                await bot.copy_message(
                    chat_id=target_id,
                    from_chat_id=message.chat.id,
                    message_id=message.message_id,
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

    summary = (
        "<b>›› ✓ ʙʀᴏᴀᴅᴄᴀsᴛ ᴄᴏᴍᴘʟᴇᴛᴇ</b>\n\n"
        "<blockquote>"
        f"◈ ᴛᴀʀɢᴇᴛᴇᴅ : <code>{len(target_users)}</code>\n"
        f"✓ sᴇɴᴛ : <code>{sent_count}</code>\n"
        f"✕ ʙʟᴏᴄᴋᴇᴅ : <code>{blocked_count}</code>\n"
        f"✦ ꜰᴀɪʟᴇᴅ : <code>{failed_count}</code>"
        "</blockquote>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=message.chat.id,
        text=summary,
        reply_markup=_kb_admin_panel(),
        user_msg_id=message.message_id,
    )