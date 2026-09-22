"""Настройки бота: токен, город по умолчанию, параметры обхода."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_FILE = PROJECT_ROOT / ".env"


# Значение «искать по всей стране» вместо конкретного ZIP.
ALL_CITIES = "all"


class ConfigError(RuntimeError):
    """Бот не сконфигурирован — например, не задан токен."""


def load_env_file(path: Path = ENV_FILE) -> dict[str, str]:
    """Прочитать простой .env вида `КЛЮЧ=значение`.

    Отдельной зависимости ради трёх строк не берём.
    """
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _parse_repeat(raw: str | None) -> float | None:
    """Разобрать BOT_REPEAT_AFTER: число часов, `never` или 0 (повторять свободно)."""
    text = (raw or "").strip().lower()
    if not text:
        return 24.0
    if text in ("never", "нет", "-1"):
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        return 24.0


@dataclass
class BotConfig:
    """Всё, что бот читает из окружения при старте."""

    token: str
    # ZIP города по умолчанию либо ALL_CITIES — обход всей страны.
    default_zip: str = ALL_CITIES
    # Пользовательские данные (профили, пресеты, подписки). Пусто — SQLite.
    database_url: str | None = None
    # Локальный кэш обхода: объявления, продавцы, пройденные страницы.
    db_path: str = "offerup.db"
    # Пауза между стартами запросов: она же потолок скорости (~1/delay в секунду).
    delay: float = 0.25
    workers: int = 4
    max_pages: int = 20
    cache_hours: float = 6.0
    max_checked: int = 800
    # Через сколько часов уже показанное объявление можно прислать снова.
    # None — не повторять никогда, 0 — повторять без ограничений.
    repeat_after_hours: float | None = 24.0
    # Сдвиг часового пояса для времени в карточках. По умолчанию московское.
    tz_offset_hours: float = 3.0
    # Кому разрешён доступ; пустое множество — доступ всем.
    allowed_users: frozenset[int] = frozenset()

    @classmethod
    def load(cls) -> "BotConfig":
        env = {**load_env_file(), **os.environ}

        token = (env.get("BOT_TOKEN") or "").strip()
        if not token:
            raise ConfigError(
                "не задан BOT_TOKEN.\n"
                f"Создайте файл {ENV_FILE} со строкой:\n"
                "  BOT_TOKEN=123456:ABC-DEF...\n"
                "Токен выдаёт @BotFather в Telegram."
            )

        raw_allowed = (env.get("BOT_ALLOWED_USERS") or "").replace(";", ",")
        allowed = frozenset(
            int(part.strip())
            for part in raw_allowed.split(",")
            if part.strip().lstrip("-").isdigit()
        )

        return cls(
            token=token,
            default_zip=(env.get("BOT_DEFAULT_ZIP") or ALL_CITIES).strip(),
            database_url=(env.get("DATABASE_URL") or "").strip() or None,
            db_path=(env.get("BOT_DB") or "offerup.db").strip(),
            delay=float(env.get("BOT_DELAY") or 0.25),
            workers=int(env.get("BOT_WORKERS") or 4),
            max_pages=int(env.get("BOT_MAX_PAGES") or 20),
            cache_hours=float(env.get("BOT_CACHE_HOURS") or 6.0),
            max_checked=int(env.get("BOT_MAX_CHECKED") or 800),
            repeat_after_hours=_parse_repeat(env.get("BOT_REPEAT_AFTER")),
            tz_offset_hours=float(env.get("BOT_TZ_OFFSET") or 3.0),
            allowed_users=allowed,
        )

    def is_allowed(self, user_id: int) -> bool:
        return not self.allowed_users or user_id in self.allowed_users
