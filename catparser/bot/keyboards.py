"""Инлайн-клавиатуры мастера фильтров."""

from __future__ import annotations

from datetime import date

from aiogram.types import (
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .config import ALL_CITIES
from .labels import (
    NO_FILTER,
    SHIPPING_ANY,
    SHIPPING_YES,
    category_button,
)
from .state import (
    MAX_LISTINGS_LIMIT,
    FilterState,
    format_date,
    recent_days,
    recent_years,
)

CUSTOM = "✍️ Ввести самому"
FRESH = "Получать самые свежие объявления 🚀"
BACK = "↩️ Назад"

# Непересекающиеся корзины: удобнее выбирать, чем вложенные 0-1 / 0-3 / 0-5.
SALES_PRESETS = ("0-1", "2-5", "6-10", "11-20", "21-50", "51-")


def _rows(builder: InlineKeyboardBuilder, *sizes: int) -> InlineKeyboardMarkup:
    builder.adjust(*sizes)
    return builder.as_markup()


def _with_back(builder: InlineKeyboardBuilder, *sizes: int) -> InlineKeyboardMarkup:
    """Та же клавиатура плюс отдельная строка «Назад» внизу."""
    builder.button(text=BACK, callback_data="nav:back")
    return _rows(builder, *sizes, 1)


def categories_keyboard(state: FilterState) -> InlineKeyboardMarkup:
    """Мультивыбор категорий: две колонки, затем «Все» и «Подтвердить».

    Набор категорий берётся у выбранной площадки, поэтому у каждой он свой.
    """
    builder = InlineKeyboardBuilder()
    order = state.category_ids
    for cid in order:
        builder.button(
            text=category_button(cid, cid in state.categories, state.platform),
            callback_data=f"cat:{cid}",
        )
    builder.button(
        text=(
            "👀 Снять все категории"
            if state.all_categories_selected
            else "👀 Все категории"
        ),
        callback_data="cat:all",
    )
    builder.button(text="✅ Подтвердить выбор", callback_data="cat:done")
    builder.button(text=BACK, callback_data="nav:back")
    builder.adjust(*_category_rows(order), 1, 1, 1)
    return builder.as_markup()


def _category_rows(order: list[str]) -> list[int]:
    """Размеры рядов для списка категорий.

    У площадки с двумя уровнями идентификатор подраздела содержит «/».
    Тогда раздел занимает ряд целиком, а его подразделы идут по два —
    иначе родитель встаёт рядом с чужим потомком и вложенность не читается.
    Плоский список (OfferUp, equirodi) раскладывается как раньше, по два.
    """
    if not any("/" in cid for cid in order):
        return [2] * (len(order) // 2) + ([1] if len(order) % 2 else [])

    rows: list[int] = []
    children = 0
    for cid in order:
        if "/" in cid:
            children += 1
            continue
        rows += [2] * (children // 2) + ([1] if children % 2 else [])
        children = 0
        rows.append(1)
    rows += [2] * (children // 2) + ([1] if children % 2 else [])
    return rows


# Сколько стран показывать на одной странице выбора.
COUNTRIES_PER_PAGE = 16


def country_keyboard(state: FilterState, page: int = 0) -> InlineKeyboardMarkup:
    """Страны объявления: мультивыбор с листанием.

    Список берётся у площадки — у каждой свои обозначения. Стран бывает больше
    сотни, поэтому они листаются страницами, а отмеченные помечаются галочкой.
    Пустой выбор означает «везде»: так по умолчанию ничего не отсекается.
    """
    builder = InlineKeyboardBuilder()
    labels = state.country_labels
    codes = list(labels)
    total_pages = max(1, (len(codes) + COUNTRIES_PER_PAGE - 1) // COUNTRIES_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    chunk = codes[page * COUNTRIES_PER_PAGE : (page + 1) * COUNTRIES_PER_PAGE]
    for code in chunk:
        mark = "✅ " if code in state.countries else ""
        builder.button(text=f"{mark}{labels[code]}", callback_data=f"cnt:{code}")

    nav: list[int] = []
    if total_pages > 1:
        builder.button(text="◀", callback_data=f"cntpage:{page - 1}")
        builder.button(text=f"{page + 1}/{total_pages}", callback_data="cntpage:noop")
        builder.button(text="▶", callback_data=f"cntpage:{page + 1}")
        nav = [3]

    mark = "" if state.countries else "✅ "
    builder.button(text=f"{mark}👀Смотреть везде", callback_data="cnt:none")
    builder.button(text="✅ Подтвердить выбор", callback_data="cnt:done")
    builder.button(text=BACK, callback_data="nav:back")
    rows = [2] * (len(chunk) // 2) + ([1] if len(chunk) % 2 else [])
    return _rows(builder, *rows, *nav, 1, 1, 1)


def online_keyboard() -> InlineKeyboardMarkup:
    """Статус сети продавца."""
    builder = InlineKeyboardBuilder()
    builder.button(text="🟢Онлайн", callback_data="onl:yes")
    builder.button(text=NO_FILTER, callback_data="onl:none")
    return _with_back(builder, 2)


def query_keyboard() -> InlineKeyboardMarkup:
    """Шаг поисковой фразы: она вводится текстом, кнопка только «назад»."""
    builder = InlineKeyboardBuilder()
    builder.button(text=BACK, callback_data="nav:back")
    return _rows(builder, 1)


def sales_keyboard() -> InlineKeyboardMarkup:
    """Диапазон продаж продавца."""
    builder = InlineKeyboardBuilder()
    for preset in SALES_PRESETS:
        builder.button(text=preset, callback_data=f"sales:{preset}")
    builder.button(text=CUSTOM, callback_data="sales:custom")
    builder.button(text=NO_FILTER, callback_data="sales:none")
    return _with_back(builder, 3, 3, 1, 1)


def shipping_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=SHIPPING_YES, callback_data="ship:yes")
    builder.button(text=SHIPPING_ANY, callback_data="ship:any")
    return _with_back(builder, 2)


def registered_keyboard(today: date | None = None) -> InlineKeyboardMarkup:
    """Минимальная дата регистрации продавца — по годам."""
    builder = InlineKeyboardBuilder()
    years = recent_years(today)
    for year in years:
        builder.button(text=str(year), callback_data=f"reg:{year}")
    builder.button(text=NO_FILTER, callback_data="reg:none")
    return _with_back(builder, *([2] * (len(years) // 2)), 1)


def listings_keyboard() -> InlineKeyboardMarkup:
    """Максимум активных объявлений у продавца."""
    builder = InlineKeyboardBuilder()
    for value in (1, 2, 3, 5, 10):
        builder.button(text=str(value), callback_data=f"lst:{value}")
    builder.button(text=CUSTOM, callback_data="lst:custom")
    builder.button(text=NO_FILTER, callback_data="lst:none")
    return _with_back(builder, 3, 2, 1, 1)


def seller_type_keyboard() -> InlineKeyboardMarkup:
    """Частные продавцы или все подряд.

    Опирается на метку профессионального аккаунта, которую ставит сама
    площадка, — поэтому шаг показывается только там, где такая метка есть.
    """
    builder = InlineKeyboardBuilder()
    builder.button(text="🙋Только частные", callback_data="stype:private")
    builder.button(text=NO_FILTER, callback_data="stype:none")
    return _with_back(builder, 2)


def published_keyboard(today: date | None = None) -> InlineKeyboardMarkup:
    """Минимальная дата публикации объявления."""
    builder = InlineKeyboardBuilder()
    days = recent_days(today)
    for day in days:
        builder.button(text=format_date(day), callback_data=f"pub:{format_date(day)}")
    builder.button(text=CUSTOM, callback_data="pub:custom")
    builder.button(text=NO_FILTER, callback_data="pub:none")
    return _with_back(builder, 2, 2, 1, 1, 1)


def reviews_keyboard() -> InlineKeyboardMarkup:
    """Максимум отзывов (комментариев) у продавца."""
    builder = InlineKeyboardBuilder()
    for value in (0, 1, 5, 10):
        builder.button(text=str(value), callback_data=f"rev:{value}")
    builder.button(text=CUSTOM, callback_data="rev:custom")
    builder.button(text=NO_FILTER, callback_data="rev:none")
    return _with_back(builder, 4, 1, 1)


def limit_keyboard() -> InlineKeyboardMarkup:
    """Сколько объявлений показать."""
    builder = InlineKeyboardBuilder()
    for value in (5, 10, 15, 30, 60, 80, 100, 300, 500):
        builder.button(text=str(value), callback_data=f"lim:{value}")
    builder.button(text=FRESH, callback_data="lim:fresh")
    return _with_back(builder, 4, 4, 1)


def confirm_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🚀 Запустить поиск", callback_data="go:run")
    builder.button(text="✏️ Изменить фильтры", callback_data="go:edit")
    builder.button(text=BACK, callback_data="nav:back")
    return _rows(builder, 1, 1, 1)


def preset_name_keyboard() -> InlineKeyboardMarkup:
    """Последний шаг мастера: имя пресета вводится текстом, кнопка одна."""
    builder = InlineKeyboardBuilder()
    builder.button(text="⏭ Пропустить", callback_data="pre:skip")
    return _rows(builder, 1)


# -- настройки ---------------------------------------------------------------


def settings_keyboard(scope_title: str, repeat: str, with_scope: bool = True):
    """Экран настроек: текущие значения прямо на кнопках.

    `with_scope` — показывать ли выбор области. У площадки с единственной
    точкой поиска выбирать не из чего, и кнопка вела бы на пустой экран.
    """
    builder = InlineKeyboardBuilder()
    sizes = []
    if with_scope:
        builder.button(text=f"🌎 Область: {scope_title}", callback_data="set:scope")
        sizes.append(1)
    builder.button(text=f"🔁 Повторы: {repeat}", callback_data="set:repeat")
    builder.button(text="🧹 Сбросить показанные", callback_data="set:forget")
    builder.button(text="◀️ Закрыть", callback_data="set:close")
    return _rows(builder, *sizes, 1, 1, 1)


# Подпись -> значение для настройки повторов.
REPEAT_CHOICES = {
    "Разрешить": "0",
    "6 часов": "6",
    "24 часа": "24",
    "3 дня": "72",
    "Никогда": "never",
}


def repeat_keyboard(current: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for label, value in REPEAT_CHOICES.items():
        mark = "✅ " if value == current else ""
        builder.button(text=f"{mark}{label}", callback_data=f"rep:{value}")
    builder.button(text="◀️ Назад", callback_data="set:open")
    return _rows(builder, 3, 2, 1)


def presets_keyboard(
    presets: list[dict], back: str = "set:open"
) -> InlineKeyboardMarkup:
    """Список пресетов: слева загрузка, справа удаление.

    `back` — куда ведёт «Назад»: экран настроек или выбор режима поиска.
    """
    builder = InlineKeyboardBuilder()
    sizes: list[int] = []
    for index, preset in enumerate(presets):
        builder.button(text=f"📂 {preset['name']}", callback_data=f"pre:load:{index}")
        builder.button(text="🗑", callback_data=f"pre:del:{index}")
        sizes.append(2)
    builder.button(text="◀️ Назад", callback_data=back)
    return _rows(builder, *sizes, 1)


# -- нижние клавиатуры -------------------------------------------------------

STOP_BUTTON = "⛔ Остановить поиск"

# Кнопки нижней клавиатуры -> команда, которую они запускают.
MENU = {
    "🔍 Новый поиск": "search",
    "👤 Профиль": "profile",
    "⚙️ Настройки": "settings",
    "ℹ️ Помощь": "help",
    STOP_BUTTON: "stop",
}


def menu_keyboard() -> ReplyKeyboardMarkup:
    """Нижняя клавиатура в спокойном состоянии."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔍 Новый поиск")],
            [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="⚙️ Настройки")],
            [KeyboardButton(text="ℹ️ Помощь")],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выберите команду или введите значение",
    )


def searching_keyboard() -> ReplyKeyboardMarkup:
    """Нижняя клавиатура во время обхода: только остановка."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=STOP_BUTTON)]],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Идёт поиск…",
    )


# -- площадки ----------------------------------------------------------------

def platforms_keyboard() -> InlineKeyboardMarkup:
    """Выбор площадки — первый экран поиска.

    Список берётся из реестра `platforms`: подключил новый сайт — кнопка
    появилась сама, править клавиатуру не нужно.
    """
    from ..platforms import titles

    builder = InlineKeyboardBuilder()
    for key, label in titles().items():
        builder.button(text=label, callback_data=f"plat:{key}")
    return _rows(builder, 1)


def mode_keyboard(presets: int) -> InlineKeyboardMarkup:
    """Что делать на выбранной площадке: пройти мастер или взять пресет."""
    builder = InlineKeyboardBuilder()
    builder.button(text="🆕 Новый поиск", callback_data="mode:new")
    builder.button(text=f"📂 Поиск по пресету ({presets})", callback_data="mode:preset")
    builder.button(text="◀️ Назад", callback_data="mode:back")
    return _rows(builder, 1, 1, 1)


# -- выбор города ------------------------------------------------------------

# Сколько городов показывать на одной странице списка.
CITIES_PER_PAGE = 20


def cities_keyboard(cities: list, current: str, page: int = 0) -> InlineKeyboardMarkup:
    """Выбор города поиска: «вся страна» плюс постраничный список.

    Входа в пресеты здесь нет: он есть на экране выбора площадки
    («📂 Поиск по пресету»), и дублировать его на каждом шаге незачем.
    """
    builder = InlineKeyboardBuilder()
    total_pages = max(1, (len(cities) + CITIES_PER_PAGE - 1) // CITIES_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    # У площадки без географической привязки точка одна: кнопка «вся страна»
    # и постраничный список были бы выбором из одного варианта.
    if len(cities) <= 1:
        label = cities[0].city if cities else "Вся выдача"
        builder.button(text=f"✅ {label}", callback_data="city:all")
        builder.button(text="✅ Подтвердить выбор", callback_data="city:done")
        builder.button(text=BACK, callback_data="nav:back")
        return _rows(builder, 1)

    mark = "✅ " if current == ALL_CITIES else ""
    builder.button(
        text=f"{mark}🇺🇸 Вся США ({len(cities)} городов)", callback_data="city:all"
    )

    chunk = cities[page * CITIES_PER_PAGE : (page + 1) * CITIES_PER_PAGE]
    for location in chunk:
        mark = "✅ " if location.zip_code == current else ""
        builder.button(
            text=f"{mark}{location.city}, {location.state}",
            callback_data=f"city:{location.zip_code}",
        )

    nav: list[int] = []
    if total_pages > 1:
        builder.button(text="◀", callback_data=f"citypage:{page - 1}")
        builder.button(text=f"{page + 1}/{total_pages}", callback_data="citypage:noop")
        builder.button(text="▶", callback_data=f"citypage:{page + 1}")
        nav = [3]

    # Выбор города сам по себе шаг не завершает — как и на экране категорий,
    # переход дальше только по явному подтверждению.
    builder.button(text="✅ Подтвердить выбор", callback_data="city:done")
    builder.button(text=BACK, callback_data="nav:back")

    builder.adjust(1, *([2] * ((len(chunk) + 1) // 2)), *nav, 1, 1)
    return builder.as_markup()


# -- тексты шагов ------------------------------------------------------------

STEP_PROMPTS = {
    "city": "🌎 Где искать? Вся страна или конкретный город:",
    "query": "🔎 Введите поисковую фразу — одно-два слова, например "
    "<code>logo design</code> или <code>seo</code>:",
    "country": "🏰 В каких странах искать? Можно отметить несколько:",
    "online": "🛜 Какой статус сети у продавца?",
    "categories": "🛍️ Выберите категории:",
    "sales": "👥 Выберите диапазон продаж продавца:",
    "shipping": "📦 Выберите доставку:",
    "registered": "📅 Выберите минимальную дату регистрации продавца:",
    "listings": "📃 Укажите максимально допустимое количество объявлений у продавца:",
    "seller_type": "🧑‍🌾 Какие продавцы вам нужны?",
    "published": "🕜 Введите минимальную дату публикации товара на сайте:",
    "reviews": "⭐️ Введите максимально допустимое количество комментариев у продавца:",
    "limit": "📋 Введите максимально допустимое количество объявлений, "
    "которые вы готовы получить:",
    "preset": "💾 Введите название, чтобы сохранить эти фильтры пресетом "
    "и запускать их потом одним нажатием.",
}

CUSTOM_PROMPTS = {
    "sales": "Введите диапазон продаж, например <code>0-20</code>, "
    "<code>5-</code> или <code>-30</code>:",
    # Потолок здесь про OfferUp: там объявления продавца приходят страницами
    # по 12. Площадки с готовым счётчиком принимают любое число — проверку
    # делает `max_listings_limit` по ключу площадки.
    "listings": f"Введите число (на OfferUp — не больше {MAX_LISTINGS_LIMIT}: "
    "больше сайт не раскрывает, он отдаёт объявления продавца страницами по 12):",
    "published": "Введите дату в формате <code>ДД-ММ-ГГГГ</code>, "
    "например <code>17-09-2026</code>:",
    "reviews": "Введите максимальное количество комментариев, например <code>3</code>:",
}


def keyboard_for(
    step: str,
    state: FilterState,
    scope: str = "",
    page: int = 0,
) -> InlineKeyboardMarkup:
    if step == "city":
        from ..platforms import locations as platform_locations

        return cities_keyboard(platform_locations(state.platform), scope, page)
    if step == "query":
        return query_keyboard()
    if step == "country":
        return country_keyboard(state, page)
    if step == "online":
        return online_keyboard()
    if step == "categories":
        return categories_keyboard(state)
    if step == "sales":
        return sales_keyboard()
    if step == "shipping":
        return shipping_keyboard()
    if step == "registered":
        return registered_keyboard()
    if step == "listings":
        return listings_keyboard()
    if step == "seller_type":
        return seller_type_keyboard()
    if step == "published":
        return published_keyboard()
    if step == "reviews":
        return reviews_keyboard()
    if step == "limit":
        return limit_keyboard()
    if step == "preset":
        return preset_name_keyboard()
    raise ValueError(f"неизвестный шаг мастера: {step}")
