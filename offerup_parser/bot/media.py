"""Фирменная картинка бота: отправка и редактирование сообщений с ней.

Каждое сообщение бота — фото с подписью. Файл заливается в Telegram один раз,
дальше переиспользуется его `file_id`: так и быстрее, и не тратится трафик.
"""

from __future__ import annotations

import logging
from pathlib import Path

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import (
    FSInputFile,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
)

# Отправить можно с любой клавиатурой, отредактировать — только с инлайновой.
Markup = InlineKeyboardMarkup | ReplyKeyboardMarkup

log = logging.getLogger(__name__)

ASSETS = Path(__file__).resolve().parent.parent.parent / "assets"
CAT_IMAGE = ASSETS / "cat.png"

# Предел подписи к фото у Telegram (в символах видимого текста).
CAPTION_LIMIT = 1024

# Имя картинки -> file_id, выданный Telegram после первой заливки.
_file_ids: dict[str, str] = {}


def _path(name: str) -> Path:
    """Файл картинки. Если именованной нет — берём основную."""
    candidate = ASSETS / f"{name}.png"
    return candidate if candidate.exists() else CAT_IMAGE


def _photo(name: str) -> str | FSInputFile:
    """То, что передаём в `photo`: сохранённый file_id либо сам файл."""
    cached = _file_ids.get(name)
    if cached:
        return cached
    path = _path(name)
    if not path.exists():
        raise FileNotFoundError(f"нет картинки бота: {path}")
    return FSInputFile(path)


def _remember(name: str, sent: Message) -> Message:
    if name not in _file_ids and sent.photo:
        _file_ids[name] = sent.photo[-1].file_id
        log.debug("картинка %s закэширована", name)
    return sent


def clip(text: str) -> str:
    """Подрезать подпись под лимит Telegram."""
    return text if len(text) <= CAPTION_LIMIT else text[: CAPTION_LIMIT - 1] + "…"


async def send(
    message: Message,
    caption: str,
    reply_markup: Markup | None = None,
    image: str = "cat",
) -> Message:
    """Отправить новое сообщение с картинкой и подписью."""
    sent = await message.answer_photo(
        photo=_photo(image), caption=clip(caption), reply_markup=reply_markup
    )
    return _remember(image, sent)


async def update(
    message: Message,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    fallback: bool = True,
    image: str = "cat",
) -> Message:
    """Заменить подпись у уже отправленного сообщения с картинкой.

    `fallback` — слать ли новое сообщение, если отредактировать не вышло.
    Для шагов мастера это нужно (иначе шаг потеряется), а для строки прогресса
    нет: она обновляется часто, и дубли засорили бы чат.
    """
    if message.photo:
        try:
            await message.edit_caption(caption=clip(caption), reply_markup=reply_markup)
            return message
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return message
            log.debug("подпись не отредактировалась: %s", exc)
            if not fallback:
                return message
    elif not fallback:
        return message
    return await send(message, caption, reply_markup, image)


# -- индикатор поиска --------------------------------------------------------

# Набор анимированных эмодзи Telegram; берём из него лупу.
SEARCH_STICKER_SET = "AnimatedEmojies"
SEARCH_EMOJI = ("🔍", "🔎")
SEARCH_FALLBACK = "🔎"

# file_id найденной лупы; None — ещё не искали, "" — набор недоступен.
_search_sticker: str | None = None


async def _find_search_sticker(message: Message) -> str:
    """Найти в наборе анимированную лупу и запомнить её file_id."""
    global _search_sticker
    if _search_sticker is not None:
        return _search_sticker
    _search_sticker = ""
    try:
        pack = await message.bot.get_sticker_set(SEARCH_STICKER_SET)
    except Exception as exc:  # noqa: BLE001 — индикатор не должен ронять поиск
        log.debug("набор %s недоступен: %s", SEARCH_STICKER_SET, exc)
        return _search_sticker
    for sticker in pack.stickers:
        if sticker.emoji in SEARCH_EMOJI:
            _search_sticker = sticker.file_id
            log.debug("анимированная лупа найдена")
            break
    return _search_sticker


async def send_search_mark(message: Message, reply_markup: Markup | None = None) -> Message:
    """Индикатор поиска: анимированная лупа, при неудаче — обычный значок."""
    sticker = await _find_search_sticker(message)
    if sticker:
        try:
            return await message.answer_sticker(sticker, reply_markup=reply_markup)
        except Exception as exc:  # noqa: BLE001 — откатываемся на обычный значок
            log.debug("стикер не отправился: %s", exc)
    return await message.answer(SEARCH_FALLBACK, reply_markup=reply_markup)
