"""SQLite persistence for conversations, processed-message guards, and memory."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

MEMBER_CATEGORIES = frozenset({"fact", "preference", "nickname", "running_joke", "plan"})
SHARED_CATEGORIES = frozenset({"running_joke", "group_event", "group_lore"})
ALL_CATEGORIES = MEMBER_CATEGORIES | SHARED_CATEGORIES

MAX_MEMORY_CHARS = 280
MAX_LOGGED_MESSAGE_CHARS = 4000


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_db_ts(value: datetime | None) -> str:
    moment = value or utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _from_db_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class MessageRecord:
    message_id: int
    channel_id: int
    author_id: int
    author_name: str
    is_bot: bool
    content: str
    created_at: datetime
    reply_to_id: int | None = None


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    category: str
    content: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ClearResult:
    member_memories: int
    members: int
    messages: int
    bot_replies: int

    @property
    def total(self) -> int:
        return self.member_memories + self.members + self.messages + self.bot_replies


@dataclass(frozen=True, slots=True)
class GuildSettings:
    guild_id: int
    auto_channel_id: int | None = None
    outside_mentions: bool = False
    updated_at: datetime | None = None


class Database:
    """Small synchronous SQLite wrapper. Calls are short and serialized."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS members (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT NOT NULL,
                username TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                interaction_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS member_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                content TEXT NOT NULL COLLATE NOCASE,
                source_message_id INTEGER,
                created_at TEXT NOT NULL,
                UNIQUE (guild_id, user_id, content)
            );
            CREATE INDEX IF NOT EXISTS idx_member_memories_member
                ON member_memories (guild_id, user_id, id);

            CREATE TABLE IF NOT EXISTS server_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                content TEXT NOT NULL COLLATE NOCASE,
                source_message_id INTEGER,
                created_at TEXT NOT NULL,
                UNIQUE (guild_id, content)
            );
            CREATE INDEX IF NOT EXISTS idx_server_memories_guild
                ON server_memories (guild_id, id);

            CREATE TABLE IF NOT EXISTS message_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL UNIQUE,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                author_id INTEGER NOT NULL,
                author_name TEXT NOT NULL,
                is_bot INTEGER NOT NULL DEFAULT 0,
                content TEXT NOT NULL,
                reply_to_id INTEGER,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_message_log_channel
                ON message_log (guild_id, channel_id, message_id);

            CREATE TABLE IF NOT EXISTS processed_messages (
                message_id INTEGER PRIMARY KEY,
                processed_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS member_resets (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                cleared_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS guild_settings (
                guild_id INTEGER PRIMARY KEY,
                auto_channel_id INTEGER,
                outside_mentions INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

    # ------------------------------------------------------------------ members

    def touch_member(
        self,
        *,
        guild_id: int,
        user_id: int,
        display_name: str,
        username: str,
        increment: bool = True,
        now: datetime | None = None,
    ) -> None:
        stamp = _to_db_ts(now)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO members
                    (guild_id, user_id, display_name, username, first_seen, last_seen,
                     interaction_count)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (guild_id, user_id) DO UPDATE SET
                    display_name = excluded.display_name,
                    username = excluded.username,
                    last_seen = excluded.last_seen,
                    interaction_count = members.interaction_count + excluded.interaction_count
                """,
                (
                    guild_id,
                    user_id,
                    display_name[:100] or username[:100] or "unknown",
                    username[:100],
                    stamp,
                    stamp,
                    1 if increment else 0,
                ),
            )
            self._conn.commit()

    def member_exists(self, guild_id: int, user_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM members WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ).fetchone()
            return row is not None

    def get_member_display_name(self, guild_id: int, user_id: int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT display_name FROM members WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ).fetchone()
            return str(row["display_name"]) if row else None

    # --------------------------------------------------------------- message log

    def log_message(
        self,
        *,
        message_id: int,
        guild_id: int,
        channel_id: int,
        author_id: int,
        author_name: str,
        is_bot: bool,
        content: str,
        created_at: datetime | None = None,
        reply_to_id: int | None = None,
    ) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO message_log
                    (message_id, guild_id, channel_id, author_id, author_name, is_bot,
                     content, reply_to_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(message_id),
                    int(guild_id),
                    int(channel_id),
                    int(author_id),
                    (author_name or "unknown")[:100],
                    1 if is_bot else 0,
                    (content or "")[:MAX_LOGGED_MESSAGE_CHARS],
                    int(reply_to_id) if reply_to_id is not None else None,
                    _to_db_ts(created_at),
                ),
            )
            self._conn.commit()
            return cursor.rowcount == 1

    def recent_channel_messages(
        self,
        *,
        guild_id: int,
        channel_id: int,
        before_message_id: int | None = None,
        limit: int = 18,
    ) -> list[MessageRecord]:
        if limit <= 0:
            return []
        clause = "guild_id = ? AND channel_id = ? AND content <> ''"
        params: list[object] = [guild_id, channel_id]
        if before_message_id is not None:
            clause += " AND message_id < ?"
            params.append(int(before_message_id))
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT message_id, channel_id, author_id, author_name, is_bot, content,
                       reply_to_id, created_at
                FROM message_log
                WHERE {clause}
                ORDER BY message_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        records = [
            MessageRecord(
                message_id=int(row["message_id"]),
                channel_id=int(row["channel_id"]),
                author_id=int(row["author_id"]),
                author_name=str(row["author_name"]),
                is_bot=bool(row["is_bot"]),
                content=str(row["content"]),
                reply_to_id=int(row["reply_to_id"]) if row["reply_to_id"] is not None else None,
                created_at=_from_db_ts(row["created_at"]),
            )
            for row in rows
        ]
        records.reverse()
        return records

    # ------------------------------------------------------------------- memory

    def _was_cleared_after(
        self, guild_id: int, user_id: int, source_created_at: datetime | None
    ) -> bool:
        """True if the source message predates the member's most recent memory clear."""
        if source_created_at is None:
            return False
        row = self._conn.execute(
            "SELECT cleared_at FROM member_resets WHERE guild_id = ? AND user_id = ?",
            (int(guild_id), int(user_id)),
        ).fetchone()
        if row is None:
            return False
        cleared_at = _from_db_ts(row["cleared_at"])
        return _normalize_utc(source_created_at) <= cleared_at

    def add_member_memory(
        self,
        *,
        guild_id: int,
        user_id: int,
        category: str,
        content: str,
        source_message_id: int | None = None,
        source_created_at: datetime | None = None,
        created_at: datetime | None = None,
    ) -> bool:
        category = category.strip().lower()
        content = " ".join(content.split()).strip()
        if category not in MEMBER_CATEGORIES or not content:
            return False
        content = content[:MAX_MEMORY_CHARS]
        with self._lock:
            if not self.member_exists(guild_id, user_id):
                return False
            if self._was_cleared_after(guild_id, user_id, source_created_at):
                return False
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO member_memories
                    (guild_id, user_id, category, content, source_message_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    int(guild_id),
                    int(user_id),
                    category,
                    content,
                    int(source_message_id) if source_message_id is not None else None,
                    _to_db_ts(created_at),
                ),
            )
            self._conn.commit()
            return cursor.rowcount == 1

    def get_member_memories(
        self, *, guild_id: int, user_id: int, limit: int = 20
    ) -> list[MemoryRecord]:
        if limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT category, content, created_at
                FROM member_memories
                WHERE guild_id = ? AND user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(guild_id), int(user_id), int(limit)),
            ).fetchall()
        records = [
            MemoryRecord(
                category=str(row["category"]),
                content=str(row["content"]),
                created_at=_from_db_ts(row["created_at"]),
            )
            for row in rows
        ]
        records.reverse()
        return records

    def add_shared_memory(
        self,
        *,
        guild_id: int,
        category: str,
        content: str,
        source_message_id: int | None = None,
        source_member_id: int | None = None,
        source_created_at: datetime | None = None,
        created_at: datetime | None = None,
    ) -> bool:
        category = category.strip().lower()
        content = " ".join(content.split()).strip()
        if category not in SHARED_CATEGORIES or not content:
            return False
        content = content[:MAX_MEMORY_CHARS]
        with self._lock:
            if source_member_id is not None:
                if not self.member_exists(guild_id, source_member_id):
                    return False
                if self._was_cleared_after(guild_id, source_member_id, source_created_at):
                    return False
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO server_memories
                    (guild_id, category, content, source_message_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    int(guild_id),
                    category,
                    content,
                    int(source_message_id) if source_message_id is not None else None,
                    _to_db_ts(created_at),
                ),
            )
            self._conn.commit()
            return cursor.rowcount == 1

    def get_shared_memories(self, *, guild_id: int, limit: int = 15) -> list[MemoryRecord]:
        if limit <= 0:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT category, content, created_at
                FROM server_memories
                WHERE guild_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(guild_id), int(limit)),
            ).fetchall()
        records = [
            MemoryRecord(
                category=str(row["category"]),
                content=str(row["content"]),
                created_at=_from_db_ts(row["created_at"]),
            )
            for row in rows
        ]
        records.reverse()
        return records

    def clear_member_data(
        self,
        *,
        guild_id: int,
        user_id: int,
        cleared_at: datetime | None = None,
    ) -> ClearResult:
        """Erase one member's private notes, profile, messages, and direct bot replies."""
        with self._lock:
            cursor = self._conn.execute(
                """
                DELETE FROM message_log
                WHERE guild_id = ? AND is_bot = 1
                  AND reply_to_id IN (
                      SELECT message_id FROM message_log
                      WHERE guild_id = ? AND author_id = ? AND is_bot = 0
                  )
                """,
                (int(guild_id), int(guild_id), int(user_id)),
            )
            bot_replies = max(cursor.rowcount, 0)

            cursor = self._conn.execute(
                "DELETE FROM message_log WHERE guild_id = ? AND author_id = ? AND is_bot = 0",
                (int(guild_id), int(user_id)),
            )
            messages = max(cursor.rowcount, 0)

            cursor = self._conn.execute(
                "DELETE FROM member_memories WHERE guild_id = ? AND user_id = ?",
                (int(guild_id), int(user_id)),
            )
            memories = max(cursor.rowcount, 0)

            cursor = self._conn.execute(
                "DELETE FROM members WHERE guild_id = ? AND user_id = ?",
                (int(guild_id), int(user_id)),
            )
            members = max(cursor.rowcount, 0)

            self._conn.execute(
                """
                INSERT INTO member_resets (guild_id, user_id, cleared_at)
                VALUES (?, ?, ?)
                ON CONFLICT (guild_id, user_id) DO UPDATE SET cleared_at = excluded.cleared_at
                """,
                (int(guild_id), int(user_id), _to_db_ts(cleared_at)),
            )
            self._conn.commit()
            return ClearResult(memories, members, messages, bot_replies)

    # ---------------------------------------------------------- guild settings

    def get_guild_settings(self, guild_id: int) -> GuildSettings:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT guild_id, auto_channel_id, outside_mentions, updated_at
                FROM guild_settings
                WHERE guild_id = ?
                """,
                (int(guild_id),),
            ).fetchone()
        if row is None:
            return GuildSettings(guild_id=int(guild_id))
        return GuildSettings(
            guild_id=int(row["guild_id"]),
            auto_channel_id=(
                int(row["auto_channel_id"]) if row["auto_channel_id"] is not None else None
            ),
            outside_mentions=bool(row["outside_mentions"]),
            updated_at=_from_db_ts(row["updated_at"]),
        )

    def _save_guild_settings(
        self,
        *,
        guild_id: int,
        auto_channel_id: int | None,
        outside_mentions: bool,
        now: datetime | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO guild_settings
                    (guild_id, auto_channel_id, outside_mentions, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (guild_id) DO UPDATE SET
                    auto_channel_id = excluded.auto_channel_id,
                    outside_mentions = excluded.outside_mentions,
                    updated_at = excluded.updated_at
                """,
                (
                    int(guild_id),
                    int(auto_channel_id) if auto_channel_id is not None else None,
                    1 if outside_mentions else 0,
                    _to_db_ts(now),
                ),
            )
            self._conn.commit()

    def set_guild_auto_channel(
        self,
        *,
        guild_id: int,
        channel_id: int,
        outside_mentions: bool | None = None,
        now: datetime | None = None,
    ) -> GuildSettings:
        current = self.get_guild_settings(guild_id)
        outside = current.outside_mentions if outside_mentions is None else bool(outside_mentions)
        self._save_guild_settings(
            guild_id=guild_id,
            auto_channel_id=channel_id,
            outside_mentions=outside,
            now=now,
        )
        return self.get_guild_settings(guild_id)

    def set_guild_outside_mentions(
        self, *, guild_id: int, enabled: bool, now: datetime | None = None
    ) -> GuildSettings:
        current = self.get_guild_settings(guild_id)
        self._save_guild_settings(
            guild_id=guild_id,
            auto_channel_id=current.auto_channel_id,
            outside_mentions=bool(enabled),
            now=now,
        )
        return self.get_guild_settings(guild_id)

    def clear_guild_settings(self, guild_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM guild_settings WHERE guild_id = ?", (int(guild_id),)
            )
            self._conn.commit()

    # ---------------------------------------------------------- response guard

    def claim_message(self, message_id: int) -> bool:
        """Atomically mark a triggering message as handled. True only for the first caller."""
        with self._lock:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO processed_messages (message_id, processed_at) VALUES (?, ?)",
                (int(message_id), _to_db_ts(None)),
            )
            self._conn.commit()
            return cursor.rowcount == 1

    def is_processed(self, message_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM processed_messages WHERE message_id = ?",
                (int(message_id),),
            ).fetchone()
            return row is not None

    def prune_processed(self, *, older_than_days: int = 30) -> int:
        cutoff = utc_now() - timedelta(days=older_than_days)
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM processed_messages WHERE processed_at < ?",
                (_to_db_ts(cutoff),),
            )
            self._conn.commit()
            return max(cursor.rowcount, 0)
