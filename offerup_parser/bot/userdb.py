"""Хранилище пользовательских данных: профили, пресеты, настройки, показы.

Отделено от `storage.Database` намеренно. В SQLite остаётся кэш обхода —
объявления, продавцы, пройденные страницы; его не жалко потерять, он
восстанавливается следующим прогоном. Здесь же лежит то, что терять нельзя:
балансы, подписки, сохранённые пресеты и история показов.

Основной бэкенд — PostgreSQL (на Railway подключается переменной DATABASE_URL).
Если её нет, всё уезжает в локальный SQLite: так бот запускается на машине
разработчика без поднятой базы.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from ..storage import Database

log = logging.getLogger(__name__)

# Поля профиля, которые разрешено менять снаружи.
USER_FIELDS = ("balance", "bonus_minutes", "total_spent", "subscription_until")

POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id            BIGINT PRIMARY KEY,
    balance            DOUBLE PRECISION NOT NULL DEFAULT 0,
    bonus_minutes      INTEGER          NOT NULL DEFAULT 0,
    total_spent        DOUBLE PRECISION NOT NULL DEFAULT 0,
    subscription_until TIMESTAMPTZ,
    created_at         TIMESTAMPTZ      NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS presets (
    chat_id    BIGINT      NOT NULL,
    name       TEXT        NOT NULL,
    filters    JSONB       NOT NULL,
    scope      TEXT        NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, name)
);

CREATE TABLE IF NOT EXISTS chat_settings (
    chat_id      BIGINT PRIMARY KEY,
    repeat_hours TEXT
);

CREATE TABLE IF NOT EXISTS shown (
    chat_id    BIGINT      NOT NULL,
    listing_id TEXT        NOT NULL,
    sent_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, listing_id)
);

CREATE INDEX IF NOT EXISTS idx_shown_sent ON shown (chat_id, sent_at);

CREATE TABLE IF NOT EXISTS listing_views (
    listing_id TEXT PRIMARY KEY,
    views      INTEGER NOT NULL DEFAULT 0
);
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PostgresStore:
    """Пользовательские данные в PostgreSQL."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._pool: Any = None

    async def connect(self) -> None:
        import asyncpg

        # Railway отдаёт DSN вида postgres://…, asyncpg ждёт postgresql://.
        dsn = self.dsn.replace("postgres://", "postgresql://", 1)
        self._pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
        async with self._pool.acquire() as connection:
            await connection.execute(POSTGRES_SCHEMA)
        log.info("пользовательские данные: PostgreSQL")

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()

    # -- профиль -------------------------------------------------------------

    async def get_user(self, user_id: int) -> dict[str, Any]:
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                "INSERT INTO users (user_id) VALUES ($1) "
                "ON CONFLICT (user_id) DO UPDATE SET user_id = EXCLUDED.user_id "
                "RETURNING *",
                user_id,
            )
        return {
            "user_id": row["user_id"],
            "balance": float(row["balance"] or 0),
            "bonus_minutes": int(row["bonus_minutes"] or 0),
            "total_spent": float(row["total_spent"] or 0),
            "subscription_until": (
                row["subscription_until"].isoformat() if row["subscription_until"] else None
            ),
            "created_at": row["created_at"].isoformat() if row["created_at"] else "",
        }

    async def update_user(self, user_id: int, **fields: Any) -> None:
        unknown = set(fields) - set(USER_FIELDS)
        if unknown:
            raise ValueError(f"неизвестные поля профиля: {', '.join(sorted(unknown))}")
        if not fields:
            return
        await self.get_user(user_id)
        assignments = ", ".join(f"{key} = ${i}" for i, key in enumerate(fields, start=2))
        async with self._pool.acquire() as connection:
            await connection.execute(
                f"UPDATE users SET {assignments} WHERE user_id = $1",
                user_id,
                *fields.values(),
            )

    # -- пресеты -------------------------------------------------------------

    async def save_preset(self, chat_id: int, name: str, filters: dict, scope: str) -> None:
        async with self._pool.acquire() as connection:
            await connection.execute(
                "INSERT INTO presets (chat_id, name, filters, scope) VALUES ($1, $2, $3, $4) "
                "ON CONFLICT (chat_id, name) DO UPDATE "
                "SET filters = EXCLUDED.filters, scope = EXCLUDED.scope, created_at = now()",
                chat_id,
                name,
                json.dumps(filters, ensure_ascii=False),
                scope,
            )

    async def list_presets(self, chat_id: int) -> list[dict[str, Any]]:
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                "SELECT name, filters, scope FROM presets "
                "WHERE chat_id = $1 ORDER BY created_at DESC",
                chat_id,
            )
        presets = []
        for row in rows:
            raw = row["filters"]
            filters = json.loads(raw) if isinstance(raw, str) else raw
            presets.append({"name": row["name"], "filters": filters, "scope": row["scope"]})
        return presets

    async def delete_preset(self, chat_id: int, name: str) -> bool:
        async with self._pool.acquire() as connection:
            result = await connection.execute(
                "DELETE FROM presets WHERE chat_id = $1 AND name = $2", chat_id, name
            )
        return result.endswith("1")

    # -- настройки чата ------------------------------------------------------

    async def get_chat_settings(self, chat_id: int) -> dict[str, Any]:
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                "SELECT repeat_hours FROM chat_settings WHERE chat_id = $1", chat_id
            )
        return {"repeat_hours": row["repeat_hours"]} if row else {}

    async def set_chat_setting(self, chat_id: int, key: str, value: Any) -> None:
        if key != "repeat_hours":
            raise ValueError(f"неизвестная настройка: {key}")
        async with self._pool.acquire() as connection:
            await connection.execute(
                "INSERT INTO chat_settings (chat_id, repeat_hours) VALUES ($1, $2) "
                "ON CONFLICT (chat_id) DO UPDATE SET repeat_hours = EXCLUDED.repeat_hours",
                chat_id,
                str(value),
            )

    # -- история показов -----------------------------------------------------

    async def mark_shown(self, chat_id: int, listing_id: str) -> None:
        async with self._pool.acquire() as connection:
            await connection.execute(
                "INSERT INTO shown (chat_id, listing_id) VALUES ($1, $2) "
                "ON CONFLICT (chat_id, listing_id) DO UPDATE SET sent_at = now()",
                chat_id,
                listing_id,
            )

    async def shown_recently(self, chat_id: int, hours: float | None) -> set[str]:
        query = "SELECT listing_id FROM shown WHERE chat_id = $1"
        params: list[Any] = [chat_id]
        if hours is not None:
            query += " AND sent_at >= $2"
            params.append(_utcnow() - timedelta(hours=hours))
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(query, *params)
        return {row["listing_id"] for row in rows}

    async def forget_shown(self, chat_id: int) -> int:
        async with self._pool.acquire() as connection:
            result = await connection.execute("DELETE FROM shown WHERE chat_id = $1", chat_id)
        return int(result.rsplit(" ", 1)[-1] or 0)

    async def bump_views(self, listing_id: str) -> int:
        """Отметить показ и вернуть, сколько раз показывали ДО этого."""
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                "INSERT INTO listing_views (listing_id, views) VALUES ($1, 1) "
                "ON CONFLICT (listing_id) DO UPDATE SET views = listing_views.views + 1 "
                "RETURNING views",
                listing_id,
            )
        return int(row["views"]) - 1


