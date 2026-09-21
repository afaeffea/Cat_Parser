"""Сборка и запуск телеграм-бота."""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from .config import BotConfig, ConfigError
from .handlers import setup

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="search", description="Настроить фильтры и запустить поиск"),
    BotCommand(command="profile", description="Баланс, бонусы, подписка"),
    BotCommand(command="settings", description="Область поиска, пояс, повторы, пресеты"),
    BotCommand(command="cancel", description="Отменить текущий поиск"),
    BotCommand(command="help", description="Справка"),
]


def build_dispatcher(config: BotConfig) -> Dispatcher:
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(setup(config))
    return dispatcher


async def run(config: BotConfig) -> None:
    bot = Bot(
        token=config.token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = build_dispatcher(config)
    try:
        me = await bot.get_me()
        log.info("бот запущен: @%s", me.username)
        await bot.set_my_commands(COMMANDS)
        # Накопленные за время простоя апдейты не разбираем — они уже неактуальны.
        await bot.delete_webhook(drop_pending_updates=True)
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()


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
    except KeyboardInterrupt:
        print("\nБот остановлен.", file=sys.stderr)
    return 0
