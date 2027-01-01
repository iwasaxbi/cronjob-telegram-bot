import random
import uuid
import motor.motor_asyncio
from datetime import datetime, timezone
from typing import Optional

from config import (
    DB_NAME,
    DB_URI,
    FREE_MONITOR_LIMIT,
    FSUB_MONITOR_LIMIT,
    OWNER_ID,
    START_BANNER_FILE_ID,
)


class MongoDB:
    _instances = {}

    def __new__(cls, uri: str, db_name: str):
        if (uri, db_name) not in cls._instances:
            instance = super().__new__(cls)
            instance.client = motor.motor_asyncio.AsyncIOMotorClient(uri)
            instance.db = instance.client[db_name]

            # Collections (Uptime Pinger + Dynamic Settings & FSub)
            instance.user_data = instance.db["users"]
            instance.monitors = instance.db["monitors"]
            instance.settings_data = instance.db["settings"]
            instance.request_sub = instance.db["request_sub"]
            instance.photo_pools_col = instance.db["photo_pools"]

            # In-Memory RAM Caches (Minimizes MongoDB Atlas bandwidth)
            instance._users_cache: dict[int, dict] = {}
            instance._monitors_cache: dict[str, dict] = {}
            instance._fsub_channels: dict[int, list] = {}
            instance._join_requests: dict[tuple[int, int], str] = {}
            instance._admins_cache: set[int] = {OWNER_ID} if OWNER_ID else set()
            instance._messages_cache: dict[str, str] = {}
            instance._photo_pools: dict[str, list[str]] = {
                "START": [],
                "FSUB": [],
                "SETTINGS": [],
            }
            instance._last_picked_photo: dict[str, Optional[str]] = {}
            instance._cache_ready: bool = False

            cls._instances[(uri, db_name)] = instance
        return cls._instances[(uri, db_name)]

    # ============================================================
    # STARTUP: INDEXES & RAM CACHE WARMUP
    # ============================================================
    async def create_indexes(self):
        await self.monitors.create_index([("user_id", 1)])
        await self.monitors.create_index([("is_active", 1)])
        await self.monitors.create_index([("user_id", 1), ("url", 1)], unique=True)
        await self.request_sub.create_index([("user_id", 1), ("channel_id", 1)], unique=True)

    async def warm_cache(self):
        """Startup par users, monitors, fsub, admins, aur custom texts/photos RAM me load karta hai."""
        self._users_cache.clear()
        self._monitors_cache.clear()
        self._fsub_channels.clear()
        self._join_requests.clear()
        self._admins_cache = {OWNER_ID} if OWNER_ID else set()
        self._messages_cache.clear()

        async for user in self.user_data.find(
            {},
            {"_id": 1, "ban": 1, "active": 1, "fsub_unlocked": 1, "last_menu_msg_id": 1},
        ):
            self._users_cache[user["_id"]] = {
                "ban": user.get("ban", False),
                "active": user.get("active", True),
                "fsub_unlocked": user.get("fsub_unlocked", False),
                "last_menu_msg_id": user.get("last_menu_msg_id"),
            }

        async for mon in self.monitors.find({}):
            self._monitors_cache[mon["_id"]] = mon

        fsub_doc = await self.settings_data.find_one({"_id": "fsub_channels"})
        if fsub_doc and isinstance(fsub_doc.get("channels"), dict):
            for cid_str, cdata in fsub_doc["channels"].items():
                try:
                    self._fsub_channels[int(cid_str)] = list(cdata)
                except (ValueError, TypeError):
                    continue

        async for req in self.request_sub.find({}, {"user_id": 1, "channel_id": 1, "status": 1}):
            uid = req.get("user_id")
            cid = req.get("channel_id")
            if uid is not None and cid is not None:
                self._join_requests[(uid, cid)] = req.get("status", "pending")

        admins_doc = await self.settings_data.find_one({"_id": "admins_list"})
        if admins_doc and isinstance(admins_doc.get("admins"), list):
            for aid in admins_doc["admins"]:
                try:
                    self._admins_cache.add(int(aid))
                except (ValueError, TypeError):
                    continue

        msgs_doc = await self.settings_data.find_one({"_id": "messages_settings"})
        if msgs_doc and isinstance(msgs_doc.get("messages"), dict):
            self._messages_cache = dict(msgs_doc["messages"])

        # Warm Random Photos Pool cache (START, FSUB, SETTINGS)
        self._photo_pools = {"START": [], "FSUB": [], "SETTINGS": []}
        self._last_picked_photo.clear()
        async for doc in self.photo_pools_col.find({}):
            cat = str(doc.get("_id", "")).upper()
            photos = doc.get("photos", [])
            if cat in self._photo_pools and isinstance(photos, list):
                self._photo_pools[cat] = [p for p in photos if isinstance(p, str) and p]

        # Seed START pool from env banner if pool is still empty
        if not self._photo_pools["START"] and START_BANNER_FILE_ID:
            self._photo_pools["START"] = [START_BANNER_FILE_ID]

        self._cache_ready = True

    # ============================================================
    # DYNAMIC ADMINS (RAM + WRITE-THROUGH)
    # ============================================================
    def is_admin(self, user_id: int) -> bool:
        return user_id == OWNER_ID or user_id in self._admins_cache

    def get_admins(self) -> list[int]:
        return sorted(self._admins_cache)

    async def add_admin(self, admin_id: int) -> bool:
        if admin_id in self._admins_cache:
            return False
        self._admins_cache.add(admin_id)
        await self.settings_data.update_one(
            {"_id": "admins_list"},
            {"$set": {"admins": sorted(self._admins_cache)}},
            upsert=True,
        )
        return True

    async def remove_admin(self, admin_id: int) -> bool:
        if admin_id == OWNER_ID or admin_id not in self._admins_cache:
            return False
        self._admins_cache.discard(admin_id)
        await self.settings_data.update_one(
            {"_id": "admins_list"},
            {"$set": {"admins": sorted(self._admins_cache)}},
            upsert=True,
        )
        return True

    # ============================================================
    # DYNAMIC TEXTS & PHOTOS SETTINGS (RAM + WRITE-THROUGH)
    # ============================================================
    def get_message(self, key: str, default: str = "") -> str:
        val = self._messages_cache.get(key)
        return val if val else default

    def get_all_messages(self) -> dict[str, str]:
        return self._messages_cache

    async def set_message(self, key: str, value: str):
        self._messages_cache[key] = value
        await self.settings_data.update_one(
            {"_id": "messages_settings"},
            {"$set": {"messages": self._messages_cache}},
            upsert=True,
        )

    # ============================================================
    # RANDOM PHOTOS POOL (RAM-CACHED + MONGODB PERSISTENT)
    # ============================================================
    def get_pool_photos(self, category: str) -> list[str]:
        cat = category.upper()
        return list(self._photo_pools.get(cat, []))

    def get_pool_counts(self) -> dict[str, int]:
        return {
            "START": len(self._photo_pools.get("START", [])),
            "FSUB": len(self._photo_pools.get("FSUB", [])),
            "SETTINGS": len(self._photo_pools.get("SETTINGS", [])),
        }

    def pick_random_photo(self, category: str) -> Optional[str]:
        """0ms RAM lookup; avoids back-to-back repeats when pool has 2+ photos."""
        cat = category.upper()
        pool = self._photo_pools.get(cat) or []

        # Safe fallback to START pool if FSUB/SETTINGS pool is empty
        if not pool and cat != "START":
            pool = self._photo_pools.get("START") or []

        if not pool:
            return None

        last = self._last_picked_photo.get(cat)
        choices = [p for p in pool if p != last] if len(pool) > 1 else pool
        chosen = random.choice(choices)
        self._last_picked_photo[cat] = chosen
        return chosen

    async def add_pool_photo(self, category: str, file_id: str) -> int:
        """Persist a Telegram file_id to MongoDB ($addToSet) and update RAM cache."""
        cat = category.upper()
        if cat not in self._photo_pools:
            self._photo_pools[cat] = []

        if file_id not in self._photo_pools[cat]:
            self._photo_pools[cat].append(file_id)

        await self.photo_pools_col.update_one(
            {"_id": cat},
            {"$addToSet": {"photos": file_id}},
            upsert=True,
        )
        return len(self._photo_pools[cat])

    async def clear_pool_photos(self, category: str) -> None:
        """Clear all photos for a category from both RAM and MongoDB."""
        cat = category.upper()
        self._photo_pools[cat] = []
        self._last_picked_photo.pop(cat, None)
        await self.photo_pools_col.update_one(
            {"_id": cat},
            {"$set": {"photos": []}},
            upsert=True,
        )

    # ============================================================
    # DYNAMIC FSUB CHANNELS & JOIN REQUESTS (RAM + WRITE-THROUGH)
    # ============================================================
    def get_fsub_channels(self) -> dict[int, list]:
        """Returns {channel_id: [name, link, request_bool, timer_minutes]} from RAM."""
        return self._fsub_channels

    async def add_fsub_channel(self, channel_id: int, channel_data: list):
        self._fsub_channels[channel_id] = list(channel_data)
        payload = {str(cid): cdata for cid, cdata in self._fsub_channels.items()}
        await self.settings_data.update_one(
            {"_id": "fsub_channels"},
            {"$set": {"channels": payload}},
            upsert=True,
        )

    async def remove_fsub_channel(self, channel_id: int) -> bool:
        if channel_id not in self._fsub_channels:
            return False
        self._fsub_channels.pop(channel_id, None)
        payload = {str(cid): cdata for cid, cdata in self._fsub_channels.items()}
        await self.settings_data.update_one(
            {"_id": "fsub_channels"},
            {"$set": {"channels": payload}},
            upsert=True,
        )
        for key in [k for k in self._join_requests if k[1] == channel_id]:
            self._join_requests.pop(key, None)
        await self.request_sub.delete_many({"channel_id": channel_id})
        return True

    async def add_join_request(self, user_id: int, channel_id: int):
        now = datetime.now(timezone.utc)
        self._join_requests[(user_id, channel_id)] = "pending"
        await self.request_sub.update_one(
            {"user_id": user_id, "channel_id": channel_id},
            {"$set": {"status": "pending", "submitted_at": now, "last_updated": now}},
            upsert=True,
        )

    async def update_join_request_status(self, user_id: int, channel_id: int, status: str):
        self._join_requests[(user_id, channel_id)] = status
        await self.request_sub.update_one(
            {"user_id": user_id, "channel_id": channel_id},
            {"$set": {"status": status, "last_updated": datetime.now(timezone.utc)}},
        )

    async def remove_join_request(self, user_id: int, channel_id: int):
        self._join_requests.pop((user_id, channel_id), None)
        await self.request_sub.delete_one({"user_id": user_id, "channel_id": channel_id})

    def get_join_request_status(self, user_id: int, channel_id: int) -> Optional[str]:
        return self._join_requests.get((user_id, channel_id))

    def has_submitted_join_request(self, user_id: int, channel_id: int) -> bool:
        return (user_id, channel_id) in self._join_requests

    # ============================================================
    # USERS & SOFT-DELETE SYSTEM
    # ============================================================
    async def present_user(self, user_id: int) -> bool:
        if user_id in self._users_cache:
            return True
        return bool(await self.user_data.find_one({"_id": user_id}, {"_id": 1}))

    async def add_user(
        self,
        user_id: int,
        ban: bool = False,
        username: Optional[str] = None,
        first_name: Optional[str] = None,
    ):
        now = datetime.now(timezone.utc)
        await self.user_data.update_one(
            {"_id": user_id},
            {
                "$setOnInsert": {
                    "ban": ban,
                    "username": username,
                    "first_name": first_name,
                    "joined_at": now,
                    "active": True,
                    "fsub_unlocked": False,
                    "last_menu_msg_id": None,
                }
            },
            upsert=True,
        )
        if user_id not in self._users_cache:
            self._users_cache[user_id] = {
                "ban": ban,
                "active": True,
                "fsub_unlocked": False,
                "last_menu_msg_id": None,
            }

    async def mark_inactive(self, user_id: int, reason: str = "blocked"):
        await self.user_data.update_one(
            {"_id": user_id},
            {
                "$set": {
                    "active": False,
                    "inactive_reason": reason,
                    "inactive_since": datetime.now(timezone.utc),
                }
            },
        )
        if user_id in self._users_cache:
            self._users_cache[user_id]["active"] = False

    async def mark_active(self, user_id: int):
        cached = self._users_cache.get(user_id)
        if cached and cached.get("active", True):
            return
        await self.user_data.update_one(
            {"_id": user_id, "active": False},
            {"$set": {"active": True}, "$unset": {"inactive_since": "", "inactive_reason": ""}},
        )
        if cached:
            cached["active"] = True

    async def active_userbase(self) -> list[int]:
        if self._cache_ready:
            return [uid for uid, u in self._users_cache.items() if u.get("active", True)]
        cursor = self.user_data.find({"active": {"$ne": False}}, {"_id": 1})
        return [doc["_id"] async for doc in cursor]

    async def get_user_counts(self) -> dict:
        if self._cache_ready:
            total = len(self._users_cache)
            active = sum(1 for u in self._users_cache.values() if u.get("active", True))
            return {"total": total, "active": active, "inactive": total - active}
        total = await self.user_data.count_documents({})
        inactive = await self.user_data.count_documents({"active": False})
        return {"total": total, "active": total - inactive, "inactive": inactive}

    async def is_banned(self, user_id: int) -> bool:
        if user_id in self._users_cache:
            return self._users_cache[user_id].get("ban", False)
        user = await self.user_data.find_one({"_id": user_id}, {"ban": 1})
        return user.get("ban", False) if user else False

    async def ban_user(self, user_id: int):
        await self.user_data.update_one(
            {"_id": user_id},
            {"$set": {"ban": True}},
            upsert=True,
        )
        if user_id in self._users_cache:
            self._users_cache[user_id]["ban"] = True
        else:
            self._users_cache[user_id] = {
                "ban": True,
                "active": True,
                "fsub_unlocked": False,
                "last_menu_msg_id": None,
            }

    async def unban_user(self, user_id: int):
        await self.user_data.update_one(
            {"_id": user_id},
            {"$set": {"ban": False}},
        )
        if user_id in self._users_cache:
            self._users_cache[user_id]["ban"] = False

    # ============================================================
    # ANCHOR MENU (last_menu_msg_id) & FSUB LIMIT CACHE
    # ============================================================
    def get_last_menu_msg_id(self, user_id: int) -> Optional[int]:
        user = self._users_cache.get(user_id)
        return user.get("last_menu_msg_id") if user else None

    async def set_last_menu_msg_id(self, user_id: int, msg_id: Optional[int]):
        if user_id in self._users_cache:
            self._users_cache[user_id]["last_menu_msg_id"] = msg_id
        await self.user_data.update_one(
            {"_id": user_id},
            {"$set": {"last_menu_msg_id": msg_id}},
            upsert=True,
        )

    def get_user_limit(self, user_id: int) -> int:
        if self.is_admin(user_id):
            return 999999
        user = self._users_cache.get(user_id)
        if user and user.get("fsub_unlocked", False):
            return FSUB_MONITOR_LIMIT
        return FREE_MONITOR_LIMIT

    async def set_fsub_unlocked(self, user_id: int, unlocked: bool):
        cached = self._users_cache.get(user_id)
        if cached and cached.get("fsub_unlocked") == unlocked:
            return
        if cached:
            cached["fsub_unlocked"] = unlocked
        await self.user_data.update_one(
            {"_id": user_id},
            {"$set": {"fsub_unlocked": unlocked}},
            upsert=True,
        )

    # ============================================================
    # MONITORS CRUD (RAM-CACHED + WRITE-THROUGH)
    # ============================================================
    async def add_monitor(self, user_id: int, name: str, url: str) -> dict:
        mon_id = uuid.uuid4().hex[:8]
        doc = {
            "_id": mon_id,
            "user_id": user_id,
            "name": name.strip()[:32],
            "url": url.strip(),
            "is_active": True,
            "status": "pending",
            "last_code": None,
            "last_latency_ms": None,
            "last_checked": None,
            "consecutive_fails": 0,
            "created_at": datetime.now(timezone.utc),
        }
        await self.monitors.insert_one(doc)
        self._monitors_cache[mon_id] = doc
        return doc

    def get_monitor(self, mon_id: str) -> Optional[dict]:
        return self._monitors_cache.get(mon_id)

    def get_user_monitors(self, user_id: int) -> list[dict]:
        mons = [m for m in self._monitors_cache.values() if m["user_id"] == user_id]

        def _sort_key(mon: dict) -> datetime:
            dt = mon.get("created_at")
            if not isinstance(dt, datetime):
                return datetime.min.replace(tzinfo=timezone.utc)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)

        return sorted(mons, key=_sort_key)

    def count_user_monitors(self, user_id: int) -> int:
        return sum(1 for m in self._monitors_cache.values() if m["user_id"] == user_id)

    def has_duplicate_url(self, user_id: int, url: str) -> bool:
        target = url.strip().rstrip("/").lower()
        return any(
            m["user_id"] == user_id and m["url"].rstrip("/").lower() == target
            for m in self._monitors_cache.values()
        )

    def get_all_active_monitors(self) -> list[dict]:
        return [m for m in self._monitors_cache.values() if m.get("is_active", False)]

    def get_monitor_stats(self) -> dict:
        total = len(self._monitors_cache)
        active = sum(1 for m in self._monitors_cache.values() if m.get("is_active", False))
        down = sum(
            1
            for m in self._monitors_cache.values()
            if m.get("is_active", False) and m.get("status") == "down"
        )
        return {"total": total, "active": active, "paused": total - active, "down": down}

    async def toggle_monitor(self, mon_id: str, user_id: int) -> Optional[dict]:
        mon = self._monitors_cache.get(mon_id)
        if not mon or mon["user_id"] != user_id:
            return None
        new_state = not mon.get("is_active", True)
        updates = {"is_active": new_state}
        if new_state:
            updates["consecutive_fails"] = 0
        mon.update(updates)
        await self.monitors.update_one({"_id": mon_id}, {"$set": updates})
        return mon

    async def update_monitor_ping(
        self,
        mon_id: str,
        status: str,
        last_code: Optional[int],
        last_latency_ms: Optional[int],
        consecutive_fails: int,
        is_active: Optional[bool] = None,
    ):
        mon = self._monitors_cache.get(mon_id)
        if not mon:
            return
        updates = {
            "status": status,
            "last_code": last_code,
            "last_latency_ms": last_latency_ms,
            "last_checked": datetime.now(timezone.utc),
            "consecutive_fails": consecutive_fails,
        }
        if is_active is not None:
            updates["is_active"] = is_active

        mon.update(updates)
        await self.monitors.update_one({"_id": mon_id}, {"$set": updates})

    async def delete_monitor(self, mon_id: str, user_id: int) -> bool:
        mon = self._monitors_cache.get(mon_id)
        if not mon or mon["user_id"] != user_id:
            return False
        self._monitors_cache.pop(mon_id, None)
        res = await self.monitors.delete_one({"_id": mon_id, "user_id": user_id})
        return res.deleted_count > 0


# Shared singleton instance
db = MongoDB(DB_URI, DB_NAME)