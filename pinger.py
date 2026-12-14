import asyncio
import html
import ipaddress
import socket
import time
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config import (
    LOGGER,
    MAX_CONSECUTIVE_FAILS,
    MESSAGES,
    PING_INTERVAL_MINUTES,
    PING_TIMEOUT_SECONDS,
)
from database import db

log = LOGGER(__name__)

_http_session: Optional[aiohttp.ClientSession] = None
_scheduler: Optional[AsyncIOScheduler] = None

_BLOCKED_HOSTS = {"localhost", "localhost.localdomain", "0.0.0.0"}
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home")
_HEAD_FALLBACK_CODES = {403, 405, 501}


# ============================================================
# HTTP SESSION LIFECYCLE
# ============================================================
async def get_http_session() -> aiohttp.ClientSession:
    global _http_session
    if _http_session is None or _http_session.closed:
        timeout = aiohttp.ClientTimeout(total=PING_TIMEOUT_SECONDS)
        connector = aiohttp.TCPConnector(limit=30, ttl_dns_cache=300, ssl=False)
        _http_session = aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            headers={"User-Agent": "AXBI-UptimePinger/1.0"},
        )
    return _http_session


async def close_http_session() -> None:
    global _http_session
    if _http_session and not _http_session.closed:
        await _http_session.close()
        _http_session = None


# ============================================================
# STRICT URL VALIDATION (SSRF GUARD)
# ============================================================
def _is_public_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
        return (
            ip.is_global
            and not ip.is_private
            and not ip.is_loopback
            and not ip.is_link_local
            and not ip.is_multicast
            and not ip.is_reserved
            and not ip.is_unspecified
        )
    except ValueError:
        return False


async def validate_public_url(raw_url: str) -> tuple[bool, str]:
    """
    Validates that raw_url is a public HTTP/HTTPS URL and does not resolve
    to localhost or private/internal IP ranges.
    Returns (True, cleaned_url) or (False, error_message_small_caps).
    """
    url = raw_url.strip()
    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        return False, "ᴏɴʟʏ <code>http://</code> ᴏʀ <code>https://</code> ᴜʀʟs ᴀʀᴇ ᴀʟʟᴏᴡᴇᴅ."

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or "." not in hostname:
        return False, "ɪɴᴠᴀʟɪᴅ ʜᴏsᴛɴᴀᴍᴇ. ᴘᴀsᴛᴇ ᴀ ᴠᴀʟɪᴅ ᴘᴜʙʟɪᴄ ᴜʀʟ."

    if hostname in _BLOCKED_HOSTS or hostname.endswith(_BLOCKED_SUFFIXES):
        return False, "ʟᴏᴄᴀʟ ᴏʀ ɪɴᴛᴇʀɴᴀʟ ʜᴏsᴛs ᴀʀᴇ ʙʟᴏᴄᴋᴇᴅ."

    # Direct IP literal check
    try:
        ipaddress.ip_address(hostname)
        if not _is_public_ip(hostname):
            return False, "ᴘʀɪᴠᴀᴛᴇ ᴏʀ ʀᴇsᴇʀᴠᴇᴅ ɪᴘ ᴀᴅᴅʀᴇssᴇs ᴀʀᴇ ʙʟᴏᴄᴋᴇᴅ."
        return True, url
    except ValueError:
        pass

    # Async DNS resolution check against SSRF
    try:
        loop = asyncio.get_running_loop()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = await asyncio.wait_for(
            loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM),
            timeout=5.0,
        )
        if not infos:
            return False, "ᴄᴏᴜʟᴅ ɴᴏᴛ ʀᴇsᴏʟᴠᴇ ᴅᴏᴍᴀɪɴ."

        for info in infos:
            resolved_ip = info[4][0]
            if not _is_public_ip(resolved_ip):
                return False, "ᴅᴏᴍᴀɪɴ ʀᴇsᴏʟᴠᴇs ᴛᴏ ᴀ ᴘʀɪᴠᴀᴛᴇ/ɪɴᴛᴇʀɴᴀʟ ɪᴘ."
    except asyncio.TimeoutError:
        return False, "ᴅɴs ʟᴏᴏᴋᴜᴘ ᴛɪᴍᴇᴅ ᴏᴜᴛ. ᴛʀʏ ᴀɢᴀɪɴ."
    except socket.gaierror:
        return False, "ᴅᴏᴍᴀɪɴ ɴᴏᴛ ꜰᴏᴜɴᴅ. ᴄʜᴇᴄᴋ ᴛʜᴇ ᴜʀʟ."
    except Exception:
        return False, "ᴜʀʟ ᴠᴀʟɪᴅᴀᴛɪᴏɴ ꜰᴀɪʟᴇᴅ."

    return True, url


