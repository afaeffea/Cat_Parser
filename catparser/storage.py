"""Хранилище: SQLite как кэш и точка возобновления + выгрузка в CSV/XLSX/JSON.

Зачем база, а не просто файл на выходе:
  * продавец запрашивается один раз и переиспользуется всеми его объявлениями;
  * пройденные страницы отмечаются, поэтому прерванный прогон продолжается с места остановки;
  * фильтр можно поменять и пересобрать выгрузку вообще без обращений к сайту.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from .models import EXPORT_COLUMNS, Listing, Seller, listing_to_row

SCHEMA = """
CREATE TABLE IF NOT EXISTS sellers (
    seller_id       TEXT PRIMARY KEY,
    name            TEXT,
    items_sold      INTEGER NOT NULL DEFAULT 0,
    items_purchased INTEGER NOT NULL DEFAULT 0,
    rating_avg      REAL,
    reviews_count   INTEGER NOT NULL DEFAULT 0,
    joined          TEXT,
    is_business     INTEGER NOT NULL DEFAULT 0,
    is_premium      INTEGER NOT NULL DEFAULT 0,
    is_verified     INTEGER NOT NULL DEFAULT 0,
    active_listings INTEGER NOT NULL DEFAULT 0,
    active_listings_exact INTEGER NOT NULL DEFAULT 1,
    last_active     TEXT,
    response_time   TEXT,
    location        TEXT,
    avatar_url      TEXT,
    fetched_at      TEXT,
    platform        TEXT NOT NULL DEFAULT 'offerup'
);

CREATE TABLE IF NOT EXISTS listings (
    listing_id       TEXT PRIMARY KEY,
    title            TEXT,
    price            REAL,
    original_price   REAL,
    condition        INTEGER,
    category_id      TEXT,
    category_path    TEXT,
    description      TEXT,
    post_date        TEXT,
    state            TEXT,
    location_name    TEXT,
    country          TEXT,
    latitude         REAL,
    longitude        REAL,
    shipping_enabled INTEGER NOT NULL DEFAULT 0,
    local_pickup     INTEGER NOT NULL DEFAULT 0,
    photo_url        TEXT,
    photo_count      INTEGER NOT NULL DEFAULT 0,
    seller_id        TEXT,
    source_city      TEXT,
    -- Кэш общий на все площадки, поэтому объявление помнит, откуда оно:
    -- по этому полю собирается ссылка и разводятся одинаковые номера.
    platform         TEXT NOT NULL DEFAULT 'offerup',
    source_url       TEXT,
    scraped_at       TEXT,
    FOREIGN KEY (seller_id) REFERENCES sellers (seller_id)
);

CREATE INDEX IF NOT EXISTS idx_listings_seller ON listings (seller_id);
CREATE INDEX IF NOT EXISTS idx_listings_category ON listings (category_id);

-- Что и кому бот уже присылал: основа защиты от повторов в выдаче.
CREATE TABLE IF NOT EXISTS shown (
    chat_id    INTEGER NOT NULL,
    listing_id TEXT    NOT NULL,
    sent_at    TEXT    NOT NULL,
    PRIMARY KEY (chat_id, listing_id)
);

CREATE INDEX IF NOT EXISTS idx_shown_sent ON shown (chat_id, sent_at);

-- Сохранённые наборы фильтров, чтобы не проходить мастер заново.
CREATE TABLE IF NOT EXISTS presets (
    chat_id    INTEGER NOT NULL,
    name       TEXT    NOT NULL,
    filters    TEXT    NOT NULL,
    scope      TEXT    NOT NULL,
    created_at TEXT    NOT NULL,
    PRIMARY KEY (chat_id, name)
);

-- Профиль пользователя: баланс, бонусы, подписка.
CREATE TABLE IF NOT EXISTS users (
    user_id            INTEGER PRIMARY KEY,
    balance            REAL    NOT NULL DEFAULT 0,
    bonus_minutes      INTEGER NOT NULL DEFAULT 0,
    total_spent        REAL    NOT NULL DEFAULT 0,
    subscription_until TEXT,
    created_at         TEXT    NOT NULL
);