class SqliteStore:
    """Запасной бэкенд: те же данные в локальном SQLite.

    Нужен, чтобы бот запускался без поднятого PostgreSQL. Синхронные вызовы
    уводятся в поток, чтобы не блокировать цикл событий.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._db: Database | None = None

    async def connect(self) -> None:
        self._db = Database(self.path)  # только локальный файл, без PostgreSQL
        log.warning(
            "пользовательские данные: SQLite (%s). Для продакшена задайте DATABASE_URL — "
            "без него профили, пресеты и подписки живут только на этом диске.",
            self.path,
        )

    async def close(self) -> None:
        if self._db is not None:
            await asyncio.to_thread(self._db.close)

    def _call(self, name: str, *args: Any, **kwargs: Any):
        return asyncio.to_thread(getattr(self._db, name), *args, **kwargs)

    async def get_user(self, user_id: int) -> dict[str, Any]:
        return await self._call("get_user", user_id)

    async def update_user(self, user_id: int, **fields: Any) -> None:
        await self._call("update_user", user_id, **fields)

    async def save_preset(self, chat_id: int, name: str, filters: dict, scope: str) -> None:
        await self._call("save_preset", chat_id, name, filters, scope)

    async def list_presets(self, chat_id: int) -> list[dict[str, Any]]:
        return await self._call("list_presets", chat_id)

    async def delete_preset(self, chat_id: int, name: str) -> bool:
        return await self._call("delete_preset", chat_id, name)

    async def get_chat_settings(self, chat_id: int) -> dict[str, Any]:
        return await self._call("get_chat_settings", chat_id)

    async def set_chat_setting(self, chat_id: int, key: str, value: Any) -> None:
        await self._call("set_chat_setting", chat_id, key, value)

    async def mark_shown(self, chat_id: int, listing_id: str) -> None:
        await self._call("mark_shown", chat_id, listing_id)

    async def shown_recently(self, chat_id: int, hours: float | None) -> set[str]:
        return await self._call("shown_recently", chat_id, hours)

    async def forget_shown(self, chat_id: int) -> int:
        return await self._call("forget_shown", chat_id)

    async def bump_views(self, listing_id: str) -> int:
        return await self._call("bump_views", listing_id)


Store = PostgresStore | SqliteStore


async def create_store(database_url: str | None, sqlite_path: str) -> Store:
    """Поднять хранилище: PostgreSQL при наличии DSN, иначе SQLite."""
    if database_url:
        store: Store = PostgresStore(database_url)
    else:
        store = SqliteStore(sqlite_path)
    await store.connect()
    return store
