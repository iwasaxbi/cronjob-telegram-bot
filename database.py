import uuid
import motor.motor_asyncio
from datetime import datetime, timezone
from typing import Optional

from config import DB_URI, DB_NAME, FREE_MONITOR_LIMIT, FSUB_MONITOR_LIMIT


class MongoDB:
    _instances = {}

    def __new__(cls, uri: str, db_name: str):
        if (uri, db_name) not in cls._instances:
            instance = super().__new__(cls)
            instance.client = motor.motor_asyncio.AsyncIOMotorClient(uri)
            instance.db = instance.client[db_name]

            # Collections (Uptime Pinger Only)
            instance.user_data = instance.db["users"]
            instance.monitors = instance.db["monitors"]

            # In-Memory RAM Caches (Minimizes MongoDB Atlas bandwidth)
            instance._users_cache: dict[int, dict] = {}
            instance._monitors_cache: dict[str, dict] = {}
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

    async def warm_cache(self):
        """Startup par users metadata aur saare monitors RAM me load karta hai."""
        self._users_cache.clear()
        self._monitors_cache.clear()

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

        self._cache_ready = True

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
        return sorted(mons, key=lambda m: m.get("created_at") or datetime.min.replace(tzinfo=timezone.utc))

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