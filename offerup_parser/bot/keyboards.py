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
    CATEGORY_ORDER,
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
    """Мультивыбор категорий: две колонки, затем «Все» и «Подтвердить»."""
    builder = InlineKeyboardBuilder()
    for cid in CATEGORY_ORDER:
        builder.button(
            text=category_button(cid, cid in state.categories), callback_data=f"cat:{cid}"
        )
    all_selected = len(state.categories) == len(CATEGORY_ORDER)
    builder.button(
        text="👀 Снять все категории" if all_selected else "👀 Все категории",
        callback_data="cat:all",
    )
    builder.button(text="✅ Подтвердить выбор", callback_data="cat:done")
    builder.button(text=BACK, callback_data="nav:back")
    builder.adjust(*([2] * (len(CATEGORY_ORDER) // 2)), 1, 1, 1)
    return builder.as_markup()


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
    builder.button(text="💾 Сохранить пресет", callback_data="go:save")
    builder.button(text="✏️ Изменить фильтры", callback_data="go:edit")
    builder.button(text=BACK, callback_data="nav:back")
    builder.button(text="❌ Отмена", callback_data="go:cancel")
    return _rows(builder, 1, 1, 1, 1, 1)


def preset_name_keyboard() -> InlineKeyboardMarkup:
    """Экран ввода названия пресета: можно передумать."""
    builder = InlineKeyboardBuilder()
    builder.button(text="🚫 Не сохранять", callback_data="pre:skip")
    return _rows(builder, 1)


# -- настройки ---------------------------------------------------------------


def settings_keyboard(scope_title: str, tz: float, repeat: str, presets: int):
    """Экран настроек: текущие значения прямо на кнопках."""
    builder = InlineKeyboardBuilder()
    builder.button(text=f"🌎 Область: {scope_title}", callback_data="set:scope")
    builder.button(text=f"🕒 Часовой пояс: {_tz_label(tz)}", callback_data="set:tz")
    builder.button(text=f"🔁 Повторы: {repeat}", callback_data="set:repeat")
    builder.button(text=f"📂 Пресеты ({presets})", callback_data="set:presets")
    builder.button(text="🧹 Сбросить показанные", callback_data="set:forget")
    builder.button(text="◀️ Закрыть", callback_data="set:close")
    return _rows(builder, 1, 1, 1, 1, 1, 1)


def _tz_label(offset: float) -> str:
    sign = "+" if offset >= 0 else "−"
    value = abs(offset)
    text = f"{value:g}"
    return f"UTC{sign}{text}"


TZ_CHOICES = (-8.0, -7.0, -5.0, -4.0, 0.0, 1.0, 2.0, 3.0, 4.0, 5.0)


def timezone_keyboard(current: float) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for offset in TZ_CHOICES:
        mark = "✅ " if offset == current else ""
        builder.button(text=f"{mark}{_tz_label(offset)}", callback_data=f"tz:{offset:g}")
    builder.button(text="◀️ Назад", callback_data="set:open")
    return _rows(builder, 3, 3, 2, 2, 1)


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

# Сейчас работает только OfferUp, остальные добавятся позже — поэтому выбор
# вынесен в отдельный экран, а не зашит в код.
PLATFORMS = {"offerup": "🛒 OfferUp"}


def platforms_keyboard() -> InlineKeyboardMarkup:
    """Выбор площадки — первый экран поиска."""
    builder = InlineKeyboardBuilder()
    for key, label in PLATFORMS.items():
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
    """Выбор города поиска: «вся страна» плюс постраничный список."""
    builder = InlineKeyboardBuilder()
    total_pages = max(1, (len(cities) + CITIES_PER_PAGE - 1) // CITIES_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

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
    "categories": "🛍️ Выберите категории:",
    "sales": "👥 Выберите диапазон продаж продавца:",
    "shipping": "📦 Выберите доставку:",
    "registered": "📅 Выберите минимальную дату регистрации продавца:",
    "listings": "📃 Укажите максимально допустимое количество объявлений у продавца:",
    "published": "🕜 Введите минимальную дату публикации товара на сайте:",
    "reviews": "⭐️ Введите максимально допустимое количество комментариев у продавца:",
    "limit": "📋 Введите максимально допустимое количество объявлений, "
    "которые вы готовы получить:",
}

CUSTOM_PROMPTS = {
    "sales": "Введите диапазон продаж, например <code>0-20</code>, "
    "<code>5-</code> или <code>-30</code>:",
    "listings": f"Введите число от 1 до {MAX_LISTINGS_LIMIT} "
    "(больше сайт не раскрывает — он отдаёт объявления продавца страницами по 12):",
    "published": "Введите дату в формате <code>ДД-ММ-ГГГГ</code>, "
    "например <code>17-09-2026</code>:",
    "reviews": "Введите максимальное количество комментариев, например <code>3</code>:",
}


def keyboard_for(
    step: str, state: FilterState, scope: str = "", page: int = 0
) -> InlineKeyboardMarkup:
    if step == "city":
        from ..locations import load_cities

        return cities_keyboard(load_cities(), scope, page)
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
    if step == "published":
        return published_keyboard()
    if step == "reviews":
        return reviews_keyboard()
    if step == "limit":
        return limit_keyboard()
    raise ValueError(f"неизвестный шаг мастера: {step}")
