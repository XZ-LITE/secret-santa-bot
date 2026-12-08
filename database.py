import asyncio
import datetime
import hashlib
import json
import logging
import os
import random
from contextlib import asynccontextmanager
from functools import wraps
from typing import AsyncIterator, Dict, List, Optional, Tuple

import aiosqlite
from openpyxl import Workbook

from config import BACKUP_DIR, DB_PATH, INITIAL_ALLOWED_USERS
from custom_emojis import E_CHECK, E_CROSS, E_GIFT, E_HOURGLASS, E_PUZZLE
from utils import format_wish_links, get_default_registration_deadline


def serialize_mutations(method):
    """Декоратор для сериализации параллельных операций записи в БД через asyncio.Lock"""
    @wraps(method)
    async def wrapper(self, *args, **kwargs):
        async with self._mutation_lock:
            return await method(self, *args, **kwargs)
    return wrapper


class Database:
    def __init__(self, db_path: str):
        if db_path.lower().endswith(".json"):
            self.json_legacy_path = db_path
            self.db_path = db_path[:-5] + ".db"
        else:
            self.db_path = db_path
            self.json_legacy_path = os.path.join(
                os.path.dirname(db_path) or ".",
                "database.json"
            )
        self._mutation_lock = asyncio.Lock()
        self._init_lock = asyncio.Lock()
        self._initialized = False
        self._ensure_db_dir()
        self._ensure_backup_dir()

    def _ensure_db_dir(self) -> None:
        """Создает директорию для БД если её нет"""
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

    def _ensure_backup_dir(self) -> None:
        """Создает директорию для бэкапов если её нет"""
        os.makedirs(BACKUP_DIR, exist_ok=True)

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[aiosqlite.Connection]:
        """Возвращает настроенное соединение SQLite"""
        conn = await aiosqlite.connect(self.db_path)
        try:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA busy_timeout=5000")
            await conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        finally:
            await conn.close()

    @asynccontextmanager
    async def _get_conn(self) -> AsyncIterator[aiosqlite.Connection]:
        """Гарантирует инициализацию схемы и возвращает соединение SQLite"""
        if not self._initialized:
            await self.init()
        async with self._connect() as conn:
            yield conn

    async def init(self) -> None:
        """Инициализирует таблицы SQLite и при необходимости переносит данные из legacy database.json"""
        async with self._init_lock:
            if self._initialized:
                return
            self._ensure_db_dir()
            async with self._connect() as conn:
                await conn.execute("PRAGMA journal_mode=WAL")
                await conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS allowed_users (
                        user_id INTEGER PRIMARY KEY
                    );

                    CREATE TABLE IF NOT EXISTS users (
                        user_id INTEGER PRIMARY KEY,
                        username TEXT NOT NULL DEFAULT '',
                        display_name TEXT NOT NULL DEFAULT '',
                        gender TEXT NOT NULL DEFAULT '',
                        wish TEXT NOT NULL DEFAULT '',
                        wish_link TEXT NOT NULL DEFAULT '',
                        key INTEGER UNIQUE NOT NULL,
                        gift_to_user_id INTEGER NULL,
                        gift_to_gender TEXT NULL,
                        gift_to_name TEXT NOT NULL DEFAULT '',
                        registered INTEGER NOT NULL DEFAULT 1,
                        wish_changes INTEGER NOT NULL DEFAULT 0,
                        gender_changed INTEGER NOT NULL DEFAULT 0,
                        registration_date TEXT NOT NULL,
                        last_reminder TEXT NULL
                    );

                    CREATE TABLE IF NOT EXISTS reserved_keys (
                        key INTEGER PRIMARY KEY
                    );

                    CREATE TABLE IF NOT EXISTS access_requests (
                        user_id INTEGER PRIMARY KEY,
                        payload TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS manual_distributions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        giver_id INTEGER NOT NULL,
                        receiver_id INTEGER NOT NULL,
                        timestamp TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS reminders_sent (
                        user_id INTEGER PRIMARY KEY,
                        sent_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS anonymous_notes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        from_user_id INTEGER NOT NULL,
                        to_user_id INTEGER NOT NULL,
                        note_type TEXT NOT NULL,
                        text TEXT NOT NULL,
                        timestamp TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_anonymous_notes_from_id
                        ON anonymous_notes(from_user_id, id DESC);

                    CREATE TABLE IF NOT EXISTS pending_notes (
                        note_id TEXT PRIMARY KEY,
                        sender_id INTEGER NOT NULL,
                        target_id INTEGER NOT NULL,
                        note_type TEXT NOT NULL,
                        sender_role TEXT NOT NULL DEFAULT 'santa',
                        text TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS notes_stats (
                        key TEXT PRIMARY KEY,
                        value INTEGER NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS reveal_deliveries (
                        user_id INTEGER PRIMARY KEY
                    );

                    CREATE TABLE IF NOT EXISTS pair_exclusions (
                        giver_id INTEGER NOT NULL,
                        receiver_id INTEGER NOT NULL,
                        PRIMARY KEY (giver_id, receiver_id)
                    );
                    """
                )

                cur = await conn.execute("SELECT value FROM meta WHERE key = 'initialized'")
                row = await cur.fetchone()
                if not row or row["value"] != "1":
                    legacy_data = self._load_legacy_json()
                    if legacy_data is not None:
                        await self._migrate_from_json_dict(conn, legacy_data)
                        logging.info("Выполнена миграция данных из %s в %s", self.json_legacy_path, self.db_path)
                    else:
                        await self._seed_defaults(conn)
                    await conn.execute(
                        "INSERT OR REPLACE INTO meta (key, value) VALUES ('initialized', '1')"
                    )
                    await conn.commit()

            self._initialized = True

    def _load_legacy_json(self) -> Optional[Dict]:
        """Читает legacy database.json для однократной миграции, если файл существует"""
        if not self.json_legacy_path or not os.path.exists(self.json_legacy_path):
            return None
        try:
            with open(self.json_legacy_path, "r", encoding="utf-8") as f:
                content = f.read()
        except OSError as e:
            logging.error("Не удалось прочитать legacy БД %s: %s", self.json_legacy_path, e)
            return None

        if not content:
            return {}
        try:
            data = json.loads(content)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
            backup_path = f"{self.json_legacy_path}.corrupt_{digest}"
            if not os.path.exists(backup_path):
                with open(backup_path, "w", encoding="utf-8") as backup:
                    backup.write(content)
                logging.error("Поврежденная legacy БД сохранена в %s", backup_path)
            return {}

    async def _seed_defaults(self, conn: aiosqlite.Connection) -> None:
        """Заполняет настройки и начальный whitelist по умолчанию"""
        default_settings = {
            "total_participants": "20",
            "anonymity_mode": "code",
            "filter_enabled": "1",
            "moderation_enabled": "1",
            "chat_enabled": "1",
            "reveal_done": "0",
            "registration_deadline": get_default_registration_deadline().isoformat(),
        }
        for k, v in default_settings.items():
            await conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        for stat_key in ("sent", "approved", "rejected"):
            await conn.execute("INSERT OR IGNORE INTO notes_stats (key, value) VALUES (?, 0)", (stat_key,))

        await conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('next_key', '10000')")
        await conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('auto_distribution_done', '0')")

        for uid in INITIAL_ALLOWED_USERS:
            await conn.execute("INSERT OR IGNORE INTO allowed_users (user_id) VALUES (?)", (int(uid),))

    async def _migrate_from_json_dict(self, conn: aiosqlite.Connection, data: Dict) -> None:
        """Переносит данные из структуры JSON-базы в таблицы SQLite"""
        settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
        settings_map = {
            "total_participants": str(settings.get("total_participants", 20)),
            "anonymity_mode": str(settings.get("anonymity_mode", "code")),
            "filter_enabled": "1" if settings.get("filter_enabled", True) else "0",
            "moderation_enabled": "1" if settings.get("moderation_enabled", True) else "0",
            "chat_enabled": "1" if settings.get("chat_enabled", True) else "0",
            "reveal_done": "1" if settings.get("reveal_done", False) else "0",
        }
        if settings.get("registration_deadline"):
            settings_map["registration_deadline"] = str(settings["registration_deadline"])

        for k, v in settings_map.items():
            await conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, v))

        await conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('next_key', ?)",
            (str(data.get("next_key", 10000)),)
        )
        await conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('auto_distribution_done', ?)",
            ("1" if data.get("auto_distribution_done") else "0",)
        )

        allowed_list = data.get("allowed_users")
        if not isinstance(allowed_list, list):
            allowed_list = INITIAL_ALLOWED_USERS
        for uid in allowed_list:
            try:
                await conn.execute("INSERT OR IGNORE INTO allowed_users (user_id) VALUES (?)", (int(uid),))
            except (TypeError, ValueError):
                pass

        users = data.get("users") if isinstance(data.get("users"), dict) else {}
        seen_keys = set()
        fallback_key = max(int(data.get("next_key") or 10000), 100000)
        for uid_str, u in users.items():
            if not isinstance(u, dict):
                continue
            try:
                uid = int(uid_str)
            except (TypeError, ValueError):
                continue
            raw_key = u.get("key")
            try:
                user_key = int(raw_key) if raw_key is not None else 0
            except (TypeError, ValueError):
                user_key = 0
            if user_key <= 0 or user_key in seen_keys:
                while fallback_key in seen_keys:
                    fallback_key += 1
                user_key = fallback_key
                fallback_key += 1
            seen_keys.add(user_key)

            gift_to = u.get("gift_to_user_id")
            gift_to_int = int(gift_to) if gift_to is not None else None
            await conn.execute(
                """
                INSERT OR REPLACE INTO users (
                    user_id, username, display_name, gender, wish, wish_link, key,
                    gift_to_user_id, gift_to_gender, gift_to_name, registered,
                    wish_changes, gender_changed, registration_date, last_reminder
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    str(u.get("username") or ""),
                    str(u.get("display_name") or ""),
                    str(u.get("gender") or ""),
                    str(u.get("wish") or ""),
                    str(u.get("wish_link") or ""),
                    user_key,
                    gift_to_int,
                    u.get("gift_to_gender"),
                    str(u.get("gift_to_name") or ""),
                    1 if u.get("registered", True) else 0,
                    int(u.get("wish_changes", 0)),
                    1 if u.get("gender_changed", False) else 0,
                    str(u.get("registration_date") or datetime.datetime.now().isoformat()),
                    u.get("last_reminder"),
                ),
            )

        for key_val in (data.get("reserved_keys") or []):
            try:
                await conn.execute("INSERT OR IGNORE INTO reserved_keys (key) VALUES (?)", (int(key_val),))
            except (TypeError, ValueError):
                pass

        access_requests = data.get("access_requests") if isinstance(data.get("access_requests"), dict) else {}
        for uid_str, req in access_requests.items():
            try:
                uid = int(uid_str)
            except (TypeError, ValueError):
                continue
            await conn.execute(
                "INSERT OR REPLACE INTO access_requests (user_id, payload) VALUES (?, ?)",
                (uid, json.dumps(req, ensure_ascii=False)),
            )

        for md in (data.get("manual_distributions") or []):
            if not isinstance(md, dict):
                continue
            try:
                await conn.execute(
                    "INSERT INTO manual_distributions (giver_id, receiver_id, timestamp) VALUES (?, ?, ?)",
                    (
                        int(md["giver_id"]),
                        int(md["receiver_id"]),
                        str(md.get("timestamp") or datetime.datetime.now().isoformat()),
                    ),
                )
            except (KeyError, TypeError, ValueError):
                pass

        reminders = data.get("reminders_sent") if isinstance(data.get("reminders_sent"), dict) else {}
        for uid_str, ts in reminders.items():
            try:
                await conn.execute(
                    "INSERT OR REPLACE INTO reminders_sent (user_id, sent_at) VALUES (?, ?)",
                    (int(uid_str), str(ts)),
                )
            except (TypeError, ValueError):
                pass

        for note in (data.get("anonymous_notes") or []):
            if not isinstance(note, dict):
                continue
            try:
                await conn.execute(
                    """
                    INSERT INTO anonymous_notes (from_user_id, to_user_id, note_type, text, timestamp)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        int(note["from_user_id"]),
                        int(note["to_user_id"]),
                        str(note.get("type") or note.get("note_type") or "question"),
                        str(note.get("text") or ""),
                        str(note.get("timestamp") or datetime.datetime.now().isoformat()),
                    ),
                )
            except (KeyError, TypeError, ValueError):
                pass

        pending = data.get("pending_notes") if isinstance(data.get("pending_notes"), dict) else {}
        for note_id, pn in pending.items():
            if not isinstance(pn, dict):
                continue
            try:
                await conn.execute(
                    """
                    INSERT OR REPLACE INTO pending_notes (
                        note_id, sender_id, target_id, note_type, sender_role, text, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(note_id),
                        int(pn["sender_id"]),
                        int(pn["target_id"]),
                        str(pn.get("note_type") or "question"),
                        str(pn.get("sender_role") or "santa"),
                        str(pn.get("text") or ""),
                        str(pn.get("created_at") or datetime.datetime.now().isoformat()),
                    ),
                )
            except (KeyError, TypeError, ValueError):
                pass

        stats = data.get("notes_stats") if isinstance(data.get("notes_stats"), dict) else {}
        for stat_key in ("sent", "approved", "rejected"):
            await conn.execute(
                "INSERT OR REPLACE INTO notes_stats (key, value) VALUES (?, ?)",
                (stat_key, int(stats.get(stat_key, 0))),
            )

    @staticmethod
    def _row_to_user_dict(row: aiosqlite.Row) -> Dict:
        return {
            "username": row["username"],
            "display_name": row["display_name"],
            "gender": row["gender"],
            "wish": row["wish"],
            "wish_link": row["wish_link"],
            "key": row["key"],
            "gift_to_user_id": row["gift_to_user_id"],
            "gift_to_gender": row["gift_to_gender"],
            "gift_to_name": row["gift_to_name"],
            "registered": bool(row["registered"]),
            "wish_changes": row["wish_changes"],
            "gender_changed": bool(row["gender_changed"]),
            "registration_date": row["registration_date"],
            "last_reminder": row["last_reminder"],
        }

    async def _get_setting(self, conn: aiosqlite.Connection, key: str, default: str) -> str:
        cur = await conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else default

    async def _set_setting(self, conn: aiosqlite.Connection, key: str, value: str) -> None:
        await conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))

    async def check_access(self, user_id: int) -> bool:
        """Проверяет, есть ли у пользователя доступ к боту"""
        from config import ADMIN_IDS
        if user_id in ADMIN_IDS:
            return True
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT 1 FROM allowed_users WHERE user_id = ?", (int(user_id),))
            return await cur.fetchone() is not None

    async def get_allowed_users(self) -> List[int]:
        """Получает список разрешенных пользователей"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT user_id FROM allowed_users ORDER BY rowid")
            rows = await cur.fetchall()
            return [int(r["user_id"]) for r in rows]

    @serialize_mutations
    async def add_allowed_user(self, user_id: int) -> bool:
        """Добавляет пользователя в список разрешенных"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                "INSERT OR IGNORE INTO allowed_users (user_id) VALUES (?)",
                (int(user_id),)
            )
            await conn.execute("DELETE FROM access_requests WHERE user_id = ?", (int(user_id),))
            await conn.commit()
            return cur.rowcount > 0

    @serialize_mutations
    async def remove_allowed_user(self, user_id: int) -> bool:
        """Удаляет пользователя из списка разрешенных"""
        uid = int(user_id)
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT 1 FROM allowed_users WHERE user_id = ?", (uid,))
            if await cur.fetchone() is None:
                return False

            cur = await conn.execute("SELECT 1 FROM users WHERE user_id = ?", (uid,))
            user_exists = await cur.fetchone() is not None
            if user_exists:
                cur = await conn.execute("SELECT 1 FROM users WHERE gift_to_user_id IS NOT NULL LIMIT 1")
                if await cur.fetchone() is not None:
                    return False

            await conn.execute("DELETE FROM allowed_users WHERE user_id = ?", (uid,))
            await conn.execute("DELETE FROM users WHERE user_id = ?", (uid,))
            await conn.execute("DELETE FROM reminders_sent WHERE user_id = ?", (uid,))
            await conn.execute("DELETE FROM access_requests WHERE user_id = ?", (uid,))
            await conn.execute("DELETE FROM pair_exclusions WHERE giver_id = ? OR receiver_id = ?", (uid, uid))
            await conn.commit()
            return True

    async def is_user_in_allowed_list(self, user_id: int) -> bool:
        """Проверяет, есть ли пользователь в списке доступа"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT 1 FROM allowed_users WHERE user_id = ?", (int(user_id),))
            return await cur.fetchone() is not None

    async def has_pending_access_request(self, user_id: int) -> bool:
        """Проверяет, есть ли ожидающая заявка на доступ"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT 1 FROM access_requests WHERE user_id = ?", (int(user_id),))
            return await cur.fetchone() is not None

    @serialize_mutations
    async def add_access_request(self, user_id: int, user_info: dict) -> bool:
        """Добавляет заявку на доступ"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                """INSERT OR IGNORE INTO access_requests (user_id, payload)
                   SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM allowed_users WHERE user_id = ?)""",
                (int(user_id), json.dumps(user_info, ensure_ascii=False), int(user_id)),
            )
            await conn.commit()
            return cur.rowcount > 0

    @serialize_mutations
    async def remove_access_request(self, user_id: int) -> bool:
        """Удаляет заявку на доступ"""
        async with self._get_conn() as conn:
            cur = await conn.execute("DELETE FROM access_requests WHERE user_id = ?", (int(user_id),))
            await conn.commit()
            return cur.rowcount > 0

    @serialize_mutations
    async def resolve_access_request(self, user_id: int, request_id: str, approve: bool) -> Optional[dict]:
        """Обрабатывает только ту заявку, которой принадлежит кнопка."""
        async with self._get_conn() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            cur = await conn.execute("SELECT payload FROM access_requests WHERE user_id = ?", (user_id,))
            row = await cur.fetchone()
            if row is None:
                return None
            request = json.loads(row["payload"])
            if request.get("request_id", "legacy") != request_id:
                return None
            await conn.execute("DELETE FROM access_requests WHERE user_id = ?", (user_id,))
            if approve:
                await conn.execute("INSERT OR IGNORE INTO allowed_users (user_id) VALUES (?)", (user_id,))
            await conn.commit()
            return request

    async def get_access_request(self, user_id: int) -> Optional[dict]:
        """Получает данные заявки на доступ"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT payload FROM access_requests WHERE user_id = ?", (int(user_id),))
            row = await cur.fetchone()
            return json.loads(row["payload"]) if row else None

    async def get_all_access_requests(self) -> Dict[str, dict]:
        """Получает все ожидающие заявки на доступ"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT user_id, payload FROM access_requests")
            rows = await cur.fetchall()
            return {str(r["user_id"]): json.loads(r["payload"]) for r in rows}

    async def get_total_participants(self) -> int:
        """Получает общее количество участников"""
        async with self._get_conn() as conn:
            val = await self._get_setting(conn, "total_participants", "20")
            return int(val)

    @serialize_mutations
    async def set_total_participants(self, count: int) -> None:
        """Устанавливает общее количество участников"""
        async with self._get_conn() as conn:
            await self._set_setting(conn, "total_participants", str(int(count)))
            await conn.commit()

    async def get_registration_deadline(self) -> datetime.datetime:
        """Получает дедлайн регистрации"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT value FROM settings WHERE key = 'registration_deadline'")
            row = await cur.fetchone()
            if row and row["value"]:
                return datetime.datetime.fromisoformat(row["value"])
            return get_default_registration_deadline()

    @serialize_mutations
    async def set_registration_deadline(self, deadline: datetime.datetime) -> None:
        """Устанавливает дедлайн регистрации"""
        async with self._get_conn() as conn:
            await self._set_setting(conn, "registration_deadline", deadline.isoformat())
            await conn.commit()

    @staticmethod
    def _is_distribution_started_rows(rows: List[aiosqlite.Row]) -> bool:
        return any(r["gift_to_user_id"] is not None for r in rows)

    async def is_distribution_started(self) -> bool:
        """Проверяет, начато ли распределение (хотя бы одна пара назначена)"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT 1 FROM users WHERE gift_to_user_id IS NOT NULL LIMIT 1")
            return await cur.fetchone() is not None

    @serialize_mutations
    async def add_user(
        self,
        user_id: int,
        username: str,
        gender: str,
        wish: str,
        wish_link: str,
        key: Optional[int] = None,
        display_name: str = ""
    ) -> Tuple[bool, str]:
        """Добавляет нового участника. Возвращает (успех, причина отказа)"""
        uid = int(user_id)
        async with self._get_conn() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            cur = await conn.execute("SELECT 1 FROM users WHERE user_id = ?", (uid,))
            if await cur.fetchone() is not None:
                return False, "already_registered"

            cur = await conn.execute("SELECT 1 FROM users WHERE gift_to_user_id IS NOT NULL LIMIT 1")
            if await cur.fetchone() is not None:
                return False, "distribution_started"

            cur = await conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE registered = 1")
            cnt_row = await cur.fetchone()
            total_participants = int(await self._get_setting(conn, "total_participants", "20"))
            if cnt_row["cnt"] >= total_participants:
                return False, "limit_reached"

            if key is None:
                key = await self._find_available_key(conn)
            else:
                cur = await conn.execute("SELECT 1 FROM users WHERE key = ?", (int(key),))
                if await cur.fetchone() is not None:
                    return False, "key_taken"

            await conn.execute(
                """
                INSERT INTO users (
                    user_id, username, display_name, gender, wish, wish_link, key,
                    gift_to_user_id, gift_to_gender, gift_to_name, registered,
                    wish_changes, gender_changed, registration_date, last_reminder
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, '', 1, 0, 0, ?, NULL)
                """,
                (
                    uid,
                    username or "",
                    display_name or "",
                    gender,
                    wish,
                    wish_link,
                    int(key),
                    datetime.datetime.now().isoformat(),
                ),
            )
            await conn.execute("DELETE FROM reserved_keys WHERE key = ?", (int(key),))
            await conn.commit()
            return True, ""

    @serialize_mutations
    async def update_username(self, user_id: int, username: str) -> bool:
        """Обновляет Telegram @username пользователя"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                "UPDATE users SET username = ? WHERE user_id = ?",
                (username or "", int(user_id)),
            )
            await conn.commit()
            return cur.rowcount > 0

    @serialize_mutations
    async def update_wish(self, user_id: int, new_wish: str, new_link: str) -> bool:
        """Обновляет желание пользователя"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                """
                UPDATE users
                SET wish = ?, wish_link = ?, wish_changes = wish_changes + 1
                WHERE user_id = ? AND gift_to_user_id IS NULL AND wish_changes < 3
                  AND NOT EXISTS (SELECT 1 FROM users WHERE gift_to_user_id IS NOT NULL)
                """,
                (new_wish, new_link, int(user_id)),
            )
            await conn.commit()
            return cur.rowcount > 0

    @serialize_mutations
    async def update_gender(self, user_id: int, new_gender: str) -> bool:
        """Обновляет пол пользователя"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                """
                UPDATE users
                SET gender = ?, gender_changed = 1
                WHERE user_id = ? AND gift_to_user_id IS NULL AND gender_changed = 0
                  AND NOT EXISTS (SELECT 1 FROM users WHERE gift_to_user_id IS NOT NULL)
                """,
                (new_gender, int(user_id)),
            )
            await conn.commit()
            return cur.rowcount > 0

    @serialize_mutations
    async def update_display_name(self, user_id: int, display_name: str) -> bool:
        """Обновляет отображаемое имя пользователя"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                "UPDATE users SET display_name = ? WHERE user_id = ?",
                (display_name, int(user_id)),
            )
            await conn.commit()
            return cur.rowcount > 0

    async def get_user(self, user_id: int) -> Optional[Dict]:
        """Получает данные пользователя"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT * FROM users WHERE user_id = ?", (int(user_id),))
            row = await cur.fetchone()
            return self._row_to_user_dict(row) if row else None

    async def get_user_by_key(self, key: int) -> Optional[Tuple[int, Dict]]:
        """Находит пользователя по ключу"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT * FROM users WHERE key = ?", (int(key),))
            row = await cur.fetchone()
            if row:
                return int(row["user_id"]), self._row_to_user_dict(row)
            return None

    async def search_users(self, query: str) -> List[Tuple[str, Dict]]:
        """Ищет пользователей по запросу (ID, username, имя, ключ, желание)"""
        cleaned_query = query.strip().lstrip("#").lstrip("@")
        query_lower = cleaned_query.lower()
        results: List[Tuple[str, Dict]] = []
        seen_ids = set()

        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT * FROM users")
            rows = await cur.fetchall()
            for row in rows:
                uid_str = str(row["user_id"])
                user_data = self._row_to_user_dict(row)

                if cleaned_query.isascii() and cleaned_query.isdigit() and user_data["key"] == int(cleaned_query):
                    results.append((uid_str, user_data))
                    seen_ids.add(uid_str)
                    continue

                if cleaned_query == uid_str or cleaned_query in uid_str:
                    results.append((uid_str, user_data))
                    seen_ids.add(uid_str)
                    continue

                if query_lower in user_data["username"].lower():
                    results.append((uid_str, user_data))
                    seen_ids.add(uid_str)
                    continue

                if query_lower in user_data["display_name"].lower():
                    results.append((uid_str, user_data))
                    seen_ids.add(uid_str)
                    continue

                if query_lower in user_data["wish"].lower():
                    results.append((uid_str, user_data))
                    seen_ids.add(uid_str)
                    continue

            cur = await conn.execute("SELECT user_id FROM allowed_users ORDER BY rowid")
            allowed_rows = await cur.fetchall()
            for a_row in allowed_rows:
                allowed_str = str(a_row["user_id"])
                if allowed_str not in seen_ids and (
                    cleaned_query == allowed_str or cleaned_query in allowed_str
                ):
                    results.append((allowed_str, {"registered": False, "username": "", "display_name": ""}))
                    seen_ids.add(allowed_str)

        return results

    async def is_user_registered(self, user_id: int) -> bool:
        """Проверяет, зарегистрирован ли пользователь"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT registered FROM users WHERE user_id = ?", (int(user_id),))
            row = await cur.fetchone()
            return bool(row and row["registered"])

    @serialize_mutations
    async def generate_unique_key(self) -> int:
        """Генерирует уникальный случайный 5-значный код подарка (10000-99999) для полной анонимности"""
        async with self._get_conn() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            key = await self._find_available_key(conn)
            await conn.execute("INSERT OR IGNORE INTO reserved_keys (key) VALUES (?)", (key,))
            await conn.commit()
            return key

    @staticmethod
    async def _find_available_key(conn: aiosqlite.Connection) -> int:
        cur = await conn.execute("SELECT key FROM reserved_keys UNION SELECT key FROM users")
        used_keys = {int(r["key"]) for r in await cur.fetchall()}

        key = None
        for _ in range(10000):
            candidate = random.randint(10000, 99999)
            if candidate not in used_keys:
                key = candidate
                break

        if key is None:
            cur = await conn.execute("SELECT value FROM meta WHERE key = 'next_key'")
            row = await cur.fetchone()
            next_key = int(row["value"]) if row else 100000
            key = max(next_key, 100000)
            while key in used_keys:
                key += 1
            await conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('next_key', ?)",
                (str(key + 1),),
            )
        return key

    @serialize_mutations
    async def release_reserved_key(self, key: int) -> None:
        """Освобождает зарезервированный ключ при отмене регистрации"""
        async with self._get_conn() as conn:
            await conn.execute("DELETE FROM reserved_keys WHERE key = ?", (int(key),))
            await conn.commit()

    @staticmethod
    def _has_complete_distribution_map(users_map: Dict[int, Dict]) -> bool:
        """Синхронно проверяет, завершено ли полное распределение без нарушений"""
        if not users_map:
            return False
        participants = list(users_map.keys())
        receivers = []
        for giver_id, user_data in users_map.items():
            receiver_id = user_data.get("gift_to_user_id")
            if receiver_id is None:
                return False
            try:
                receiver_id_int = int(receiver_id)
            except (TypeError, ValueError):
                return False
            if receiver_id_int == giver_id:
                return False
            receivers.append(receiver_id_int)

        return len(set(receivers)) == len(participants) and set(receivers) == set(participants)

    async def _fetch_users_map(self, conn: aiosqlite.Connection) -> Dict[int, Dict]:
        cur = await conn.execute("SELECT * FROM users WHERE registered = 1")
        rows = await cur.fetchall()
        return {int(r["user_id"]): self._row_to_user_dict(r) for r in rows}

    async def _fetch_exclusions_set(self, conn: aiosqlite.Connection) -> set[Tuple[int, int]]:
        cur = await conn.execute("SELECT giver_id, receiver_id FROM pair_exclusions")
        rows = await cur.fetchall()
        return {(int(r["giver_id"]), int(r["receiver_id"])) for r in rows}

    @serialize_mutations
    async def add_pair_exclusion(self, giver_id: int, receiver_id: int, mutual: bool = True) -> bool:
        """Добавляет запрет на пару даритель -> получатель (опционально взаимный)"""
        gid = int(giver_id)
        rid = int(receiver_id)
        if gid == rid:
            return False
        async with self._get_conn() as conn:
            cur1 = await conn.execute(
                "INSERT OR IGNORE INTO pair_exclusions (giver_id, receiver_id) VALUES (?, ?)",
                (gid, rid),
            )
            added = cur1.rowcount > 0
            if mutual:
                cur2 = await conn.execute(
                    "INSERT OR IGNORE INTO pair_exclusions (giver_id, receiver_id) VALUES (?, ?)",
                    (rid, gid),
                )
                added = added or (cur2.rowcount > 0)
            await conn.commit()
            return added

    @serialize_mutations
    async def remove_pair_exclusion(self, giver_id: int, receiver_id: int, mutual: bool = False) -> bool:
        """Удаляет запрет на пару даритель -> получатель"""
        gid = int(giver_id)
        rid = int(receiver_id)
        async with self._get_conn() as conn:
            cur = await conn.execute(
                "DELETE FROM pair_exclusions WHERE giver_id = ? AND receiver_id = ?",
                (gid, rid),
            )
            removed = cur.rowcount > 0
            if mutual:
                cur2 = await conn.execute(
                    "DELETE FROM pair_exclusions WHERE giver_id = ? AND receiver_id = ?",
                    (rid, gid),
                )
                removed = removed or (cur2.rowcount > 0)
            await conn.commit()
            return removed

    async def get_pair_exclusions(self) -> List[Tuple[int, int]]:
        """Возвращает список всех исключений пар (giver_id, receiver_id)"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT giver_id, receiver_id FROM pair_exclusions ORDER BY rowid ASC")
            rows = await cur.fetchall()
            return [(int(r["giver_id"]), int(r["receiver_id"])) for r in rows]

    @serialize_mutations
    async def clear_pair_exclusions(self) -> int:
        """Очищает все исключения пар и возвращает количество удалённых записей"""
        async with self._get_conn() as conn:
            cur = await conn.execute("DELETE FROM pair_exclusions")
            await conn.commit()
            return cur.rowcount

    @staticmethod
    def _find_bipartite_matching(
        givers: List[int],
        receivers: List[int],
        exclusions: set[Tuple[int, int]],
    ) -> Optional[Dict[int, int]]:
        """Находит полное паросочетание даритель -> получатель с учётом самоисключений и pair_exclusions"""
        if len(givers) != len(receivers):
            return None
        if not givers:
            return {}

        shuffled_givers = givers.copy()
        random.shuffle(shuffled_givers)
        receiver_to_giver: Dict[int, int] = {}

        def assign_receiver(giver_id: int, seen_receivers: set[int]) -> bool:
            candidates = receivers.copy()
            random.shuffle(candidates)
            for receiver_id in candidates:
                if (
                    receiver_id == giver_id
                    or receiver_id in seen_receivers
                    or (giver_id, receiver_id) in exclusions
                ):
                    continue
                seen_receivers.add(receiver_id)
                previous_giver = receiver_to_giver.get(receiver_id)
                if previous_giver is None or assign_receiver(previous_giver, seen_receivers):
                    receiver_to_giver[receiver_id] = giver_id
                    return True
            return False

        for giver_id in shuffled_givers:
            if not assign_receiver(giver_id, set()):
                return None

        giver_to_receiver = {
            giver_id: receiver_id
            for receiver_id, giver_id in receiver_to_giver.items()
        }
        if len(giver_to_receiver) != len(givers):
            return None
        return giver_to_receiver

    @serialize_mutations
    async def make_distribution(self) -> bool:
        """Создает автоматическое распределение Тайного Санты для оставшихся участников"""
        async with self._get_conn() as conn:
            users_map = await self._fetch_users_map(conn)
            exclusions = await self._fetch_exclusions_set(conn)
            participants = list(users_map.keys())

            remaining_givers = [
                uid for uid in participants if users_map[uid].get("gift_to_user_id") is None
            ]
            if not remaining_givers:
                return False

            already_receivers = {
                int(users_map[uid]["gift_to_user_id"])
                for uid in participants
                if users_map[uid].get("gift_to_user_id") is not None
            }
            remaining_receivers = [
                uid for uid in participants if uid not in already_receivers
            ]
            giver_to_receiver = self._find_bipartite_matching(
                remaining_givers, remaining_receivers, exclusions
            )
            if not giver_to_receiver:
                return False

            for giver_id, receiver_id in giver_to_receiver.items():
                receiver_data = users_map[receiver_id]
                receiver_gender = receiver_data["gender"]
                receiver_name = receiver_data.get("display_name") or receiver_data.get("username") or f"ID {receiver_id}"
                await conn.execute(
                    """
                    UPDATE users
                    SET gift_to_user_id = ?, gift_to_gender = ?, gift_to_name = ?
                    WHERE user_id = ?
                    """,
                    (receiver_id, receiver_gender, receiver_name, giver_id),
                )
                users_map[giver_id]["gift_to_user_id"] = receiver_id

            complete = self._has_complete_distribution_map(users_map)
            await conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('auto_distribution_done', ?)",
                ("1" if complete else "0",),
            )
            await conn.commit()
            return True

    @serialize_mutations
    async def manual_distribution(self, giver_id: int, receiver_id: int) -> bool:
        """Ручное распределение: даритель -> получатель"""
        gid = int(giver_id)
        rid = int(receiver_id)
        if gid == rid:
            return False

        async with self._get_conn() as conn:
            users_map = await self._fetch_users_map(conn)
            if gid not in users_map or rid not in users_map:
                return False
            if users_map[gid].get("gift_to_user_id") is not None:
                return False
            if any(u.get("gift_to_user_id") == rid for u in users_map.values()):
                return False

            exclusions = await self._fetch_exclusions_set(conn)
            if (gid, rid) in exclusions:
                return False

            participants = list(users_map.keys())
            simulated_receivers = {
                u.get("gift_to_user_id")
                for u in users_map.values()
                if u.get("gift_to_user_id") is not None
            }
            simulated_receivers.add(rid)
            remaining_givers = [
                uid for uid in participants
                if uid != gid and users_map[uid].get("gift_to_user_id") is None
            ]
            remaining_receivers = [
                uid for uid in participants
                if uid not in simulated_receivers
            ]
            if self._find_bipartite_matching(remaining_givers, remaining_receivers, exclusions) is None:
                return False

            receiver_data = users_map[rid]
            receiver_gender = receiver_data["gender"]
            receiver_name = receiver_data.get("display_name") or receiver_data.get("username") or f"ID {rid}"

            await conn.execute(
                """
                UPDATE users
                SET gift_to_user_id = ?, gift_to_gender = ?, gift_to_name = ?
                WHERE user_id = ?
                """,
                (rid, receiver_gender, receiver_name, gid),
            )
            await conn.execute(
                "INSERT INTO manual_distributions (giver_id, receiver_id, timestamp) VALUES (?, ?, ?)",
                (gid, rid, datetime.datetime.now().isoformat()),
            )

            users_map[gid]["gift_to_user_id"] = rid
            complete = self._has_complete_distribution_map(users_map)
            await conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('auto_distribution_done', ?)",
                ("1" if complete else "0",),
            )
            await conn.commit()
            return True

    async def get_all_users(self) -> Dict[str, Dict]:
        """Получает всех пользователей (для админа)"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT * FROM users WHERE registered = 1")
            rows = await cur.fetchall()
            return {str(r["user_id"]): self._row_to_user_dict(r) for r in rows}

    async def get_participants_count(self) -> int:
        """Возвращает количество зарегистрированных участников"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE registered = 1")
            row = await cur.fetchone()
            return int(row["cnt"])

    async def is_distribution_done(self) -> bool:
        """Проверяет, выполнено ли распределение"""
        async with self._get_conn() as conn:
            users_map = await self._fetch_users_map(conn)
            return self._has_complete_distribution_map(users_map)

    async def can_perform_auto_distribution(self) -> Tuple[bool, str]:
        """Проверяет, можно ли выполнить автоматическое распределение"""
        count = await self.get_participants_count()
        total_participants = await self.get_total_participants()

        if count < total_participants:
            return False, f"{E_CROSS} <b>Недостаточно участников!</b> Зарегистрировано: <b>{count}/{total_participants}</b>"

        if await self.is_distribution_done():
            return False, f"{E_CROSS} <b>Все участники уже распределены!</b>"

        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE registered = 1 AND gift_to_user_id IS NULL")
            rem_count = int((await cur.fetchone())["cnt"])

        if rem_count == 0:
            return False, f"{E_CROSS} <b>Все участники уже распределены!</b>"

        if rem_count == 1:
            return False, f"{E_CROSS} Остался только один участник для распределения. Нужно распределить его вручную."

        return True, f"{E_CHECK} Можно выполнить автоматическое распределение для оставшихся {rem_count} участников"

    async def get_distribution_status(self) -> str:
        """Получает статус распределения"""
        async with self._get_conn() as conn:
            users_map = await self._fetch_users_map(conn)
            cur = await conn.execute("SELECT COUNT(*) AS cnt FROM manual_distributions")
            manual_count = int((await cur.fetchone())["cnt"])

        status = []
        if self._has_complete_distribution_map(users_map):
            status.append(f"{E_CHECK} Распределение завершено")
        else:
            status.append(f"{E_HOURGLASS} Распределение не завершено")

        status.append(f"{E_PUZZLE} Ручных распределений: <b>{manual_count}</b>")

        total_count = len(users_map)
        distributed = sum(1 for u in users_map.values() if u.get("gift_to_user_id") is not None)
        status.append(f"{E_GIFT} Распределено участников: <b>{distributed}/{total_count}</b>")

        remaining = total_count - distributed
        if remaining > 0:
            status.append(f"{E_HOURGLASS} Осталось распределить: <b>{remaining}</b> участников")

        return "\n".join(status)

    @serialize_mutations
    async def reset_distribution(self) -> bool:
        """Сбрасывает распределение (для админа)"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT value FROM meta WHERE key = 'auto_distribution_done'")
            meta_row = await cur.fetchone()
            auto_done = bool(meta_row and meta_row["value"] == "1")

            cur = await conn.execute("SELECT 1 FROM manual_distributions LIMIT 1")
            has_manual = await cur.fetchone() is not None

            cur = await conn.execute("SELECT 1 FROM users WHERE gift_to_user_id IS NOT NULL LIMIT 1")
            has_assigned = await cur.fetchone() is not None

            if not (auto_done or has_manual or has_assigned):
                return False

            await conn.execute(
                "UPDATE users SET gift_to_user_id = NULL, gift_to_gender = NULL, gift_to_name = ''"
            )
            await conn.execute("DELETE FROM manual_distributions")
            await conn.execute("DELETE FROM pending_notes")
            await conn.execute("DELETE FROM reveal_deliveries")
            await self._set_setting(conn, "reveal_done", "0")
            await conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('auto_distribution_done', '0')"
            )
            await conn.commit()
            return True

    async def get_unregistered_users(self) -> List[int]:
        """Получает список незарегистрированных пользователей с доступом к боту"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                """
                SELECT a.user_id
                FROM allowed_users a
                LEFT JOIN users u ON a.user_id = u.user_id
                WHERE u.user_id IS NULL
                ORDER BY a.rowid
                """
            )
            rows = await cur.fetchall()
            return [int(r["user_id"]) for r in rows]

    @serialize_mutations
    async def update_last_reminder(self, user_id: int) -> None:
        """Обновляет дату последнего напоминания"""
        async with self._get_conn() as conn:
            await conn.execute(
                "INSERT OR REPLACE INTO reminders_sent (user_id, sent_at) VALUES (?, ?)",
                (int(user_id), datetime.datetime.now().isoformat()),
            )
            await conn.commit()

    async def get_last_reminder(self, user_id: int) -> Optional[datetime.datetime]:
        """Получает дату последнего напоминания"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                "SELECT sent_at FROM reminders_sent WHERE user_id = ?",
                (int(user_id),),
            )
            row = await cur.fetchone()
            return datetime.datetime.fromisoformat(row["sent_at"]) if row else None

    async def create_backup(self, prefix: str = "backup") -> str:
        """Создает консистентную резервную копию SQLite базы данных"""
        self._ensure_backup_dir()
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = os.path.join(BACKUP_DIR, f"{prefix}_{timestamp}.db")
        counter = 2
        while os.path.exists(backup_path):
            backup_path = os.path.join(BACKUP_DIR, f"{prefix}_{timestamp}_{counter}.db")
            counter += 1

        async with self._get_conn() as src_conn:
            async with aiosqlite.connect(backup_path) as dst_conn:
                await src_conn.backup(dst_conn)

        return backup_path

    def rotate_auto_backups(self, keep: int = 7) -> int:
        """Удаляет старые автоматические бэкапы (auto_backup_*.db), оставляя последние keep штук"""
        self._ensure_backup_dir()
        keep = max(1, int(keep))
        files = sorted(
            [
                f for f in os.listdir(BACKUP_DIR)
                if f.startswith("auto_backup_") and f.endswith(".db")
            ],
            reverse=True,
        )
        removed = 0
        for old_file in files[keep:]:
            try:
                os.remove(os.path.join(BACKUP_DIR, old_file))
                removed += 1
            except OSError as e:
                logging.warning("Не удалось удалить старый автобэкап %s: %s", old_file, e)
        return removed

    @staticmethod
    def _write_excel_sync(excel_path: str, headers: List[str], rows: List[List]) -> None:
        """Синхронно формирует и сохраняет Excel-файл через openpyxl"""
        wb = Workbook()
        ws = wb.active
        ws.title = "Участники"
        ws.append(headers)
        for row_index, row in enumerate(rows, start=2):
            for column_index, value in enumerate(row, start=1):
                cell = ws.cell(row=row_index, column=column_index, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"

        for column in ws.columns:
            max_length = 0
            column_letter = column[0].column_letter
            for cell in column:
                try:
                    if cell.value is not None:
                        cell_len = len(str(cell.value))
                        if cell_len > max_length:
                            max_length = cell_len
                except Exception:
                    pass
            ws.column_dimensions[column_letter].width = min(max(max_length + 2, 10), 50)

        wb.save(excel_path)

    async def export_to_excel(self) -> str:
        """Экспортирует данные в Excel"""
        self._ensure_backup_dir()
        users = await self.get_all_users()

        excel_data = []
        has_distributions = False
        for user_id, user_data in users.items():
            row = {
                "ID": user_id,
                "Имя": user_data.get("username", ""),
                "Отображаемое имя": user_data.get("display_name", ""),
                "Ключ": user_data.get("key", ""),
                "Пол": "Мужской" if user_data.get("gender") == "male" else ("Женский" if user_data.get("gender") == "female" else "Не указан"),
                "Желание": user_data.get("wish", ""),
                "Изменений желания": user_data.get("wish_changes", 0),
                "Смена пола": "Да" if user_data.get("gender_changed", False) else "Нет",
                "Дата регистрации": user_data.get("registration_date", ""),
            }

            wish_link = user_data.get("wish_link", "")
            row["Ссылки"] = format_wish_links(wish_link, escape=False) if wish_link else "Нет ссылок"

            if user_data.get("gift_to_user_id"):
                has_distributions = True
                row["Дарит ID"] = user_data["gift_to_user_id"]
                row["Дарит имя"] = user_data.get("gift_to_name", "")
                row["Дарит полу"] = (
                    "Мужской" if user_data.get("gift_to_gender") == "male"
                    else ("Женский" if user_data.get("gift_to_gender") == "female" else "Не указан")
                )

            excel_data.append(row)

        headers = [
            "ID", "Имя", "Отображаемое имя", "Ключ", "Пол",
            "Желание", "Изменений желания", "Смена пола", "Дата регистрации", "Ссылки"
        ]
        if has_distributions:
            headers.extend(["Дарит ID", "Дарит имя", "Дарит полу"])
        rows = [[row.get(h, "") for h in headers] for row in excel_data]

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        excel_path = os.path.join(BACKUP_DIR, f"export_{timestamp}.xlsx")

        await asyncio.to_thread(self._write_excel_sync, excel_path, headers, rows)
        return excel_path

    @serialize_mutations
    async def reset_user_changes(self, user_id: int, reset_type: str = "all") -> bool:
        """Сбрасывает счетчики изменений пользователя"""
        uid = int(user_id)
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT gift_to_user_id FROM users WHERE user_id = ?", (uid,))
            row = await cur.fetchone()
            if not row or row["gift_to_user_id"] is not None:
                return False

            if reset_type in ("wish", "all"):
                await conn.execute("UPDATE users SET wish_changes = 0 WHERE user_id = ?", (uid,))
            if reset_type in ("gender", "all"):
                await conn.execute("UPDATE users SET gender_changed = 0 WHERE user_id = ?", (uid,))

            await conn.commit()
            return True

    async def get_remaining_users_for_distribution(self) -> Tuple[List[int], List[int]]:
        """Получает списки участников, которые еще не распределены как дарители и получатели"""
        async with self._get_conn() as conn:
            users_map = await self._fetch_users_map(conn)

        participants = list(users_map.keys())
        remaining_givers = [
            uid for uid in participants if users_map[uid].get("gift_to_user_id") is None
        ]
        already_receivers = {
            int(users_map[uid]["gift_to_user_id"])
            for uid in participants
            if users_map[uid].get("gift_to_user_id") is not None
        }
        remaining_receivers = [
            uid for uid in participants if uid not in already_receivers
        ]
        return remaining_givers, remaining_receivers

    async def get_santa_for_user(self, receiver_id: int) -> Optional[int]:
        """Возвращает Telegram ID Тайного Санты для указанного получателя"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                "SELECT user_id FROM users WHERE gift_to_user_id = ? LIMIT 1",
                (int(receiver_id),),
            )
            row = await cur.fetchone()
            return int(row["user_id"]) if row else None

    async def get_receiver_for_user(self, giver_id: int) -> Optional[int]:
        """Возвращает Telegram ID получателя для указанного Санты"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                "SELECT gift_to_user_id FROM users WHERE user_id = ?",
                (int(giver_id),),
            )
            row = await cur.fetchone()
            if row and row["gift_to_user_id"] is not None:
                return int(row["gift_to_user_id"])
            return None

    @serialize_mutations
    async def save_anonymous_note(self, from_user_id: int, to_user_id: int, note_type: str, text: str) -> None:
        """Сохраняет анонимную записку (вопрос или ответ) в историю"""
        async with self._get_conn() as conn:
            await self._insert_anonymous_note(conn, from_user_id, to_user_id, note_type, text)
            await conn.commit()

    @staticmethod
    async def _insert_anonymous_note(
        conn: aiosqlite.Connection, from_user_id: int, to_user_id: int, note_type: str, text: str
    ) -> None:
        await conn.execute(
            """
            INSERT INTO anonymous_notes (from_user_id, to_user_id, note_type, text, timestamp)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                int(from_user_id),
                int(to_user_id),
                note_type,
                text,
                datetime.datetime.now().isoformat(),
            ),
        )
        await conn.execute(
            """
            DELETE FROM anonymous_notes
            WHERE id NOT IN (
                SELECT id FROM anonymous_notes ORDER BY id DESC LIMIT 500
            )
            """
        )

    @serialize_mutations
    async def finish_pending_note(self, note_id: str) -> None:
        """Переносит доставленную записку в историю и обновляет статистику."""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT * FROM pending_notes WHERE note_id = ?", (note_id,))
            note = await cur.fetchone()
            if note is None:
                return
            await self._insert_anonymous_note(
                conn, note["sender_id"], note["target_id"], note["note_type"], note["text"]
            )
            await conn.execute("DELETE FROM pending_notes WHERE note_id = ?", (note_id,))
            await conn.execute(
                """INSERT INTO notes_stats (key, value) VALUES ('approved', 1)
                   ON CONFLICT(key) DO UPDATE SET value = value + 1"""
            )
            await conn.commit()

    async def check_anonymous_rate_limit(
        self,
        from_user_id: int,
        limit: int = 5,
        window_seconds: int = 60
    ) -> bool:
        """Проверяет, не превысил ли пользователь лимит отправки записок (учитывая и очередь модерации)"""
        now = datetime.datetime.now()
        uid = int(from_user_id)
        async with self._get_conn() as conn:
            cur = await conn.execute(
                """
                SELECT ts FROM (
                    SELECT timestamp AS ts FROM anonymous_notes WHERE from_user_id = ?
                    UNION ALL
                    SELECT created_at AS ts FROM pending_notes WHERE sender_id = ?
                )
                ORDER BY ts DESC
                LIMIT ?
                """,
                (uid, uid, int(limit)),
            )
            rows = await cur.fetchall()

        count = 0
        for row in rows:
            try:
                note_time = datetime.datetime.fromisoformat(row["ts"])
                if (now - note_time).total_seconds() <= window_seconds:
                    count += 1
                    if count >= limit:
                        return False
                else:
                    break
            except Exception:
                pass
        return True

    async def get_anonymous_notes(self) -> List[Dict]:
        """Возвращает историю анонимных записок"""
        async with self._get_conn() as conn:
            cur = await conn.execute(
                "SELECT from_user_id, to_user_id, note_type, text, timestamp FROM anonymous_notes ORDER BY id ASC"
            )
            rows = await cur.fetchall()
            return [
                {
                    "from_user_id": r["from_user_id"],
                    "to_user_id": r["to_user_id"],
                    "type": r["note_type"],
                    "text": r["text"],
                    "timestamp": r["timestamp"],
                }
                for r in rows
            ]

    async def is_moderation_enabled(self) -> bool:
        """Проверяет, включена ли премодерация записок админом"""
        async with self._get_conn() as conn:
            return await self._get_setting(conn, "moderation_enabled", "1") == "1"

    @serialize_mutations
    async def toggle_moderation(self) -> bool:
        """Переключает статус премодерации записок (ВКЛ / ВЫКЛ)"""
        async with self._get_conn() as conn:
            current = await self._get_setting(conn, "moderation_enabled", "1") == "1"
            new_val = not current
            await self._set_setting(conn, "moderation_enabled", "1" if new_val else "0")
            await conn.commit()
            return new_val

    async def is_reveal_done(self) -> bool:
        """Проверяет, было ли выполнено финальное раскрытие Санты"""
        async with self._get_conn() as conn:
            return await self._get_setting(conn, "reveal_done", "0") == "1"

    @serialize_mutations
    async def set_reveal_done(self, done: bool = True) -> None:
        """Устанавливает статус финального раскрытия Санты"""
        async with self._get_conn() as conn:
            await self._set_setting(conn, "reveal_done", "1" if done else "0")
            await conn.commit()

    async def get_reveal_deliveries(self) -> set[int]:
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT user_id FROM reveal_deliveries")
            return {row["user_id"] for row in await cur.fetchall()}

    @serialize_mutations
    async def record_reveal_delivery(self, user_id: int) -> None:
        async with self._get_conn() as conn:
            await conn.execute("INSERT OR IGNORE INTO reveal_deliveries (user_id) VALUES (?)", (user_id,))
            await conn.commit()

    @serialize_mutations
    async def save_pending_note(
        self,
        note_id: str,
        sender_id: int,
        target_id: int,
        note_type: str,
        text: str,
        sender_role: str = "santa"
    ) -> None:
        """Сохраняет записку в очередь премодерации"""
        async with self._get_conn() as conn:
            await conn.execute(
                """
                INSERT OR REPLACE INTO pending_notes (
                    note_id, sender_id, target_id, note_type, sender_role, text, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    note_id,
                    int(sender_id),
                    int(target_id),
                    note_type,
                    sender_role,
                    text,
                    datetime.datetime.now().isoformat(),
                ),
            )
            await conn.commit()

    async def get_pending_note(self, note_id: str) -> Optional[Dict]:
        """Получает записку из очереди модерации без удаления"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT * FROM pending_notes WHERE note_id = ?", (note_id,))
            row = await cur.fetchone()
            if not row:
                return None
            return {
                "note_id": row["note_id"],
                "sender_id": row["sender_id"],
                "target_id": row["target_id"],
                "note_type": row["note_type"],
                "sender_role": row["sender_role"],
                "text": row["text"],
                "created_at": row["created_at"],
            }

    @serialize_mutations
    async def pop_pending_note(self, note_id: str) -> Optional[Dict]:
        """Извлекает и удаляет записку из очереди модерации"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT * FROM pending_notes WHERE note_id = ?", (note_id,))
            row = await cur.fetchone()
            if not row:
                return None
            await conn.execute("DELETE FROM pending_notes WHERE note_id = ?", (note_id,))
            await conn.commit()
            return {
                "note_id": row["note_id"],
                "sender_id": row["sender_id"],
                "target_id": row["target_id"],
                "note_type": row["note_type"],
                "sender_role": row["sender_role"],
                "text": row["text"],
                "created_at": row["created_at"],
            }

    async def get_distribution_pairs(self) -> List[Dict]:
        """Возвращает список пар распределения (даритель -> получатель) с полной информацией"""
        async with self._get_conn() as conn:
            users_map = await self._fetch_users_map(conn)

        pairs = []
        for giver_id, giver_data in users_map.items():
            receiver_id = giver_data.get("gift_to_user_id")
            if not receiver_id:
                continue
            receiver_data = users_map.get(int(receiver_id), {})
            pairs.append({
                "giver_id": giver_id,
                "giver_name": giver_data.get("display_name") or giver_data.get("username") or f"ID {giver_id}",
                "giver_key": giver_data.get("key"),
                "receiver_id": int(receiver_id),
                "receiver_name": receiver_data.get("display_name") or receiver_data.get("username") or f"ID {receiver_id}",
                "receiver_key": receiver_data.get("key"),
                "receiver_wish": receiver_data.get("wish", "Не указано"),
            })
        return pairs

    async def get_anonymity_mode(self) -> str:
        """Режим раскрытия подопечного: 'code', 'name', 'gender'"""
        async with self._get_conn() as conn:
            return await self._get_setting(conn, "anonymity_mode", "code")

    @serialize_mutations
    async def cycle_anonymity_mode(self) -> str:
        """Переключает режим раскрытия подопечного по кругу: code -> name -> gender -> code"""
        modes = ["code", "name", "gender"]
        async with self._get_conn() as conn:
            curr = await self._get_setting(conn, "anonymity_mode", "code")
            idx = modes.index(curr) if curr in modes else 0
            new_mode = modes[(idx + 1) % len(modes)]
            await self._set_setting(conn, "anonymity_mode", new_mode)
            await conn.commit()
            return new_mode

    async def is_filter_enabled(self) -> bool:
        """Включен ли фильтр стоп-слов деанонимизации"""
        async with self._get_conn() as conn:
            return await self._get_setting(conn, "filter_enabled", "1") == "1"

    @serialize_mutations
    async def toggle_filter(self) -> bool:
        """Переключает фильтр стоп-слов"""
        async with self._get_conn() as conn:
            curr = await self._get_setting(conn, "filter_enabled", "1") == "1"
            new_val = not curr
            await self._set_setting(conn, "filter_enabled", "1" if new_val else "0")
            await conn.commit()
            return new_val

    async def is_chat_enabled(self) -> bool:
        """Включен ли анонимный чат «Санта - Подопечный»"""
        async with self._get_conn() as conn:
            return await self._get_setting(conn, "chat_enabled", "1") == "1"

    @serialize_mutations
    async def toggle_chat(self) -> bool:
        """Переключает работу анонимного чата"""
        async with self._get_conn() as conn:
            curr = await self._get_setting(conn, "chat_enabled", "1") == "1"
            new_val = not curr
            await self._set_setting(conn, "chat_enabled", "1" if new_val else "0")
            await conn.commit()
            return new_val

    async def get_notes_stats(self) -> Dict[str, int]:
        """Возвращает статистику анонимных записок"""
        async with self._get_conn() as conn:
            cur = await conn.execute("SELECT key, value FROM notes_stats")
            rows = await cur.fetchall()
            stats = {r["key"]: int(r["value"]) for r in rows}
            return {
                "sent": stats.get("sent", 0),
                "approved": stats.get("approved", 0),
                "rejected": stats.get("rejected", 0),
            }

    @serialize_mutations
    async def increment_notes_stat(self, key: str) -> None:
        """Увеличивает счетчик статистики записок (sent, approved, rejected)"""
        async with self._get_conn() as conn:
            await conn.execute(
                """
                INSERT INTO notes_stats (key, value) VALUES (?, 1)
                ON CONFLICT(key) DO UPDATE SET value = value + 1
                """,
                (key,),
            )
            await conn.commit()


# Глобальный экземпляр базы данных
db = Database(DB_PATH)