-- Сколько раз объявление уже уходило пользователям.
CREATE TABLE IF NOT EXISTS listing_views (
    listing_id TEXT PRIMARY KEY,
    views      INTEGER NOT NULL DEFAULT 0
);

-- Настройки конкретного чата, перекрывающие значения из .env.
CREATE TABLE IF NOT EXISTS chat_settings (
    chat_id    INTEGER PRIMARY KEY,
    tz_offset  REAL,
    repeat_hours TEXT
);

-- Отметки пройденных страниц ленты: основа для --resume.
CREATE TABLE IF NOT EXISTS crawl_state (
    category_id TEXT NOT NULL,
    zip_code    TEXT NOT NULL,
    page        INTEGER NOT NULL,
    tiles       INTEGER NOT NULL DEFAULT 0,
    done_at     TEXT,
    PRIMARY KEY (category_id, zip_code, page)
);
"""

SELLER_COLUMNS = (
    "seller_id", "name", "items_sold", "items_purchased", "rating_avg", "reviews_count",
    "joined", "is_business", "is_premium", "is_verified", "active_listings",
    "active_listings_exact", "last_active", "response_time", "location", "avatar_url",
    "fetched_at", "platform",
)

# Колонки, добавленные после первого релиза: досоздаются в уже существующих базах.
MIGRATIONS = {
    "sellers": {
        "active_listings": "INTEGER NOT NULL DEFAULT 0",
        "active_listings_exact": "INTEGER NOT NULL DEFAULT 1",
        "avatar_url": "TEXT",
        "platform": "TEXT NOT NULL DEFAULT 'offerup'",
    },
    "listings": {
        "platform": "TEXT NOT NULL DEFAULT 'offerup'",
        "source_url": "TEXT",
        "country": "TEXT",
    },
}

LISTING_COLUMNS = (
    "listing_id", "title", "price", "original_price", "condition", "category_id",
    "category_path", "description", "post_date", "state", "location_name", "country",
    "latitude",
    "longitude", "shipping_enabled", "local_pickup", "photo_url", "photo_count",
    "seller_id", "source_city", "platform", "source_url", "scraped_at",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _seller_from_row(row: Any) -> Seller:
    """Собрать продавца из строки таблицы sellers (общее для обоих бэкендов)."""
    return Seller(
        seller_id=row["seller_id"],
        name=row["name"],
        items_sold=row["items_sold"] or 0,
        items_purchased=row["items_purchased"] or 0,
        rating_avg=row["rating_avg"],
        reviews_count=row["reviews_count"] or 0,
        joined=row["joined"],
        is_business=bool(row["is_business"]),
        is_premium=bool(row["is_premium"]),
        is_verified=bool(row["is_verified"]),
        active_listings=row["active_listings"] or 0,
        active_listings_exact=bool(row["active_listings_exact"]),
        last_active=row["last_active"],
        response_time=row["response_time"],
        location=row["location"],
        avatar_url=row["avatar_url"],
        fetched_at=row["fetched_at"] or "",
        platform=row["platform"] or "offerup",
    )


def _listing_from_row(row: Any) -> Listing:
    """Собрать объявление из строки JOIN-запроса listings + sellers."""
    seller = None
    if row["seller_id"]:
        seller = Seller(
            seller_id=row["seller_seller_id"] or row["seller_id"],
            name=row["seller_name"],
            items_sold=row["seller_items_sold"] or 0,
            items_purchased=row["seller_items_purchased"] or 0,
            rating_avg=row["seller_rating_avg"],
            reviews_count=row["seller_reviews_count"] or 0,
            joined=row["seller_joined"],
            is_business=bool(row["seller_is_business"]),
            is_premium=bool(row["seller_is_premium"]),
            is_verified=bool(row["seller_is_verified"]),
            active_listings=row["seller_active_listings"] or 0,
            active_listings_exact=bool(row["seller_active_listings_exact"]),
            last_active=row["seller_last_active"],
            response_time=row["seller_response_time"],
            location=row["seller_location"],
            avatar_url=row["seller_avatar_url"],
            fetched_at=row["seller_fetched_at"] or "",
            platform=row["seller_platform"] or "offerup",
        )
    return Listing(
        listing_id=row["listing_id"],
        title=row["title"],
        price=row["price"],
        original_price=row["original_price"],
        condition=row["condition"],
        category_id=row["category_id"],
        category_path=row["category_path"],
        description=row["description"],
        post_date=row["post_date"],
        state=row["state"],
        location_name=row["location_name"],
        country=row["country"],
        latitude=row["latitude"],
        longitude=row["longitude"],
        shipping_enabled=bool(row["shipping_enabled"]),
        local_pickup=bool(row["local_pickup"]),
        photo_url=row["photo_url"],
        photo_count=row["photo_count"] or 0,
        seller=seller,
        source_city=row["source_city"],
        platform=row["platform"] or "offerup",
        source_url=row["source_url"],
        scraped_at=row["scraped_at"] or "",
    )


class Database:
    """Обёртка над SQLite, безопасная для обращения из нескольких потоков."""

    def __init__(self, path: str | Path = "offerup.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Воркеры ходят в базу из разных потоков, поэтому check_same_thread=False
        # плюс собственный лок: sqlite3 не сериализует запись сам по себе.
        # timeout — чтобы параллельная запись из бота и парсера ждала, а не падала.
        self._conn = sqlite3.connect(
            str(self.path), check_same_thread=False, timeout=30.0
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Досоздать колонки, появившиеся после того, как база была создана."""
        for table, columns in MIGRATIONS.items():
            existing = {
                row["name"]
                for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            for column, definition in columns.items():
                if column not in existing:
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                    )

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._conn.commit()
            self._conn.close()

    # -- продавцы ------------------------------------------------------------

    def upsert_seller(self, seller: Seller) -> None:
        values = [getattr(seller, column) for column in SELLER_COLUMNS]
        placeholders = ", ".join("?" * len(SELLER_COLUMNS))
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO sellers ({', '.join(SELLER_COLUMNS)}) "
                f"VALUES ({placeholders})",
                values,
            )
            self._conn.commit()

    def get_seller(
        self,
        seller_id: str,
        max_age_hours: float | None = None,
        platform: str | None = None,
    ) -> Seller | None:
        query = "SELECT * FROM sellers WHERE seller_id = ?"
        params: list[Any] = [seller_id]
        if platform:
            query += " AND platform = ?"
            params.append(platform)
        with self._lock:
            row = self._conn.execute(query, params).fetchone()
        if row is None:
            return None
        if max_age_hours is not None:
            fetched = _parse_iso(row["fetched_at"])
            if fetched is None or _utcnow() - fetched > timedelta(hours=max_age_hours):
                return None
        return _seller_from_row(row)

    # -- объявления ----------------------------------------------------------

    def upsert_listing(self, listing: Listing) -> None:
        if listing.seller is not None:
            self.upsert_seller(listing.seller)
        values = [
            listing.listing_id, listing.title, listing.price, listing.original_price,
            listing.condition, listing.category_id, listing.category_path, listing.description,
            listing.post_date, listing.state, listing.location_name, listing.country,
            listing.latitude,
            listing.longitude, int(listing.shipping_enabled), int(listing.local_pickup),
            listing.photo_url, listing.photo_count,
            listing.seller.seller_id if listing.seller else None,
            listing.source_city, listing.platform, listing.source_url,
            listing.scraped_at,
        ]
        placeholders = ", ".join("?" * len(LISTING_COLUMNS))
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO listings ({', '.join(LISTING_COLUMNS)}) "
                f"VALUES ({placeholders})",
                values,
            )
            self._conn.commit()

    def has_listing(
        self,
        listing_id: str,
        max_age_hours: float | None = None,
        platform: str | None = None,
    ) -> bool:
        # Номера у разных площадок свои и могут совпасть, поэтому кэш
        # считается пригодным только для той площадки, что его записала.
        query = "SELECT scraped_at FROM listings WHERE listing_id = ?"
        params: list[Any] = [listing_id]
        if platform:
            query += " AND platform = ?"
            params.append(platform)
        with self._lock:
            row = self._conn.execute(query, params).fetchone()
        if row is None:
            return False
        if max_age_hours is None:
            return True
        scraped = _parse_iso(row["scraped_at"])
        return scraped is not None and _utcnow() - scraped <= timedelta(hours=max_age_hours)

    def iter_listings(
        self,
        listing_ids: Iterable[str] | None = None,
        category_prefix: str | None = None,
        platform: str | None = None,
    ) -> Iterator[Listing]:
        """Прочитать объявления вместе с продавцами."""
        query = (
            "SELECT l.*, "
            + ", ".join(f"s.{column} AS seller_{column}" for column in SELLER_COLUMNS)
            + " FROM listings l LEFT JOIN sellers s ON s.seller_id = l.seller_id"
        )
        params: list[Any] = []
        conditions: list[str] = []
        if listing_ids is not None:
            ids = list(listing_ids)
            if not ids:
                return
            conditions.append(f"l.listing_id IN ({', '.join('?' * len(ids))})")
            params.extend(ids)
        if category_prefix:
            # "1" должен захватывать 1, 1.2, 1.2.3 — но не 10.
            conditions.append("(l.category_id = ? OR l.category_id LIKE ?)")
            params.extend([category_prefix, f"{category_prefix}.%"])
        if platform:
            conditions.append("l.platform = ?")
            params.append(platform)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        with self._lock:
            rows = self._conn.execute(query, params).fetchall()

        for row in rows:
            yield _listing_from_row(row)

    # -- история показов -----------------------------------------------------

    def mark_shown(self, chat_id: int, listing_id: str) -> None:
        """Запомнить, что объявление отправлено в этот чат."""
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO shown (chat_id, listing_id, sent_at) "
                "VALUES (?, ?, ?)",
                (chat_id, listing_id, _utcnow().isoformat()),
            )
            self._conn.commit()

    def shown_recently(self, chat_id: int, hours: float | None) -> set[str]:
        """Объявления, отправленные в чат за последние `hours` часов.

        `None` — вся история (никогда не повторять). Набор читается один раз
        на поиск, чтобы не ходить в базу на каждое объявление.
        """
        query = "SELECT listing_id FROM shown WHERE chat_id = ?"
        params: list[Any] = [chat_id]
        if hours is not None:
            query += " AND sent_at >= ?"
            params.append((_utcnow() - timedelta(hours=hours)).isoformat())
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return {row["listing_id"] for row in rows}

    def forget_shown(self, chat_id: int) -> int:
        """Очистить историю показов для чата. Возвращает число забытых записей."""
        with self._lock:
            cursor = self._conn.execute("DELETE FROM shown WHERE chat_id = ?", (chat_id,))
            self._conn.commit()
            return cursor.rowcount

    # -- пресеты -------------------------------------------------------------

    def save_preset(self, chat_id: int, name: str, filters: dict, scope: str) -> None:
        """Сохранить набор фильтров под именем (перезаписывает одноимённый)."""
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO presets (chat_id, name, filters, scope, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    chat_id,
                    name,
                    json.dumps(filters, ensure_ascii=False),
                    scope,
                    _utcnow().isoformat(),
                ),
            )
            self._conn.commit()

    def list_presets(self, chat_id: int) -> list[dict[str, Any]]:
        """Пресеты чата, новые сверху."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, filters, scope, created_at FROM presets "
                "WHERE chat_id = ? ORDER BY created_at DESC",
                (chat_id,),
            ).fetchall()
        presets = []
        for row in rows:
            try:
                filters = json.loads(row["filters"])
            except json.JSONDecodeError:
                continue  # битую запись просто не показываем
            presets.append(
                {"name": row["name"], "filters": filters, "scope": row["scope"]}
            )
        return presets

    def get_preset(self, chat_id: int, name: str) -> dict[str, Any] | None:
        for preset in self.list_presets(chat_id):
            if preset["name"] == name:
                return preset
        return None

    def delete_preset(self, chat_id: int, name: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM presets WHERE chat_id = ? AND name = ?", (chat_id, name)
            )
            self._conn.commit()
            return cursor.rowcount > 0

    # -- профиль пользователя --------------------------------------------------

    def get_user(self, user_id: int) -> dict[str, Any]:
        """Профиль пользователя; при первом обращении заводится пустой."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO users (user_id, created_at) VALUES (?, ?)",
                    (user_id, _utcnow().isoformat()),
                )
                self._conn.commit()
                row = self._conn.execute(
                    "SELECT * FROM users WHERE user_id = ?", (user_id,)
                ).fetchone()
        return {
            "user_id": row["user_id"],
            "balance": row["balance"] or 0.0,
            "bonus_minutes": row["bonus_minutes"] or 0,
            "total_spent": row["total_spent"] or 0.0,
            "subscription_until": row["subscription_until"],
            "created_at": row["created_at"],
        }

    def update_user(self, user_id: int, **fields: Any) -> None:
        """Изменить поля профиля. Заготовка под оплату и подписки."""
        allowed = {"balance", "bonus_minutes", "total_spent", "subscription_until"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"неизвестные поля профиля: {', '.join(sorted(unknown))}")
        if not fields:
            return
        self.get_user(user_id)  # гарантируем, что строка существует
        assignments = ", ".join(f"{key} = ?" for key in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE users SET {assignments} WHERE user_id = ?",
                [*fields.values(), user_id],
            )
            self._conn.commit()

    # -- настройки чата --------------------------------------------------------

    def get_chat_settings(self, chat_id: int) -> dict[str, Any]:
        """Переопределения для чата. Пустой словарь — значит берём из .env."""
        with self._lock:
            row = self._conn.execute(
                "SELECT repeat_hours FROM chat_settings WHERE chat_id = ?", (chat_id,)
            ).fetchone()
        return {"repeat_hours": row["repeat_hours"]} if row else {}

    def set_chat_setting(self, chat_id: int, key: str, value: Any) -> None:
        if key != "repeat_hours":
            raise ValueError(f"неизвестная настройка: {key}")
        with self._lock:
            self._conn.execute(
                "INSERT INTO chat_settings (chat_id) VALUES (?) "
                "ON CONFLICT(chat_id) DO NOTHING",
                (chat_id,),
            )
            self._conn.execute(
                f"UPDATE chat_settings SET {key} = ? WHERE chat_id = ?", (value, chat_id)
            )
            self._conn.commit()

    # -- состояние обхода ----------------------------------------------------

    def mark_page(self, category_id: str, zip_code: str, page: int, tiles: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO crawl_state "
                "(category_id, zip_code, page, tiles, done_at) VALUES (?, ?, ?, ?, ?)",
                (category_id, zip_code, page, tiles, _utcnow().isoformat()),
            )
            self._conn.commit()

    def last_page(self, category_id: str, zip_code: str) -> int:
        """Номер последней пройденной страницы (0, если обход ещё не начинался)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(page) AS page FROM crawl_state "
                "WHERE category_id = ? AND zip_code = ?",
                (category_id, zip_code),
            ).fetchone()
        return int(row["page"] or 0) if row else 0


# -- PostgreSQL -------------------------------------------------------------

POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS sellers (
    seller_id             TEXT PRIMARY KEY,
    name                  TEXT,
    items_sold            INTEGER NOT NULL DEFAULT 0,
    items_purchased       INTEGER NOT NULL DEFAULT 0,
    rating_avg            DOUBLE PRECISION,
    reviews_count         INTEGER NOT NULL DEFAULT 0,
    joined                TEXT,
    is_business           BOOLEAN NOT NULL DEFAULT FALSE,
    is_premium            BOOLEAN NOT NULL DEFAULT FALSE,
    is_verified           BOOLEAN NOT NULL DEFAULT FALSE,
    active_listings       INTEGER NOT NULL DEFAULT 0,
    active_listings_exact BOOLEAN NOT NULL DEFAULT TRUE,
    last_active           TEXT,
    response_time         TEXT,
    location              TEXT,
    avatar_url            TEXT,
    platform              TEXT NOT NULL DEFAULT 'offerup',
    fetched_at            TEXT
);

CREATE TABLE IF NOT EXISTS listings (
    listing_id       TEXT PRIMARY KEY,
    title            TEXT,
    price            DOUBLE PRECISION,
    original_price   DOUBLE PRECISION,
    condition        INTEGER,
    category_id      TEXT,
    category_path    TEXT,
    description      TEXT,
    post_date        TEXT,
    state            TEXT,
    location_name    TEXT,
    country          TEXT,
    latitude         DOUBLE PRECISION,
    longitude        DOUBLE PRECISION,
    shipping_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    local_pickup     BOOLEAN NOT NULL DEFAULT FALSE,
    photo_url        TEXT,
    photo_count      INTEGER NOT NULL DEFAULT 0,
    seller_id        TEXT,
    source_city      TEXT,
    platform         TEXT NOT NULL DEFAULT 'offerup',
    source_url       TEXT,
    scraped_at       TEXT
);

CREATE INDEX IF NOT EXISTS idx_listings_seller ON listings (seller_id);
CREATE INDEX IF NOT EXISTS idx_listings_category ON listings (category_id);

CREATE TABLE IF NOT EXISTS crawl_state (
    category_id TEXT    NOT NULL,
    zip_code    TEXT    NOT NULL,
    page        INTEGER NOT NULL,
    tiles       INTEGER NOT NULL DEFAULT 0,
    done_at     TEXT,
    PRIMARY KEY (category_id, zip_code, page)
);

-- Колонки, появившиеся после первого релиза: база на проде создана раньше,
-- а CREATE TABLE IF NOT EXISTS её не трогает.
ALTER TABLE sellers  ADD COLUMN IF NOT EXISTS platform   TEXT NOT NULL DEFAULT 'offerup';
ALTER TABLE listings ADD COLUMN IF NOT EXISTS platform   TEXT NOT NULL DEFAULT 'offerup';
ALTER TABLE listings ADD COLUMN IF NOT EXISTS source_url TEXT;
ALTER TABLE listings ADD COLUMN IF NOT EXISTS country    TEXT;
"""


