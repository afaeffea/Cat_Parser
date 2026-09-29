"""Состояние мастера фильтров и его текстовое представление."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from ..filters import ListingFilter, Range, parse_date, parse_range
from ..platforms import REGISTRY, supported_filters
from .labels import category_line, category_order

# Шаги мастера в порядке прохождения. Город идёт первым: от него зависит
# вся остальная выдача.
STEPS = (
    # Поисковая фраза: там, где у площадки нет дерева категорий, а есть поиск
    # по словам. Вводится текстом, поэтому идёт первой.
    "query",
    "city",
    # Страна: имеет смысл там, где площадка охватывает несколько стран.
    "country",
    "categories",
    "sales",
    "shipping",
    "registered",
    "listings",
    # Тип продавца: есть не везде — на OfferUp сайт его не показывает.
    "seller_type",
    # Статус сети продавца: есть там, где площадка его показывает.
    "online",
    "published",
    "reviews",
    "limit",
    # Последний шаг — предложение сохранить набор фильтров.
    "preset",
)


def steps_for(platform: str) -> tuple[str, ...]:
    """Шаги мастера для площадки — в том же порядке, но без лишних.

    Площадка объявляет, какие фильтры она умеет (`Platform.supported_filters`).
    Всё остальное не показывается: фильтр, который сайт не поддерживает,
    вводил бы в заблуждение.
    """
    allowed = supported_filters(platform)
    if not allowed:
        return STEPS
    return tuple(step for step in STEPS if step in allowed)


# Сколько последних дней предлагать кнопками на шаге «дата публикации».
PUBLISHED_DAYS = 5
# Сколько лет назад предлагать на шаге «регистрация продавца».
REGISTERED_YEARS = 6

# Верхняя граница для «кол-ва объявлений у продавца» на OfferUp: сайт отдаёт
# список страницами по 12, поэтому точно проверить можно только до 11.
# У площадок с готовым счётчиком потолка нет — см. `max_listings_limit`.
MAX_LISTINGS_LIMIT = 11


def max_listings_limit(platform: str) -> int | None:
    """Потолок для шага «кол-во объявлений»; None — потолка нет."""
    known = REGISTRY.get(platform)
    return known.max_listings_limit if known else MAX_LISTINGS_LIMIT


def recent_days(today: date | None = None, count: int = PUBLISHED_DAYS) -> list[date]:
    """Последние N дней, начиная с сегодняшнего."""
    base = today or date.today()
    return [base - timedelta(days=offset) for offset in range(count)]


def recent_years(today: date | None = None, count: int = REGISTERED_YEARS) -> list[int]:
    """Годы для кнопок «минимальная дата регистрации»."""
    base = today or date.today()
    return [base.year - offset for offset in range(count)]


def format_date(value: date) -> str:
    return value.strftime("%d-%m-%Y")


@dataclass
class FilterState:
    """Что выбрал пользователь. Сериализуется в FSM-хранилище aiogram."""

    # Ключ площадки из реестра `platforms`, не подпись.
    platform: str = "offerup"
    # Поисковая фраза, которую ввёл пользователь; пусто — фильтра нет.
    query: str = ""
    # True — показывать только тех, кто сейчас в сети.
    online_only: bool = False
    # Выбранные страны в терминах площадки («France», «PK»). Пусто — все.
    countries: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    sales: str = "0-1"
    shipping_only: bool = False
    registered_year: int | None = None
    max_active_listings: int | None = None
    # True — оставить только частных продавцов, отбросив профессиональные
    # аккаунты. Работает там, где площадка помечает тип аккаунта.
    only_private: bool = False
    published_from: str | None = None
    max_reviews: int | None = None
    limit: int | None = 30
    # True — «получать самые свежие объявления» вместо числового лимита.
    newest_first: bool = False

    # -- сериализация --------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "query": self.query,
            "online_only": self.online_only,
            "countries": list(self.countries),
            "categories": list(self.categories),
            "sales": self.sales,
            "shipping_only": self.shipping_only,
            "registered_year": self.registered_year,
            "max_active_listings": self.max_active_listings,
            "only_private": self.only_private,
            "published_from": self.published_from,
            "max_reviews": self.max_reviews,
            "limit": self.limit,
            "newest_first": self.newest_first,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "FilterState":
        if not data:
            return cls()
        known = {key: data[key] for key in cls().to_dict() if key in data}
        return cls(**known)

    # -- операции мастера ----------------------------------------------------

    @property
    def crawl_targets(self) -> list[str]:
        """Что просить у оркестратора: категории или поисковую фразу.

        У площадки с поиском по словам дерева категорий нет — фразу она
        принимает на их месте (`Platform.resolve_category`). Так поиск
        обходится без правок протокола.
        """
        if "query" in self.steps:
            return [self.query] if self.query else []
        return list(self.categories)

    @property
    def category_ids(self) -> list[str]:
        """Все категории выбранной площадки в порядке кнопок."""
        return category_order(self.platform)

    @property
    def steps(self) -> tuple[str, ...]:
        """Шаги мастера, которые проходит эта площадка."""
        return steps_for(self.platform)

    def toggle_country(self, code: str) -> None:
        """Отметить страну или снять отметку."""
        if code in self.countries:
            self.countries.remove(code)
        else:
            self.countries.append(code)
            order = list(self.country_labels)
            self.countries.sort(key=lambda c: order.index(c) if c in order else 999)

    def select_all_countries(self) -> None:
        """«Смотреть везде» — снять все отметки: пустой список значит «все»."""
        self.countries = []

    def toggle_category(self, cid: str) -> None:
        order = self.category_ids
        if cid in self.categories:
            self.categories.remove(cid)
        else:
            self.categories.append(cid)
            # Держим порядок таким же, как на клавиатуре.
            self.categories.sort(key=order.index)

    @property
    def all_categories_selected(self) -> bool:
        """Выбраны ли все разделы верхнего уровня.

        Считается по верхнему уровню, а не по длине списка кнопок: подразделы
        в «Все категории» не входят, иначе одна лента обходилась бы дважды.
        """
        tops = {cid for cid in self.category_ids if "/" not in cid}
        return bool(tops) and tops <= set(self.categories)

    def select_all_categories(self) -> None:
        """Переключатель «Все категории»: выбрать все либо снять всё.

        Выбираются только разделы верхнего уровня: подраздел уже входит
        в свой раздел, и брать оба — значит обходить одну ленту дважды.
        Признак подраздела — «/» в идентификаторе.
        """
        order = self.category_ids
        tops = [cid for cid in order if "/" not in cid]
        self.categories = [] if set(self.categories) >= set(tops) else list(tops)

    # -- перевод в фильтр парсера --------------------------------------------

    @property
    def registered_from(self) -> date | None:
        return date(self.registered_year, 1, 1) if self.registered_year else None

    @property
    def published_date(self) -> date | None:
        return parse_date(self.published_from) if self.published_from else None

    @property
    def sales_range(self) -> Range:
        return parse_range(self.sales)

    @property
    def result_limit(self) -> int | None:
        """Сколько объявлений показать. None — пока не кончится обход."""
        return None if self.newest_first else self.limit

    def to_filter(self) -> ListingFilter:
        """Собрать фильтр парсера из выбранного в мастере.

        Условие попадает в фильтр, только если соответствующий шаг у площадки
        есть. Иначе значение по умолчанию (например, продажи «0-1») молча
        отсеивало бы выдачу по метрике, которой на сайте нет вовсе.
        """
        steps = set(self.steps)
        return ListingFilter(
            sales=self.sales_range if "sales" in steps else Range(),
            sales_field="items_sold",
            registered_from=self.registered_from if "registered" in steps else None,
            published_from=self.published_date if "published" in steps else None,
            max_active_listings=(
                self.max_active_listings if "listings" in steps else None
            ),
            max_reviews=self.max_reviews if "reviews" in steps else None,
            exclude_business=self.only_private if "seller_type" in steps else False,
            countries=(
                frozenset(self.countries) if "country" in steps else frozenset()
            ),
            query=self.query if "query" in steps else None,
            online_only=self.online_only if "online" in steps else False,
        )

    # -- вывод ---------------------------------------------------------------

    @property
    def country_labels(self) -> dict[str, str]:
        """Страны выбранной площадки: значение -> подпись."""
        from ..platforms import countries

        return countries(self.platform)

    def line_for(self, step: str, scope_title: str = "") -> list[str]:
        """Две строки сводки для одного шага: заголовок и выбранное значение.

        Один и тот же код рисует и итоговый экран, и блок «что уже выбрано»
        над текущим вопросом — иначе они рано или поздно разъедутся.
        """
        if step == "city":
            return ["🌎 Область поиска:", f"┗ {scope_title}"] if scope_title else []

        if step == "query":
            return [
                "🔎 Поисковая фраза:",
                f"┗ {self.query}" if self.query else "┗ не задана",
            ]

        if step == "country":
            head = ["🏰 Страна:"]
            if not self.countries:
                return head + ["┗ 👀Смотреть везде"]
            labels = self.country_labels
            if len(self.countries) > 4:
                return head + [f"┗ выбрано стран: {len(self.countries)}"]
            return head + [
                f"┗ {labels.get(code, code)}" for code in self.countries
            ]

        if step == "categories":
            head = ["🛍️ Категория:"]
            if not self.categories:
                return head + ["┗ не выбрана"]
            if self.all_categories_selected:
                return head + ["┗ 👀Все категории"]
            return head + [
                f"┗ {category_line(cid, self.platform)}" for cid in self.categories
            ]

        if step == "sales":
            return ["👥 Диапазон продаж:", f"┗ {self.sales}" if self.sales else "┗ 🔴Без фильтра"]

        if step == "shipping":
            return [
                "📦 Доставка:",
                "┗ 🚛С доставкой" if self.shipping_only else "┗ 🈚Без фильтра",
            ]

        if step == "registered":
            return [
                "📅 Регистрация продавца:",
                f"┗ {self.registered_year}" if self.registered_year else "┗ 🔴Без фильтра",
            ]

        if step == "listings":
            return [
                "📃 Кол-во объявлений:",
                f"┗ {self.max_active_listings}"
                if self.max_active_listings is not None
                else "┗ 🔴Без фильтра",
            ]

        if step == "seller_type":
            return [
                "🧑‍🌾 Тип продавца:",
                "┗ 🙋Только частные" if self.only_private else "┗ 🔴Без фильтра",
            ]

        if step == "online":
            return [
                "🛜 Статус сети продавца:",
                "┗ 🟢Онлайн" if self.online_only else "┗ 🔴Без фильтра",
            ]

        if step == "published":
            return [
                "🕜 Дата публикации:",
                f"┗ {self.published_from}" if self.published_from else "┗ 🔴Без фильтра",
            ]

        if step == "reviews":
            return [
                "⭐️ Кол-во комментариев:",
                f"┗ {self.max_reviews}" if self.max_reviews is not None else "┗ 🔴Без фильтра",
            ]

        if step == "limit":
            if self.newest_first:
                return ["🚫 Показывать самые свежие объявления 🚀"]
            return [f"🚫 Показывать не более {self.limit} объявлений"]

        if step == "preset":
            return []  # сохранение пресета в сводку не попадает

        return []

    @property
    def platform_title(self) -> str:
        """Подпись площадки для сводки; ключ в интерфейсе не показываем."""
        from ..platforms import titles

        return titles().get(self.platform, self.platform.upper())

    def progress(self, step: str, scope_title: str = "") -> str:
        """Что уже выбрано к моменту шага `step` — показывается над вопросом.

        Шага может не оказаться в списке: у площадки свой набор, а в FSM
        мог остаться шаг от прошлой версии бота или от другой площадки.
        Падать из-за этого нельзя — просто показываем всё, что уже выбрано.
        """
        lines = ["🌐 Площадка:", f"┗ {self.platform_title}"]
        order = self.steps
        cut = order.index(step) if step in order else len(order)
        for done in order[:cut]:
            lines.extend(self.line_for(done, scope_title))
        return "\n".join(lines)

    def render(self, scope_title: str = "") -> str:
        """Блок с фильтрами в том виде, в каком его показывает бот."""
        lines = ["🎛️ Фильтры:", "🌐 Площадка:", f"┗ {self.platform_title}"]
        for step in self.steps:
            if step == "city" and not scope_title:
                continue  # область поиска печатается отдельной строкой ниже
            lines.extend(self.line_for(step, scope_title))
        return "\n".join(lines)


def parse_positive_int(text: str, maximum: int | None = None) -> int:
    """Разобрать число, введённое вручную («Ввести самому»)."""
    raw = (text or "").strip()
    if not raw.isdigit():
        raise ValueError("нужно целое число, например 5")
    value = int(raw)
    if maximum is not None and value > maximum:
        raise ValueError(f"не больше {maximum}")
    return value


def parse_user_date(text: str) -> str:
    """Проверить дату, введённую вручную, и вернуть её в формате ДД-ММ-ГГГГ."""
    parsed = parse_date(text)
    if parsed is None:
        raise ValueError("нужна дата в формате ДД-ММ-ГГГГ")
    if parsed > datetime.now().date():
        raise ValueError("дата в будущем")
    return format_date(parsed)