# ============================================================
# LIGHTWEIGHT HEAD PINGER (0 KB BODY)
# ============================================================
async def ping_url(url: str) -> dict:
    """
    Pings a URL using HEAD (with GET Range: bytes=0-0 fallback if HEAD is blocked).
    Returns: {"is_up": bool, "code": int | None, "latency_ms": int | None, "label": str}
    """
    session = await get_http_session()
    start = time.perf_counter()

    try:
        async with session.head(url, allow_redirects=True) as resp:
            code = resp.status
            latency_ms = int((time.perf_counter() - start) * 1000)

        if code in _HEAD_FALLBACK_CODES:
            start = time.perf_counter()
            async with session.get(
                url,
                headers={"Range": "bytes=0-0"},
                allow_redirects=True,
            ) as resp:
                code = resp.status
                latency_ms = int((time.perf_counter() - start) * 1000)

        is_up = 200 <= code < 400
        return {
            "is_up": is_up,
            "code": code,
            "latency_ms": latency_ms,
            "label": f"HTTP {code}",
        }
    except asyncio.TimeoutError:
        return {"is_up": False, "code": None, "latency_ms": None, "label": "TIMEOUT"}
    except aiohttp.ClientError:
        return {"is_up": False, "code": None, "latency_ms": None, "label": "CONN ERROR"}
    except Exception as e:
        log.warning(f"Ping error for {url}: {e}")
        return {"is_up": False, "code": None, "latency_ms": None, "label": "ERROR"}


# ============================================================
# DM ALERT SENDER & SINGLE MONITOR CHECK
# ============================================================
async def _send_dm_alert(bot: Bot, user_id: int, text: str) -> None:
    try:
        await bot.send_message(
            chat_id=user_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except TelegramForbiddenError:
        await db.mark_inactive(user_id, reason="blocked")
    except Exception as e:
        log.warning(f"Failed to send alert to {user_id}: {e}")


async def check_single_monitor(
    bot: Bot, mon: dict, send_alerts: bool = True
) -> dict:
    """
    Pings one monitor, updates RAM + MongoDB, handles auto-pause & DM alerts.
    Returns the ping result dict.
    """
    result = await ping_url(mon["url"])
    prev_status = mon.get("status", "pending")
    prev_fails = mon.get("consecutive_fails", 0)
    now_str = datetime.now(timezone.utc).strftime("%d %b, %H:%M ᴜᴛᴄ")

    name_safe = html.escape(mon["name"])
    url_safe = html.escape(mon["url"])

    if result["is_up"]:
        new_status = "up"
        new_fails = 0
        auto_paused = False
    else:
        new_status = "down"
        new_fails = prev_fails + 1
        auto_paused = new_fails >= MAX_CONSECUTIVE_FAILS

    await db.update_monitor_ping(
        mon_id=mon["_id"],
        status=new_status,
        last_code=result["code"],
        last_latency_ms=result["latency_ms"],
        consecutive_fails=new_fails,
        is_active=False if auto_paused else None,
    )

    if send_alerts:
        user_id = mon["user_id"]
        if auto_paused:
            text = MESSAGES["ALERT_AUTOPAUSED"].format(
                name=name_safe,
                url=url_safe,
                fails=new_fails,
            )
            await _send_dm_alert(bot, user_id, text)
        elif new_status == "down" and prev_status != "down":
            text = MESSAGES["ALERT_DOWN"].format(
                name=name_safe,
                url=url_safe,
                status=result["label"],
                checked_at=now_str,
            )
            await _send_dm_alert(bot, user_id, text)
        elif new_status == "up" and prev_status == "down":
            text = MESSAGES["ALERT_RECOVERY"].format(
                name=name_safe,
                url=url_safe,
                status=result["label"],
                latency=result["latency_ms"] or 0,
                checked_at=now_str,
            )
            await _send_dm_alert(bot, user_id, text)

    return result


# ============================================================
# BACKGROUND SCHEDULER (CONCURRENT BATCH PING)
# ============================================================
async def ping_all_monitors(bot: Bot) -> None:
    monitors = db.get_all_active_monitors()
    if not monitors:
        return

    sem = asyncio.Semaphore(20)

    async def _bounded_check(mon: dict):
        async with sem:
            await check_single_monitor(bot, mon, send_alerts=True)

    await asyncio.gather(*(_bounded_check(m) for m in monitors), return_exceptions=True)
    log.info(f"Completed ping cycle for {len(monitors)} active monitor(s).")


def start_scheduler(bot: Bot) -> AsyncIOScheduler:
    global _scheduler
    if _scheduler and _scheduler.running:
        return _scheduler

    _scheduler = AsyncIOScheduler(timezone="UTC")
    _scheduler.add_job(
        ping_all_monitors,
        trigger="interval",
        minutes=PING_INTERVAL_MINUTES,
        args=[bot],
        id="uptime_ping_cycle",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    _scheduler.start()
    log.info(f"APScheduler started ({PING_INTERVAL_MINUTES}m interval).")
    return _scheduler


async def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None
    await close_http_session()