import asyncio

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

from config import (
    BOT_TOKEN,
    LOGGER,
    PORT,
    WEBHOOK_PATH,
    WEBHOOK_SECRET,
    WEBHOOK_URL,
)
from database import db
from pinger import start_scheduler, stop_scheduler
from plugins import admin, fsub, start_monitor

log = LOGGER(__name__)

# Explicitly request chat_member & chat_join_request for real-time Dynamic FSub
ALLOWED_UPDATES = [
    "message",
    "callback_query",
    "chat_join_request",
    "chat_member",
]

STARTUP_ALIVE_MSG = "<b>›› ʜᴇʏ sᴇɴᴘᴀɪ!!</b>\n <b>ɪ'ᴍ ᴀʟɪᴠᴇ ɴᴏᴡ...</b>"


# ============================================================
# HEALTH CHECK ENDPOINT (RENDER PORT BINDING & KEEP-ALIVE)
# ============================================================
async def health_handler(request: web.Request) -> web.Response:
    return web.Response(text="OK", status=200, content_type="text/plain")


# ============================================================
# STARTUP COMMANDS & ALIVE NOTIFICATION
# ============================================================
async def _register_bot_commands(bot: Bot) -> None:
    user_cmds = [
        BotCommand(command="start", description="Open 24/7 Uptime Pinger"),
    ]
    admin_cmds = [
        BotCommand(command="start", description="Open 24/7 Uptime Pinger"),
        BotCommand(command="admin", description="Open Settings Panel"),
    ]

    try:
        await bot.set_my_commands(user_cmds, scope=BotCommandScopeDefault())
    except Exception as e:
        log.warning(f"Failed to set default bot commands: {e}")

    for admin_id in db.get_admins():
        try:
            await bot.set_my_commands(
                admin_cmds, scope=BotCommandScopeChat(chat_id=admin_id)
            )
        except Exception:
            pass


async def _notify_admins_startup(bot: Bot) -> None:
    for admin_id in db.get_admins():
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=STARTUP_ALIVE_MSG,
                parse_mode="HTML",
            )
        except Exception:
            pass


# ============================================================
# LIFECYCLE HOOKS
# ============================================================
async def on_startup(bot: Bot) -> None:
    await db.create_indexes()
    await db.warm_cache()
    await _register_bot_commands(bot)
    start_scheduler(bot)

    if WEBHOOK_URL:
        full_webhook_url = f"{WEBHOOK_URL}{WEBHOOK_PATH}"
        await bot.set_webhook(
            url=full_webhook_url,
            secret_token=WEBHOOK_SECRET or None,
            allowed_updates=ALLOWED_UPDATES,
            drop_pending_updates=True,
        )
        log.info(f"Webhook set to {full_webhook_url}")
    else:
        await bot.delete_webhook(drop_pending_updates=True)
        log.info("WEBHOOK_URL not set — running in polling mode.")

    asyncio.create_task(_notify_admins_startup(bot))


async def on_shutdown(bot: Bot) -> None:
    await stop_scheduler()
    await bot.session.close()
    log.info("Bot shutdown complete.")


# ============================================================
# APPLICATION FACTORY & ENTRYPOINT
# ============================================================
def build_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(start_monitor.router)
    dp.include_router(admin.router)
    dp.include_router(fsub.router)
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    return dp


def _create_health_app() -> web.Application:
    app = web.Application()
    app.router.add_route("GET", "/", health_handler)
    app.router.add_route("HEAD", "/", health_handler)
    app.router.add_route("GET", "/health", health_handler)
    app.router.add_route("HEAD", "/health", health_handler)
    return app


def run_webhook() -> None:
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = build_dispatcher()
    app = _create_health_app()

    webhook_handler = SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=WEBHOOK_SECRET or None,
    )
    webhook_handler.register(app, path=WEBHOOK_PATH)
    setup_application(app, dp, bot=bot)

    log.info(f"Starting webhook server on 0.0.0.0:{PORT}")
    web.run_app(app, host="0.0.0.0", port=PORT, access_log=None)


async def run_polling() -> None:
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = build_dispatcher()

    # Background health server so Render Web Service detects open PORT in polling mode
    app = _create_health_app()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
    await site.start()
    log.info(f"Health server running on 0.0.0.0:{PORT} (polling mode)")

    try:
        await dp.start_polling(bot, allowed_updates=ALLOWED_UPDATES)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    if WEBHOOK_URL:
        run_webhook()
    else:
        asyncio.run(run_polling())