class PostgresDatabase:
    """Кэш обхода в PostgreSQL — тот же интерфейс, что у SQLite-версии.

    Обращения идут из рабочих потоков парсера, поэтому используется
    потокобезопасный пул соединений, а не одно общее.
    """

    def __init__(self, dsn: str, pool_size: int = 8) -> None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        # Railway отдаёт DSN вида postgres://…, psycopg ждёт postgresql://.
        self.dsn = dsn.replace("postgres://", "postgresql://", 1)
        self._pool = ConnectionPool(
            self.dsn, min_size=1, max_size=pool_size, kwargs={"row_factory": dict_row}
        )
        self._pool.wait(timeout=30)
        with self._pool.connection() as connection:
            connection.execute(POSTGRES_SCHEMA)

    def __enter__(self) -> "PostgresDatabase":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._pool.close()

    # -- продавцы ------------------------------------------------------------

    def upsert_seller(self, seller: Seller) -> None:
        columns = ", ".join(SELLER_COLUMNS)
        placeholders = ", ".join(["%s"] * len(SELLER_COLUMNS))
        updates = ", ".join(
            f"{c} = EXCLUDED.{c}" for c in SELLER_COLUMNS if c != "seller_id"
        )
        values = [getattr(seller, column) for column in SELLER_COLUMNS]
        with self._pool.connection() as connection:
            connection.execute(
                f"INSERT INTO sellers ({columns}) VALUES ({placeholders}) "
                f"ON CONFLICT (seller_id) DO UPDATE SET {updates}",
                values,
            )

    def get_seller(
        self,
        seller_id: str,
        max_age_hours: float | None = None,
        platform: str | None = None,
    ) -> Seller | None:
        query = "SELECT * FROM sellers WHERE seller_id = %s"
        params: list[Any] = [seller_id]
        if platform:
            query += " AND platform = %s"
            params.append(platform)
        with self._pool.connection() as connection:
            row = connection.execute(query, params).fetchone()
        if row is None:
            return None
        if max_age_hours is not None:
            fetched = _parse_iso(row["fetched_at"])
            if fetched is None or _utcnow() - fetched > timedelta(hours=max_age_hours):
                return None
        return _seller_from_row(row)

    # -- объявления ----------------------------------------------------------

    def upsert_listing(self, listing: Listing) -> None:
        if listing.seller is not None:
            self.upsert_seller(listing.seller)
        columns = ", ".join(LISTING_COLUMNS)
        placeholders = ", ".join(["%s"] * len(LISTING_COLUMNS))
        updates = ", ".join(
            f"{c} = EXCLUDED.{c}" for c in LISTING_COLUMNS if c != "listing_id"
        )
        values = [
            listing.listing_id, listing.title, listing.price, listing.original_price,
            listing.condition, listing.category_id, listing.category_path,
            listing.description, listing.post_date, listing.state, listing.location_name,
            listing.country, listing.latitude, listing.longitude, bool(listing.shipping_enabled),
            bool(listing.local_pickup), listing.photo_url, listing.photo_count,
            listing.seller.seller_id if listing.seller else None,
            listing.source_city, listing.platform, listing.source_url,
            listing.scraped_at,
        ]
        with self._pool.connection() as connection:
            connection.execute(
                f"INSERT INTO listings ({columns}) VALUES ({placeholders}) "
                f"ON CONFLICT (listing_id) DO UPDATE SET {updates}",
                values,
            )

    def has_listing(
        self,
        listing_id: str,
        max_age_hours: float | None = None,
        platform: str | None = None,
    ) -> bool:
        query = "SELECT scraped_at FROM listings WHERE listing_id = %s"
        params: list[Any] = [listing_id]
        if platform:
            query += " AND platform = %s"
            params.append(platform)
        with self._pool.connection() as connection:
            row = connection.execute(query, params).fetchone()
        if row is None:
            return False
        if max_age_hours is None:
            return True
        scraped = _parse_iso(row["scraped_at"])
        return scraped is not None and _utcnow() - scraped <= timedelta(hours=max_age_hours)

    def iter_listings(
        self,
        listing_ids: Iterable[str] | None = None,
        category_prefix: str | None = None,
        platform: str | None = None,
    ) -> Iterator[Listing]:
        query = (
            "SELECT l.*, "
            + ", ".join(f"s.{column} AS seller_{column}" for column in SELLER_COLUMNS)
            + " FROM listings l LEFT JOIN sellers s ON s.seller_id = l.seller_id"
        )
        params: list[Any] = []
        conditions: list[str] = []
        if listing_ids is not None:
            ids = list(listing_ids)
            if not ids:
                return
            conditions.append("l.listing_id = ANY(%s)")
            params.append(ids)
        if category_prefix:
            conditions.append("(l.category_id = %s OR l.category_id LIKE %s)")
            params.extend([category_prefix, f"{category_prefix}.%"])
        if platform:
            conditions.append("l.platform = %s")
            params.append(platform)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        with self._pool.connection() as connection:
            rows = connection.execute(query, params).fetchall()
        for row in rows:
            yield _listing_from_row(row)

    # -- состояние обхода ----------------------------------------------------

    def mark_page(self, category_id: str, zip_code: str, page: int, tiles: int) -> None:
        with self._pool.connection() as connection:
            connection.execute(
                "INSERT INTO crawl_state (category_id, zip_code, page, tiles, done_at) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (category_id, zip_code, page) DO UPDATE "
                "SET tiles = EXCLUDED.tiles, done_at = EXCLUDED.done_at",
                (category_id, zip_code, page, tiles, _utcnow().isoformat()),
            )

    def last_page(self, category_id: str, zip_code: str) -> int:
        with self._pool.connection() as connection:
            row = connection.execute(
                "SELECT MAX(page) AS page FROM crawl_state "
                "WHERE category_id = %s AND zip_code = %s",
                (category_id, zip_code),
            ).fetchone()
        return int(row["page"] or 0) if row and row["page"] is not None else 0


