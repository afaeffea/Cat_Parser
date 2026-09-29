"""Обработчики телеграм-бота: мастер фильтров, настройки и выдача результатов.

Каждое служебное сообщение бота — фирменная картинка с подписью (см. `media`).
Карточки найденных объявлений идут со своим фото и без кнопок под ними.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, InputMediaDocument, Message

from ..filters import FilterError, parse_range
from ..models import Listing, SearchLocation
from . import exports, media
from .cards import render_card
from .config import ALL_CITIES, BotConfig
from . import profile as profile_screen
from .keyboards import (
    CITIES_PER_PAGE,
    CUSTOM_PROMPTS,
    MENU,
    REPEAT_CHOICES,
    STEP_PROMPTS,
    STOP_BUTTON,
    confirm_keyboard,
    keyboard_for,
    menu_keyboard,
    mode_keyboard,
    platforms_keyboard,
    presets_keyboard,
    repeat_keyboard,
    searching_keyboard,
    settings_keyboard,
)
from ..platforms import (
    find_location as platform_find_location,
    locations as platform_locations,
    titles,
)
from .search import SearchProgress, SearchRun, SearchSettings
from .userdb import Store
from .state import (
    MAX_LISTINGS_LIMIT,
    FilterState,
    max_listings_limit,
    parse_positive_int,
    parse_user_date,
)

log = logging.getLogger(__name__)

router = Router()

# Заполняются при сборке приложения.
config: BotConfig | None = None
# Профили, пресеты, настройки чатов и история показов.
store: Store | None = None

# Активные поиски: chat_id -> SearchRun. Нужны, чтобы кнопка остановки работала.
active_runs: dict[int, SearchRun] = {}

# Пауза между карточками: Telegram ограничивает частоту сообщений в один чат.
SEND_INTERVAL = 0.4

# Поисковая фраза: длиннее просто не бывает осмысленной, а в адрес гига
# укладывается несколько слов.
MAX_QUERY_LENGTH = 60

MAX_PRESETS = 12
MAX_PRESET_NAME = 40

class Wizard(StatesGroup):
    """Состояния мастера: выбор кнопками и ручной ввод."""

    choosing = State()
    typing = State()


WELCOME = (
    "👋 Добро пожаловать в Cat Parse\n\n"
    "Он проходит по выбранным категориям и оставляет только те объявления,"
    "чей продавец подходит под ваши условия: число продаж, отзывов, "
    "активных объявлений и дата регистрации.\n\n"
    "Нажмите «🔍 Новый поиск» внизу — мастер проведёт по шагам."
)

HELP = (
    "ℹ️ <b>Как это работает</b>\n\n"
    "«🔍 Новый поиск» — сначала площадка, затем область поиска и фильтры. "
    "Набор вопросов зависит от площадки: спрашивается только то, что сайт "
    "действительно умеет фильтровать. В конце можно сохранить набор фильтров "
    "как пресет и запускать его потом одним нажатием.\n\n"
    "<b>Про фильтры</b>\n"
    "• <b>Продажи</b> — счётчик продаж из профиля продавца (есть на OfferUp).\n"
    f"• <b>Кол-во объявлений</b> — активные объявления продавца. На OfferUp "
    f"точно до {MAX_LISTINGS_LIMIT}: сайт отдаёт их страницами по 12. "
    "На Equirodi счётчик точный.\n"
    "• <b>Регистрация</b> — не раньше 1 января выбранного года.\n\n"
    "«⚙️ Настройки» — область поиска, повторы и пресеты."
)


# -- вспомогательное ---------------------------------------------------------


def allowed(user_id: int | None) -> bool:
    return config is None or user_id is None or config.is_allowed(user_id)


def db_path() -> str:
    return config.db_path if config else "offerup.db"


async def get_state(fsm: FSMContext) -> FilterState:
    data = await fsm.get_data()
    return FilterState.from_dict(data.get("filters"))


async def save_state(fsm: FSMContext, state: FilterState) -> None:
    await fsm.update_data(filters=state.to_dict())


async def current_scope(fsm: FSMContext) -> str:
    """ZIP выбранного города либо ALL_CITIES для обхода всей страны."""
    data = await fsm.get_data()
    return data.get("zip") or (config.default_zip if config else ALL_CITIES)


def scope_locations(scope: str, platform: str = "offerup") -> list[SearchLocation]:
    if scope == ALL_CITIES:
        return platform_locations(platform)
    return [platform_find_location(platform, scope)]


def scope_title(scope: str, platform: str = "offerup") -> str:
    """Подпись области поиска.

    У площадки без географической привязки точка всего одна, и писать
    «вся страна (1 город)» было бы странно — показываем её название.
    """
    pool = platform_locations(platform)
    if scope == ALL_CITIES or len(pool) <= 1:
        if len(pool) == 1:
            return pool[0].city
        return f"🇺🇸 Вся США ({len(pool)} городов)"
    location = platform_find_location(platform, scope)
    return f"{location.city}, {location.state}"


def scope_page(scope: str, platform: str = "offerup") -> int:
    """Страница списка городов, на которой находится выбранный город."""
    if scope == ALL_CITIES:
        return 0
    for index, location in enumerate(platform_locations(platform)):
        if location.zip_code == scope:
            return index // CITIES_PER_PAGE
    return 0


# -- настройки чата (перекрывают .env) ---------------------------------------


# Часовой пояс общий для всех: московское время. Меняется только через
# BOT_TZ_OFFSET в окружении, из интерфейса не настраивается.
MOSCOW_OFFSET = 3.0


def bot_tz() -> float:
    return config.tz_offset_hours if config else MOSCOW_OFFSET


async def chat_repeat_raw(chat_id: int) -> str:
    """Сырое значение настройки повторов: «0», «24», «never»."""
    saved = (await store.get_chat_settings(chat_id)).get("repeat_hours")
    if saved is not None:
        return str(saved)
    hours = config.repeat_after_hours if config else 24.0
    return "never" if hours is None else f"{hours:g}"


async def chat_repeat_hours(chat_id: int) -> float | None:
    raw = await chat_repeat_raw(chat_id)
    return None if raw == "never" else float(raw)


def repeat_label(raw: str) -> str:
    for label, value in REPEAT_CHOICES.items():
        if value == raw:
            return label
    return f"{raw} ч"


# -- шаги мастера ------------------------------------------------------------


async def show_step(message: Message, fsm: FSMContext, step: str, new: bool = False) -> None:
    """Показать очередной шаг мастера."""
    state = await get_state(fsm)
    scope = await current_scope(fsm)
    await fsm.update_data(step=step, typing=None)
    await fsm.set_state(Wizard.choosing)

    title = scope_title(scope, state.platform)
    markup = keyboard_for(step, state, scope, scope_page(scope, state.platform))
    # Над вопросом показываем уже сделанный выбор — видно, что нажал до этого.
    done = state.progress(step, title)
    text = f"{done}\n\n{STEP_PROMPTS[step]}" if done else STEP_PROMPTS[step]
    if step == "city":
        text += f"\n\nСейчас выбрано: {title}"
    if step == "query":
        # Фраза вводится текстом — сразу ждём ввода, нажимать ничего не нужно.
        await fsm.update_data(typing="query")
        await fsm.set_state(Wizard.typing)
    if step == "preset":
        # Имя вводится текстом, поэтому сразу переводим бота в ожидание ввода:
        # пользователю не нужно ничего нажимать, чтобы начать печатать.
        text = f"{state.render(title)}\n\n{STEP_PROMPTS[step]}"
        await fsm.update_data(typing="preset")
        await fsm.set_state(Wizard.typing)

    if new:
        await media.send(message, text, markup)
    else:
        await media.update(message, text, markup)


async def advance(message: Message, fsm: FSMContext, step: str) -> None:
    """Перейти к следующему шагу или показать подтверждение."""
    # Набор шагов зависит от площадки: лишние вопросы она просто не задаёт.
    steps = (await get_state(fsm)).steps
    index = steps.index(step) if step in steps else -1
    if 0 <= index and index + 1 < len(steps):
        await show_step(message, fsm, steps[index + 1])
    else:
        await show_summary(message, fsm)


async def show_summary(message: Message, fsm: FSMContext) -> None:
    state = await get_state(fsm)
    scope = await current_scope(fsm)
    await fsm.update_data(step="summary")
    text = state.render(scope_title(scope, state.platform))
    await media.update(message, text, confirm_keyboard())


# -- команды и нижняя клавиатура ---------------------------------------------


async def start_search(message: Message, state: FSMContext) -> None:
    """Сбросить фильтры и открыть первый шаг мастера."""
    if not allowed(message.from_user.id if message.from_user else None):
        await message.answer("⛔ Доступ к этому боту ограничен.")
        return
    data = await state.get_data()
    # Фильтры сбрасываем, выбранную область поиска оставляем.
    await state.set_data({"zip": data.get("zip")})
    await save_state(state, FilterState())
    await media.send(message, "🧭 Выберите площадку:", platforms_keyboard())


async def show_mode(message: Message, fsm: FSMContext) -> None:
    """Экран после выбора площадки: мастер с нуля или готовый пресет."""
    presets = len(await store.list_presets(message.chat.id))
    filters = await get_state(fsm)
    await media.update(
        message,
        f"{filters.platform_title}\n\nКак ищем?",
        mode_keyboard(presets),
    )


async def show_profile(message: Message) -> None:
    """Баланс, бонусы и подписка. Значения нулевые, пока нет оплат."""
    user_id = message.from_user.id if message.from_user else message.chat.id
    user = await store.get_user(user_id)
    await media.send(message, profile_screen.render(user), image="profile")


async def show_settings(message: Message, fsm: FSMContext, new: bool = False) -> None:
    chat_id = message.chat.id
    scope = await current_scope(fsm)
    filters = await get_state(fsm)
    markup = settings_keyboard(
        scope_title(scope, filters.platform),
        repeat_label(await chat_repeat_raw(chat_id)),
        with_scope=len(platform_locations(filters.platform)) > 1,
    )
    text = "⚙️ Настройки"
    if new:
        await media.send(message, text, markup)
    else:
        await media.update(message, text, markup)


async def stop_running(message: Message, state: FSMContext) -> None:
    run = active_runs.get(message.chat.id)
    if run is not None:
        run.cancel()
        await message.answer("⏹ Останавливаю…", reply_markup=menu_keyboard())
    else:
        await state.clear()
        await message.answer("Поиск не запущен.", reply_markup=menu_keyboard())


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    if not allowed(message.from_user.id if message.from_user else None):
        await message.answer("⛔ Доступ к этому боту ограничен.")
        return
    await state.clear()
    # Нижнюю клавиатуру можно прикрепить только к отправляемому сообщению.
    await media.send(message, WELCOME, menu_keyboard())


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await media.send(message, HELP)


@router.message(Command("search"))
async def cmd_search(message: Message, state: FSMContext) -> None:
    await start_search(message, state)


@router.message(Command("settings"))
async def cmd_settings(message: Message, state: FSMContext) -> None:
    await show_settings(message, state, new=True)


@router.message(Command("profile"))
async def cmd_profile(message: Message) -> None:
    await show_profile(message)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await stop_running(message, state)


@router.message(F.text.in_(MENU))
async def on_menu_button(message: Message, state: FSMContext) -> None:
    """Нажатие кнопки нижней клавиатуры."""
    command = MENU[message.text]
    if command == "search":
        await start_search(message, state)
    elif command == "profile":
        await show_profile(message)
    elif command == "settings":
        await show_settings(message, state, new=True)
    elif command == "stop":
        await stop_running(message, state)
    else:
        await media.send(message, HELP)


@router.callback_query(F.data.startswith("plat:"))
async def on_platform(callback: CallbackQuery, state: FSMContext) -> None:
    key = callback.data.split(":", 1)[1]
    if key not in titles():
        await callback.answer("Эта площадка ещё не подключена", show_alert=True)
        return
    filters = await get_state(state)
    filters.platform = key
    await save_state(state, filters)
    await show_mode(callback.message, state)
    await callback.answer()


@router.callback_query(F.data.startswith("mode:"))
async def on_mode(callback: CallbackQuery, state: FSMContext) -> None:
    mode = callback.data.split(":", 1)[1]
    if mode == "back":
        await media.update(
            callback.message, "🧭 Выберите площадку:", platforms_keyboard()
        )
    elif mode == "new":
        # Первый шаг зависит от площадки: у OfferUp это город, у Equirodi —
        # страна. Жёстко подставлять имя шага нельзя.
        await show_step(callback.message, state, (await get_state(state)).steps[0])
    else:
        await show_presets(callback.message, state)
    await callback.answer()


# -- шаг: область поиска -----------------------------------------------------


@router.callback_query(F.data.startswith("citypage:"))
async def on_city_page(callback: CallbackQuery, state: FSMContext) -> None:
    raw = callback.data.split(":", 1)[1]
    if raw == "noop":
        await callback.answer()
        return
    filters = await get_state(state)
    scope = await current_scope(state)
    await callback.message.edit_reply_markup(
        reply_markup=keyboard_for("city", filters, scope, int(raw))
    )
    await callback.answer()


@router.callback_query(F.data.startswith("city:"))
async def on_city(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    data = await state.get_data()

    filters = await get_state(state)
    if value == "done":
        scope = await current_scope(state)
        if data.get("scope_from") == "settings":
            await state.update_data(scope_from=None)
            await show_settings(callback.message, state)
        else:
            await advance(callback.message, state, "city")
        await callback.answer(scope_title(scope, filters.platform))
        return

    await state.update_data(zip=value)
    try:
        await callback.message.edit_reply_markup(
            reply_markup=keyboard_for(
                "city", filters, value, scope_page(value, filters.platform)
            )
        )
    except TelegramBadRequest:
        pass
    await callback.answer(scope_title(value, filters.platform))


@router.callback_query(F.data == "nav:back")
async def on_back(callback: CallbackQuery, state: FSMContext) -> None:
    """Шаг назад: к предыдущему вопросу, а с первого — к выбору режима."""
    data = await state.get_data()
    step = data.get("step")
    steps = (await get_state(state)).steps

    if step in (None, "summary"):
        await show_step(callback.message, state, steps[-1])
    elif step == steps[0] or step not in steps:
        await show_mode(callback.message, state)
    else:
        await show_step(callback.message, state, steps[steps.index(step) - 1])
    await callback.answer()


# -- остальные шаги мастера --------------------------------------------------


@router.callback_query(F.data.startswith("cat:"))
async def on_category(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    filters = await get_state(state)

    if value == "done":
        if not filters.categories:
            await callback.answer("Выберите хотя бы одну категорию", show_alert=True)
            return
        await save_state(state, filters)
        await advance(callback.message, state, "categories")
        await callback.answer()
        return

    if value == "all":
        filters.select_all_categories()
    else:
        filters.toggle_category(value)

    await save_state(state, filters)
    try:
        await callback.message.edit_reply_markup(
            reply_markup=keyboard_for("categories", filters)
        )
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith("sales:"))
async def on_sales(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    if value == "custom":
        await ask_custom(callback, state, "sales")
        return
    filters = await get_state(state)
    filters.sales = "" if value == "none" else value
    await save_state(state, filters)
    await advance(callback.message, state, "sales")
    await callback.answer()


@router.callback_query(F.data.startswith("ship:"))
async def on_shipping(callback: CallbackQuery, state: FSMContext) -> None:
    filters = await get_state(state)
    filters.shipping_only = callback.data.endswith("yes")
    await save_state(state, filters)
    await advance(callback.message, state, "shipping")
    await callback.answer()


@router.callback_query(F.data.startswith("onl:"))
async def on_online(callback: CallbackQuery, state: FSMContext) -> None:
    filters = await get_state(state)
    filters.online_only = callback.data.endswith("yes")
    await save_state(state, filters)
    await advance(callback.message, state, "online")
    await callback.answer()


@router.callback_query(F.data.startswith("cntpage:"))
async def on_country_page(callback: CallbackQuery, state: FSMContext) -> None:
    """Листание списка стран: перерисовываем только клавиатуру."""
    raw = callback.data.split(":", 1)[1]
    if raw == "noop":
        await callback.answer()
        return
    filters = await get_state(state)
    await state.update_data(country_page=int(raw))
    try:
        await callback.message.edit_reply_markup(
            reply_markup=keyboard_for("country", filters, page=int(raw))
        )
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith("cnt:"))
async def on_country(callback: CallbackQuery, state: FSMContext) -> None:
    """Отметка страны, «смотреть везде» и подтверждение выбора."""
    value = callback.data.split(":", 1)[1]
    filters = await get_state(state)
    data = await state.get_data()
    page = int(data.get("country_page") or 0)

    if value == "done":
        await save_state(state, filters)
        await advance(callback.message, state, "country")
        await callback.answer()
        return

    if value == "none":
        filters.select_all_countries()
    else:
        filters.toggle_country(value)
    await save_state(state, filters)

    # Выбор страны сам по себе шаг не завершает — как и на экране категорий,
    # дальше только по явному подтверждению.
    try:
        await callback.message.edit_reply_markup(
            reply_markup=keyboard_for("country", filters, page=page)
        )
    except TelegramBadRequest:
        pass
    await callback.answer(
        "Смотрим везде" if not filters.countries
        else f"Выбрано стран: {len(filters.countries)}"
    )


@router.callback_query(F.data.startswith("stype:"))
async def on_seller_type(callback: CallbackQuery, state: FSMContext) -> None:
    filters = await get_state(state)
    filters.only_private = callback.data.endswith("private")
    await save_state(state, filters)
    await advance(callback.message, state, "seller_type")
    await callback.answer()


@router.callback_query(F.data.startswith("reg:"))
async def on_registered(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    filters = await get_state(state)
    filters.registered_year = None if value == "none" else int(value)
    await save_state(state, filters)
    await advance(callback.message, state, "registered")
    await callback.answer()


@router.callback_query(F.data.startswith("lst:"))
async def on_listings(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    if value == "custom":
        await ask_custom(callback, state, "listings")
        return
    filters = await get_state(state)
    filters.max_active_listings = None if value == "none" else int(value)
    await save_state(state, filters)
    await advance(callback.message, state, "listings")
    await callback.answer()


@router.callback_query(F.data.startswith("pub:"))
async def on_published(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    if value == "custom":
        await ask_custom(callback, state, "published")
        return
    filters = await get_state(state)
    filters.published_from = None if value == "none" else value
    await save_state(state, filters)
    await advance(callback.message, state, "published")
    await callback.answer()


@router.callback_query(F.data.startswith("rev:"))
async def on_reviews(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    if value == "custom":
        await ask_custom(callback, state, "reviews")
        return
    filters = await get_state(state)
    filters.max_reviews = None if value == "none" else int(value)
    await save_state(state, filters)
    await advance(callback.message, state, "reviews")
    await callback.answer()


@router.callback_query(F.data.startswith("lim:"))
async def on_limit(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    filters = await get_state(state)
    if value == "fresh":
        filters.newest_first = True
    else:
        filters.newest_first = False
        filters.limit = int(value)
    await save_state(state, filters)
    await advance(callback.message, state, "limit")
    await callback.answer()


# -- ручной ввод -------------------------------------------------------------


async def ask_custom(callback: CallbackQuery, state: FSMContext, step: str) -> None:
    await state.update_data(step=step, typing=step)
    await state.set_state(Wizard.typing)
    await media.update(callback.message, CUSTOM_PROMPTS[step])
    await callback.answer()


@router.message(Wizard.typing)
async def on_typed(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    step = data.get("typing")
    text = (message.text or "").strip()

    if step == "preset":
        await save_preset(message, state, text)
        return

    filters = await get_state(state)
    try:
        if step == "query":
            phrase = " ".join(text.split())
            if not phrase:
                raise ValueError("фраза не может быть пустой")
            if len(phrase) > MAX_QUERY_LENGTH:
                raise ValueError(f"не длиннее {MAX_QUERY_LENGTH} символов")
            filters.query = phrase
        elif step == "sales":
            parse_range(text)  # проверяем формат, храним как ввёл пользователь
            filters.sales = text
        elif step == "listings":
            # Потолок зависит от площадки: OfferUp считает объявления
            # страницами по 12, equirodi отдаёт готовое число без потолка.
            filters.max_active_listings = parse_positive_int(
                text, max_listings_limit(filters.platform)
            )
        elif step == "published":
            filters.published_from = parse_user_date(text)
        elif step == "reviews":
            filters.max_reviews = parse_positive_int(text)
        else:
            await media.send(message, "Не понял, к какому шагу это относится.")
            return
    except (FilterError, ValueError) as exc:
        await media.send(message, f"⚠️ {exc}\nПопробуйте ещё раз:")
        return

    await save_state(state, filters)
    await advance(message, state, step)


# -- пресеты -----------------------------------------------------------------


async def save_preset(message: Message, state: FSMContext, name: str) -> None:
    """Сохранить текущие фильтры под введённым именем."""
    clean = name.strip()[:MAX_PRESET_NAME]
    if not clean:
        await media.send(message, "⚠️ Имя не может быть пустым. Введите ещё раз:")
        return

    chat_id = message.chat.id
    filters = await get_state(state)
    scope = await current_scope(state)
    existing = await store.list_presets(chat_id)
    if len(existing) >= MAX_PRESETS and all(p["name"] != clean for p in existing):
        await media.send(
            message,
            f"⚠️ Уже сохранено {MAX_PRESETS} пресетов — предел. "
            "Удалите лишние в «📂 Загрузить пресет» при запуске поиска.",
        )
        return
    await store.save_preset(chat_id, clean, filters.to_dict(), scope)

    await state.set_state(Wizard.choosing)
    await state.update_data(typing=None, step="summary")
    await media.send(
        message,
        f"💾 Пресет «{clean}» сохранён.\n\n"
        f"{filters.render(scope_title(scope, filters.platform))}",
        confirm_keyboard(),
    )


@router.callback_query(F.data == "pre:skip")
async def on_skip_preset(callback: CallbackQuery, state: FSMContext) -> None:
    """Пресет не нужен — сразу к экрану запуска."""
    await state.set_state(Wizard.choosing)
    await state.update_data(typing=None)
    await show_summary(callback.message, state)
    await callback.answer()


@router.callback_query(F.data.startswith("pre:"))
async def on_preset(callback: CallbackQuery, state: FSMContext) -> None:
    _, action, raw = callback.data.split(":", 2)
    chat_id = callback.message.chat.id
    presets = await store.list_presets(chat_id)
    index = int(raw)
    if index >= len(presets):
        await callback.answer("Пресет уже удалён", show_alert=True)
        await show_presets(callback.message, state)
        return
    preset = presets[index]

    if action == "del":
        await store.delete_preset(chat_id, preset["name"])
        await callback.answer(f"Удалён: {preset['name']}")
        await show_presets(callback.message, state)
        return

    # Загрузка: подставляем фильтры и область, сразу показываем сводку.
    await state.update_data(filters=preset["filters"], zip=preset["scope"])
    await state.set_state(Wizard.choosing)
    await show_summary(callback.message, state)
    await callback.answer(f"Загружен: {preset['name']}")


async def show_presets(message: Message, fsm: FSMContext) -> None:
    presets = await store.list_presets(message.chat.id)
    if not presets:
        text = (
            "📂 Пресетов пока нет.\n\n"
            "Пройдите мастер и нажмите «💾 Сохранить пресет» на последнем экране."
        )
    else:
        lines = [f"📂 Сохранённые пресеты ({len(presets)}):", ""]
        for preset in presets:
            state = FilterState.from_dict(preset["filters"])
            lines.append(
                f"• <b>{preset['name']}</b> — продажи {state.sales or 'любые'}, "
                f"{scope_title(preset['scope'], state.platform)}"
            )
        text = "\n".join(lines)
    await media.update(message, text, presets_keyboard(presets, "mode:back"))


# -- настройки ---------------------------------------------------------------


@router.callback_query(F.data.startswith("set:"))
async def on_settings(callback: CallbackQuery, state: FSMContext) -> None:
    action = callback.data.split(":", 1)[1]
    chat_id = callback.message.chat.id

    if action == "open":
        await show_settings(callback.message, state)
    elif action == "close":
        await media.update(callback.message, "Готово. «🔍 Новый поиск» — начать поиск.")
    elif action == "scope":
        await state.update_data(scope_from="settings")
        scope = await current_scope(state)
        filters = await get_state(state)
        await media.update(
            callback.message,
            f"🌎 Где искать?\n\nСейчас выбрано: {scope_title(scope, filters.platform)}",
            keyboard_for("city", filters, scope, scope_page(scope, filters.platform)),
        )
    elif action == "repeat":
        await media.update(
            callback.message,
            "🔁 Через сколько уже показанное объявление можно прислать снова:",
            repeat_keyboard(chat_repeat_raw(chat_id)),
        )
    elif action == "forget":
        removed = await store.forget_shown(chat_id)
        await callback.answer(f"Забыто объявлений: {removed}", show_alert=True)
        await show_settings(callback.message, state)
        return
    await callback.answer()


@router.callback_query(F.data.startswith("rep:"))
async def on_repeat(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    await store.set_chat_setting(callback.message.chat.id, "repeat_hours", value)
    await show_settings(callback.message, state)
    await callback.answer()


# -- запуск поиска -----------------------------------------------------------


@router.callback_query(F.data == "go:edit")
async def on_edit(callback: CallbackQuery, state: FSMContext) -> None:
    """«Изменить фильтры» — вернуться к первому шагу этой площадки."""
    await show_step(callback.message, state, (await get_state(state)).steps[0])
    await callback.answer()


@router.callback_query(F.data == "go:run")
async def on_run(callback: CallbackQuery, state: FSMContext) -> None:
    chat_id = callback.message.chat.id
    if chat_id in active_runs:
        await callback.answer("Поиск уже идёт", show_alert=True)
        return

    filters = await get_state(state)
    if not filters.crawl_targets:
        # У площадки с поиском по словам обходить нечего без фразы,
        # у остальных — без категорий.
        missing = (
            "Введите поисковую фразу"
            if "query" in filters.steps
            else "Не выбрана ни одна категория"
        )
        await callback.answer(missing, show_alert=True)
        return

    await callback.answer()
    await state.set_state(None)
    scope = await current_scope(state)
    settings = SearchSettings(
        locations=scope_locations(scope, filters.platform),
        database_url=config.database_url if config else None,
        db_path=db_path(),
        delay=config.delay if config else 0.25,
        workers=config.workers if config else 4,
        max_pages=config.max_pages if config else 20,
        cache_hours=config.cache_hours if config else 6.0,
        max_checked=config.max_checked if config else 800,
        platform=filters.platform,
    )

    # Что уже присылали этому чату — пропустим, чтобы выдача не повторялась.
    repeat_after = await chat_repeat_hours(chat_id)
    if repeat_after != 0:
        settings.exclude_ids = await store.shown_recently(chat_id, repeat_after)

    tz = bot_tz()
    # Пока идёт обход — только значок лупы, без картинки и счётчиков.
    # Внизу на это время остаётся единственная кнопка остановки.
    status = await media.send_search_mark(callback.message, searching_keyboard())

    run = SearchRun(filters, settings)
    active_runs[chat_id] = run

    found = 0
    collected: list[tuple[Listing, int]] = []
    try:
        async for item in run.stream():
            if isinstance(item, SearchProgress):
                continue  # прогресс наружу не показываем — только значок поиска
            found += 1
            views = await store.bump_views(item.listing_id)
            collected.append((item, views))
            await send_listing(callback.message, item, views, tz)
            await store.mark_shown(chat_id, item.listing_id)
            await asyncio.sleep(SEND_INTERVAL)
    except Exception as exc:  # noqa: BLE001 — показываем причину пользователю
        log.exception("ошибка поиска")
        await media.send(callback.message, f"⚠️ Поиск прервался: {exc}")
    finally:
        active_runs.pop(chat_id, None)

    head = "⏹ Остановлено" if run.cancelled else "✅ Готово"
    summary = f"{head}. Найдено: <b>{found}</b> из {run.checked} проверенных"
    if run.cities_visited > 1:
        summary += f"\nГородов пройдено: {run.cities_visited}"
    if run.skipped_seen:
        summary += f"\nПропущено как уже показанное: {run.skipped_seen}"
    if run.budget_spent:
        summary += (
            f"\n\n⏳ Достигнут потолок в {settings.max_checked} проверок за поиск — "
            "обход остановлен, чтобы не идти часами."
        )
    challenged = getattr(run.stats, "challenged", 0) if run.stats else 0
    if challenged:
        # Это не сбой бота: площадка отказалась отдавать данные роботу
        # и требует пройти проверку в браузере. Молчать нельзя — иначе
        # пустая выдача выглядит как поломка.
        summary += (
            f"\n\n🛑 Площадка потребовала проверку в браузере ({challenged} раз). "
            "Часть данных получить не удалось — попробуйте позже."
        )
    if found == 0 and not challenged:
        summary += "\n\nНичего не подошло под фильтры. Смягчите условия."

    # Значок поиска убираем, итог шлём вместе с обычной клавиатурой.
    try:
        await status.delete()
    except TelegramAPIError:
        pass
    await media.send(callback.message, summary, menu_keyboard())

    if collected:
        await send_exports(callback.message, collected, tz)


async def send_exports(
    message: Message, items: list[tuple[Listing, int]], tz: float
) -> None:
    """Отправить выгрузку: JSON, список ссылок и предполагаемые почты."""
    with tempfile.TemporaryDirectory(prefix="offerup_") as tmp:
        try:
            paths = exports.build_files(items, Path(tmp), tz)
            # Подпись у альбома берётся с первого файла, а объекты InputMedia
            # неизменяемы — поэтому задаём её сразу при создании.
            # Подпись показывается под своим файлом, поэтому вешаем её на
            # ads_links.txt: предупреждение окажется прямо перед mails.txt.
            header = f"📦 Выгрузка по {len(items)} объявлениям"
            captions = {0: header, 1: exports.MAILS_WARNING}
            documents = [
                InputMediaDocument(
                    media=FSInputFile(path, filename=path.name),
                    caption=captions.get(index),
                )
                for index, path in enumerate(paths)
            ]
            await _with_retry(message.answer_media_group, media=documents)
        except TelegramAPIError as exc:
            log.warning("выгрузка не отправилась: %s", exc)
            await media.send(message, f"⚠️ Не удалось отправить файлы: {exc}")


async def send_listing(
    message: Message, listing: Listing, views: int = 0, tz: float = 0.0
) -> None:
    """Отправить карточку: фото объявления с подписью, при неудаче — текст."""
    caption = render_card(listing, views, tz)

    if listing.photo_url:
        try:
            await _with_retry(
                message.answer_photo, photo=listing.photo_url, caption=caption
            )
            return
        except TelegramBadRequest as exc:
            if _is_markup_error(exc):
                # Клиент не принял вложенные теги — тот же текст без них.
                caption = render_card(listing, views, tz, plain_quote=True)
                try:
                    await _with_retry(
                        message.answer_photo, photo=listing.photo_url, caption=caption
                    )
                    return
                except TelegramAPIError:
                    pass
            log.debug("фото %s не отправилось: %s", listing.photo_url, exc)
        except TelegramAPIError as exc:
            # Телеграм иногда не может забрать картинку по ссылке — не теряем находку.
            log.debug("фото %s не отправилось: %s", listing.photo_url, exc)

    try:
        await _with_retry(message.answer, caption, disable_web_page_preview=True)
    except TelegramBadRequest as exc:
        if not _is_markup_error(exc):
            raise
        await _with_retry(
            message.answer,
            render_card(listing, views, tz, plain_quote=True),
            disable_web_page_preview=True,
        )


def _is_markup_error(exc: Exception) -> bool:
    """Ошибка разбора HTML-разметки, а не что-то другое."""
    text = str(exc).lower()
    return "entit" in text or "parse" in text or "tag" in text


async def _with_retry(send, *args, attempts: int = 3, **kwargs):
    """Отправить сообщение, уважая ответ Telegram «слишком часто»."""
    for attempt in range(attempts):
        try:
            return await send(*args, **kwargs)
        except TelegramRetryAfter as exc:
            if attempt == attempts - 1:
                raise
            await asyncio.sleep(exc.retry_after + 0.5)
    return None


def setup(bot_config: BotConfig, user_store: Store) -> Router:
    """Передать конфиг и хранилище обработчикам, вернуть роутер."""
    global config, store
    config = bot_config
    store = user_store
    return router


__all__ = ["router", "setup", "Wizard", "STOP_BUTTON"]
