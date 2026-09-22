"""Сборка и запуск телеграм-бота."""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramNetworkError,
    TelegramUnauthorizedError,
)
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from .config import BotConfig, ConfigError
from .handlers import setup
from .userdb import Store, create_store

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="search", description="Настроить фильтры и запустить поиск"),
    BotCommand(command="profile", description="Баланс, бонусы, подписка"),
    BotCommand(command="settings", description="Область поиска, пояс, повторы, пресеты"),
    BotCommand(command="cancel", description="Отменить текущий поиск"),
    BotCommand(command="help", description="Справка"),
]


def build_dispatcher(config: BotConfig, store: Store) -> Dispatcher:
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(setup(config, store))
    return dispatcher


def warn_if_ephemeral(config: BotConfig) -> None:
    """Предупредить, если база ляжет на диск, который сотрётся при деплое.

    На хостингах вроде Railway файловая система контейнера одноразовая: при
    каждом деплое пропадут пресеты, подписки и история показов. Лечится
    подключением тома и путём к нему в BOT_DB.
    """
    if config.database_url:
        return  # пользовательские данные в PostgreSQL, терять нечего
    path = Path(config.db_path).resolve()
    project = Path(__file__).resolve().parent.parent.parent
    if project in path.parents or path.parent == project:
        log.warning(
            "профили, пресеты и подписки лежат в SQLite внутри проекта (%s). "
            "На хостинге с одноразовым диском их сотрёт при следующем деплое. "
            "Задайте DATABASE_URL (PostgreSQL) или хотя бы BOT_DB на подключённом томе.",
            path,
        )


async def run(config: BotConfig) -> None:
    warn_if_ephemeral(config)
    store = await create_store(config.database_url, config.db_path)
    bot = Bot(
        token=config.token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = build_dispatcher(config, store)
    try:
        me = await bot.get_me()
        log.info("бот запущен: @%s", me.username)
        await bot.set_my_commands(COMMANDS)
        # Накопленные за время простоя апдейты не разбираем — они уже неактуальны.
        await bot.delete_webhook(drop_pending_updates=True)
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()
        await store.close()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)

    try:
        config = BotConfig.load()
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2

    try:
        asyncio.run(run(config))
    except TelegramUnauthorizedError:
        # Самая частая причина падения свежего деплоя — забытая или кривая
        # переменная окружения. Трейсбек тут ничего не объясняет.
        print(
            "Telegram отклонил токен.\n"
            "Проверьте BOT_TOKEN: на хостинге он задаётся переменной окружения, "
            "локально — файлом .env. Выдаёт токен @BotFather.",
            file=sys.stderr,
        )
        return 2
    except TelegramNetworkError as exc:
        print(f"Нет связи с Telegram: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("\nБот остановлен.", file=sys.stderr)
    return 0