def open_cache(database_url: str | None, sqlite_path: str | Path = "offerup.db"):
    """Кэш обхода: PostgreSQL при наличии DSN, иначе локальный SQLite."""
    if database_url:
        return PostgresDatabase(database_url)
    return Database(sqlite_path)


# -- выгрузка ---------------------------------------------------------------


class ExportError(RuntimeError):
    """Не удалось записать файл выгрузки."""


def build_rows(listings: Iterable[Listing], listing_filter: Any) -> list[dict[str, Any]]:
    """Разложить объявления в строки, проставив `passed_filter`."""
    return [listing_to_row(item, listing_filter.matches(item)) for item in listings]


def export(
    rows: list[dict[str, Any]], path: str | Path, fmt: str | None = None
) -> Path:
    """Записать строки в CSV, XLSX или JSON. Формат берётся из расширения."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    chosen = (fmt or target.suffix.lstrip(".") or "csv").lower()

    if chosen == "csv":
        _export_csv(rows, target)
    elif chosen in ("xlsx", "excel"):
        _export_xlsx(rows, target)
    elif chosen == "json":
        _export_json(rows, target)
    else:
        raise ExportError(f"неизвестный формат выгрузки: {chosen}")
    return target


def _export_csv(rows: list[dict[str, Any]], target: Path) -> None:
    # utf-8-sig — иначе Excel на Windows показывает кракозябры вместо кириллицы.
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=EXPORT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _export_json(rows: list[dict[str, Any]], target: Path) -> None:
    target.write_text(
        json.dumps(rows, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )


def _export_xlsx(rows: list[dict[str, Any]], target: Path) -> None:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
        from openpyxl.utils import get_column_letter
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise ExportError(
            "для выгрузки в XLSX нужен openpyxl: pip install openpyxl "
            "(либо используйте --format csv)"
        ) from exc

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "OfferUp"
    sheet.append(EXPORT_COLUMNS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)

    for row in rows:
        sheet.append([_excel_safe(row.get(column)) for column in EXPORT_COLUMNS])

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, column in enumerate(EXPORT_COLUMNS, start=1):
        width = 14
        if column in ("title", "url", "seller_url", "photo_url", "category_path"):
            width = 42
        elif column == "description":
            width = 60
        sheet.column_dimensions[get_column_letter(index)].width = width

    workbook.save(target)


def _excel_safe(value: Any) -> Any:
    """Excel не принимает ячейку длиннее 32767 символов и падает на ведущем "="."""
    if isinstance(value, str):
        if len(value) > 32000:
            value = value[:32000] + "…"
        if value.startswith(("=", "+", "-", "@")):
            value = "'" + value
    return value
