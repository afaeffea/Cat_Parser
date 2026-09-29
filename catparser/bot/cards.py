"""Формирование карточки объявления для Telegram."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from html import escape

from ..models import Listing
from ..platforms import currency, supported_filters

# Предел подписи к фото в Telegram: считается по видимому тексту, разметка не в счёт.
CAPTION_LIMIT = 1024
TAG_RE = re.compile(r"<[^>]+>")
# Сколько символов описания показывать, если места хватает.
DESCRIPTION_LIMIT = 400


def _money(value: float | None, symbol: str = "$") -> str:
    if value is None:
        return "—"
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text} {symbol}"


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _plural(number: int, one: str, few: str, many: str) -> str:
    if 11 <= number % 100 <= 14:
        return many
    last = number % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


def humanize(delta: timedelta) -> str:
    """«6 часов 0 минут назад», «3 дня 4 часа назад»."""
    seconds = int(delta.total_seconds())
    if seconds < 0:
        return "только что"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60

    if days:
        return (
            f"{days} {_plural(days, 'день', 'дня', 'дней')} "
            f"{hours} {_plural(hours, 'час', 'часа', 'часов')} назад"
        )
    if hours:
        return (
            f"{hours} {_plural(hours, 'час', 'часа', 'часов')} "
            f"{minutes} {_plural(minutes, 'минуту', 'минуты', 'минут')} назад"
        )
    return f"{minutes} {_plural(minutes, 'минуту', 'минуты', 'минут')} назад"


def _moment_lines(value: str | None, icon: str, title: str, tz: timezone) -> list[str]:
    """Две строки: «сколько назад» и точное время. Без подсветки — копировать нечего."""
    parsed = _parse(value)
    if parsed is None:
        return [f"{icon} {title}: —"]
    now = datetime.now(timezone.utc)
    local = parsed.astimezone(tz)
    return [
        f"{icon} {title}: {humanize(now - parsed)}",
        f"⌚ {local:%H:%M:%S %d-%m-%Y}",
    ]


def visible_length(text: str) -> int:
    """Длина так, как её считает Telegram: без HTML-тегов, в кодовых единицах UTF-16.

    Эмодзи занимают по две единицы, поэтому обычный len() дал бы заниженную оценку.
    """
    plain = TAG_RE.sub("", text)
    return len(plain.encode("utf-16-le")) // 2


def field(label: str, value: object) -> str:
    """Строка «подпись: значение», где значение можно нажать и скопировать.

    Значение оборачивается в `code`: Telegram подсвечивает такой текст и копирует
    его по нажатию. Подпись остаётся обычной — иначе в буфер попадала бы и она.
    Подсветку получают только поля, которые имеет смысл копировать: название,
    цена, продавец, локация и счётчики сделок. Даты и статистика ниже — обычный текст.
    """
    return f"{label}: <code>{escape(str(value))}</code>"


def _link(url: str | None, text: str) -> str | None:
    return f'🔗 <a href="{escape(url, quote=True)}">{text}</a>' if url else None


def _description(text: str | None, budget: int, plain: bool = False) -> list[str]:
    """Описание в разворачиваемой цитате, урезанное под оставшееся место.

    `plain` — запасной вариант без вложенных тегов: Telegram не на всех версиях
    принимает `code` внутри цитаты, а терять карточку из-за этого нельзя.
    """
    body = (text or "").strip()
    if not body:
        return []
    limit = max(0, min(DESCRIPTION_LIMIT, budget))
    if limit < 40:
        return []  # места не осталось — лучше без описания, чем обрывок
    if len(body) > limit:
        body = body[:limit].rstrip() + " ..."
    inner = escape(body) if plain else f"<code>{escape(body)}</code>"
    return [
        "📝 Описание:",
        "",
        f"<blockquote expandable>{inner}</blockquote>",
        "",
    ]


def render_card(
    listing: Listing,
    views: int = 0,
    tz_offset_hours: float = 0.0,
    plain_quote: bool = False,
) -> str:
    """HTML-подпись карточки в формате бота."""
    tz = timezone(timedelta(hours=tz_offset_hours))
    seller = listing.seller

    # Какие метрики продавца площадка вообще показывает. Строку с нулём там,
    # где сайт ничего не отдаёт, писать нельзя: на OfferUp «0 продаж» —
    # осмысленное значение, и на другой площадке это читалось бы так же.
    known = supported_filters(listing.platform)

    head = [
        field("🏷 Название", listing.title or "—"),
        field("💵 Цена", _money(listing.price, currency(listing.platform))),
        field("👤 Продавец", (seller.name or "—") if seller else "—"),
        field("🌐 Локация", listing.location_name or "—"),
    ]
    if "sales" in known:
        head += [
            field("🛒 Кол-во проданных", seller.items_sold if seller else 0),
            field("🛍 Кол-во купленных", seller.items_purchased if seller else 0),
        ]

    links = [
        link
        for link in (
            _link(listing.photo_url, "Ссылка на фото"),
            _link(listing.url, "Ссылка на объявление"),
            _link(seller.url if seller else None, "Ссылка на продавца"),
            _link(seller.avatar_url if seller else None, "Фото продавца"),
        )
        if link
    ]

    rating = f"{seller.rating_avg:g}" if seller and seller.rating_avg else "0"
    listings_count = "—"
    if seller:
        listings_count = str(seller.active_listings)
        if not seller.active_listings_exact:
            listings_count += "+"

    tail = [*links, ""]
    # Дату и число объявлений печатаем только там, где площадка их даёт:
    # у гигов Fiverr даты публикации нет вовсе, а объявлений продавца
    # сайт не считает.
    if "published" in known:
        tail += _moment_lines(listing.post_date, "🗓", "Дата публикации", tz)
    if "listings" in known:
        tail.append(f"💼 Кол-во объявлений: {listings_count}")
    if "reviews" in known:
        tail += [
            f"👥 Кол-во комментариев: {seller.reviews_count if seller else 0}",
            f"⭐️ Рейтинг продавца: {rating}",
        ]
    if "registered" in known:
        tail += _moment_lines(
            seller.joined if seller else None, "🗓", "Дата регистрации продавца", tz
        )
    tail.append(f"👁️ Просмотров в боте: {views}")

    # Описание получает место, оставшееся до лимита: урезаем только его,
    # чтобы блок продавца и ссылки никогда не обрывались на полуслове.
    fixed = "\n".join(head + [""] + tail)
    budget = CAPTION_LIMIT - visible_length(fixed) - len("📝 Описание:") - 8

    description = _description(listing.description, budget, plain_quote)
    text = "\n".join(head + [""] + description + tail)
    while description and visible_length(text) > CAPTION_LIMIT:
        budget -= 40
        description = _description(listing.description, budget, plain_quote)
        text = "\n".join(head + [""] + description + tail)
    return text
