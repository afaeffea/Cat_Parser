"""Фильтры: продажи продавца, цена, доставка, даты, активные объявления, отзывы.

Главный фильтр задачи — диапазон продаж ("0-20"): оставить объявления продавцов,
у которых число продаж попадает в диапазон. Границы включительные и могут быть
открытыми. Остальные условия повторяют набор из телеграм-бота.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

from .models import Listing, Seller

# Метрики продавца, по которым разрешено фильтровать (--sales-field).
SALES_FIELDS = {
    "items_sold": "items_sold",
    "sold": "items_sold",
    "reviews": "reviews_count",
    "items_purchased": "items_purchased",
    "purchased": "items_purchased",
}

RANGE_RE = re.compile(r"^\s*(\d+)?\s*(?:-|\.\.|:)\s*(\d+)?\s*$")

# Сайт отдаёт объявления продавца страницами по 12, поэтому точно посчитать
# можно только значения до 11 включительно.
MAX_EXACT_ACTIVE_LISTINGS = 11


class FilterError(ValueError):
    """Фильтр записан неверно."""


@dataclass(frozen=True)
class Range:
    """Включительный диапазон. `None` означает открытую границу."""

    low: float | None = None
    high: float | None = None

    @property
    def is_open(self) -> bool:
        return self.low is None and self.high is None

    def contains(self, value: float | None) -> bool:
        if value is None:
            return False
        if self.low is not None and value < self.low:
            return False
        if self.high is not None and value > self.high:
            return False
        return True

    def __str__(self) -> str:
        if self.is_open:
            return "любой"
        if self.low is None:
            return f"до {self.high:g}"
        if self.high is None:
            return f"от {self.low:g}"
        return f"{self.low:g}-{self.high:g}"


def parse_range(text: str | None) -> Range:
    """Разобрать "0-20", "5-", "-30", "7" (ровно 7) в `Range`."""
    if text is None or not text.strip():
        return Range()

    raw = text.strip()
    match = RANGE_RE.match(raw)
    if match:
        low_text, high_text = match.groups()
        if low_text is None and high_text is None:
            raise FilterError(f"пустой диапазон: {text!r}")
        low = float(low_text) if low_text is not None else None
        high = float(high_text) if high_text is not None else None
        if low is not None and high is not None and low > high:
            raise FilterError(f"нижняя граница больше верхней: {text!r}")
        return Range(low, high)

    if raw.isdigit():  # одно число трактуем как точное совпадение
        value = float(raw)
        return Range(value, value)

    raise FilterError(f"не понимаю диапазон {text!r}. Примеры: 0-20, 5-, -30, 7")


def resolve_sales_field(name: str) -> str:
    """Привести псевдоним метрики к имени атрибута `Seller`."""
    key = (name or "items_sold").strip().lower()
    if key not in SALES_FIELDS:
        raise FilterError(
            f"неизвестная метрика {name!r}. Доступные: {', '.join(sorted(SALES_FIELDS))}"
        )
    return SALES_FIELDS[key]


def parse_date(text: str | None) -> date | None:
    """Разобрать дату в формате ДД-ММ-ГГГГ (как в боте) или ГГГГ-ММ-ДД."""
    if text is None or not str(text).strip():
        return None
    raw = str(text).strip()
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise FilterError(f"не понимаю дату {text!r}. Формат: ДД-ММ-ГГГГ, напр. 17-09-2026")


def to_date(value: str | None) -> date | None:
    """Превратить ISO-отметку времени от OfferUp в дату."""
    if not value:
        return None
    raw = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.date()


@dataclass
class ListingFilter:
    """Набор условий, применяемый к уже собранному объявлению.

    Фильтрация сознательно отделена от загрузки: в базу попадают все объявления,
    а колонка `passed_filter` показывает, какие прошли. Это позволяет менять
    условия без повторного парсинга.
    """

    sales: Range = Range()
    sales_field: str = "items_sold"
    price: Range = Range()
    exclude_business: bool = False
    # Ниже — условия из телеграм-бота.
    registered_from: date | None = None
    published_from: date | None = None
    max_active_listings: int | None = None
    max_reviews: int | None = None
    # Страны объявления в терминах площадки («France», «PK»). Пусто — без
    # фильтра. Проверить можно только по уже скачанному объявлению.
    countries: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        # Сравниваем без учёта регистра: у одной площадки «France»,
        # у другой «PK», а прийти может что угодно.
        self.countries = frozenset(code.casefold() for code in self.countries)
    # Только те, кто сейчас в сети. Значение быстро устаревает, поэтому
    # включённый фильтр запрещает брать продавца из кэша.
    online_only: bool = False
    # Поисковая фраза: все её слова должны встретиться в названии.
    # Лента отбирает по адресу (он собран из названия), но названия меняют,
    # а старые адреса сайт сохраняет — поэтому проверяем ещё раз по факту.
    query: str | None = None

    def seller_metric(self, listing: Listing) -> float | None:
        if listing.seller is None:
            return None
        return getattr(listing.seller, self.sales_field, None)

    @property
    def has_seller_conditions(self) -> bool:
        """Задано ли хоть одно условие по продавцу."""
        return bool(
            self.online_only
            or self.exclude_business
            or not self.sales.is_open
            or self.max_reviews is not None
            or self.max_active_listings is not None
            or self.registered_from is not None
        )

    @property
    def needs_fresh_seller(self) -> bool:
        """Нужны ли данные продавца «прямо сейчас», а не из кэша.

        Статус сети меняется за минуты: кэш шестичасовой давности отвечал бы
        на вопрос «был ли он онлайн утром», а спрашивают про сейчас.
        """
        return self.online_only

    def matches_seller(self, seller: Seller) -> bool:
        """Только условия по продавцу — без цены, даты и страны.

        Вынесено отдельно, чтобы продавца можно было проверить **до** загрузки
        объявления там, где площадка называет его по идентификатору из ленты.
        На Fiverr это экономит основную часть работы: страница гига весит
        под два мегабайта, а условию «сейчас в сети» отвечает каждый девятый.
        """
        if self.online_only and not seller.is_online:
            # None означает «не знаем» — под «сейчас в сети» не подходит.
            return False
        if self.exclude_business and seller.is_business:
            return False
        if not self.sales.contains(getattr(seller, self.sales_field, None)):
            return False
        if self.max_reviews is not None and seller.reviews_count > self.max_reviews:
            return False

        if self.max_active_listings is not None:
            if seller.active_listings > self.max_active_listings:
                return False
            # Неточное значение — это нижняя граница ("12 и больше"),
            # подтвердить соответствие лимиту нечем, поэтому не пропускаем.
            if not seller.active_listings_exact:
                return False

        if self.registered_from is not None:
            joined = to_date(seller.joined)
            if joined is None or joined < self.registered_from:
                return False
        return True

    def matches(self, listing: Listing) -> bool:
        seller = listing.seller
        if seller is None:
            # Продавца-человека может не быть вовсе: в разделах-магазинах
            # equirodi товар продаёт сама площадка. Условия по продавцу такому
            # объявлению не применить, поэтому при любом из них отсеиваем;
            # если же спрашивали только цену, дату или страну — проверяем их.
            if self.has_seller_conditions:
                return False
        elif not self.matches_seller(seller):
            return False

        if not self.price.is_open and not self.price.contains(listing.price):
            return False

        if self.published_from is not None:
            posted = to_date(listing.post_date)
            if posted is None or posted < self.published_from:
                return False

        if self.query:
            title = (listing.title or "").casefold()
            if not all(word in title for word in self.query.casefold().split()):
                return False

        if self.countries:
            # Объявление без указанной страны подтвердить нечем — не пропускаем,
            # как и в остальных условиях.
            if (listing.country or "").casefold() not in self.countries:
                return False

        return True

    def describe(self) -> str:
        parts = [f"{self.sales_field}: {self.sales}"]
        if not self.price.is_open:
            parts.append(f"цена: {self.price}")
        if self.registered_from:
            parts.append(f"регистрация от {self.registered_from:%d-%m-%Y}")
        if self.published_from:
            parts.append(f"публикация от {self.published_from:%d-%m-%Y}")
        if self.max_active_listings is not None:
            parts.append(f"объявлений ≤ {self.max_active_listings}")
        if self.max_reviews is not None:
            parts.append(f"отзывов ≤ {self.max_reviews}")
        if self.online_only:
            parts.append("только онлайн")
        if self.query:
            parts.append(f"фраза: {self.query}")
        if self.countries:
            parts.append(f"стран: {len(self.countries)}")
        if self.exclude_business:
            parts.append("без бизнес-аккаунтов")
        return ", ".join(parts)
