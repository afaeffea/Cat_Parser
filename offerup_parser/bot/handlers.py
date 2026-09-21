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
from ..locations import find_location, load_cities
from ..models import Listing, SearchLocation
from ..storage import Database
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
    preset_name_keyboard,
    presets_keyboard,
    repeat_keyboard,
    searching_keyboard,
    settings_keyboard,
    timezone_keyboard,
)
from .search import SearchProgress, SearchRun, SearchSettings
from .state import (
    MAX_LISTINGS_LIMIT,
    STEPS,
    FilterState,
    parse_positive_int,
    parse_user_date,
)

log = logging.getLogger(__name__)

router = Router()

# Заполняется при сборке приложения.
config: BotConfig | None = None

# Активные поиски: chat_id -> SearchRun. Нужны, чтобы кнопка остановки работала.
active_runs: dict[int, SearchRun] = {}

# Пауза между карточками: Telegram ограничивает частоту сообщений в один чат.
SEND_INTERVAL = 0.4

MAX_PRESETS = 12
MAX_PRESET_NAME = 40

# Шаг «Доставка» остаётся в мастере, но реально не сужает выдачу: параметры
# delivery_param и is_shippable_only запрещены в robots.txt, а без них лента
# отдаёт только самовывоз. Молча делать вид, что фильтр работает, нельзя —
# пользователь начнёт писать продавцам, которые ничего не отправляют.
SHIPPING_NOTE = (
    "ℹ️ Объявления с доставкой OfferUp закрывает от обхода "
    "(robots.txt: delivery_param, is_shippable_only). Поиск пойдёт без "
    "этого фильтра — в выдаче будут и товары с самовывозом."
)


class Wizard(StatesGroup):
    """Состояния мастера: выбор кнопками и ручной ввод."""

    choosing = State()
    typing = State()


WELCOME = (
    "👋 Это парсер объявлений <b>OfferUp</b>.\n\n"
    "Он проходит по выбранным категориям и оставляет только те объявления, "
    "чей продавец подходит под ваши условия: число продаж, отзывов, "
    "активных объявлений и дата регистрации.\n\n"
    "Нажмите «🔍 Новый поиск» внизу — мастер проведёт по шагам."
)

HELP = (
    "ℹ️ <b>Как это работает</b>\n\n"
    "«🔍 Новый поиск» — мастер из девяти шагов: сначала область поиска, "
    "затем фильтры. В конце можно сохранить набор фильтров как пресет "
    "и запускать его потом одним нажатием.\n\n"
    "<b>Про фильтры</b>\n"
    "• <b>Продажи</b> — счётчик <code>itemsSold</code> из профиля продавца.\n"
    f"• <b>Кол-во объявлений</b> — активные объявления продавца, точно до {MAX_LISTINGS_LIMIT}: "
    "сайт отдаёт их страницами по 12.\n"
    "• <b>Регистрация</b> — не раньше 1 января выбранного года.\n\n"
    "«⚙️ Настройки» — область поиска, часовой пояс, повторы и пресеты."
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


def scope_locations(scope: str) -> list[SearchLocation]:
    if scope == ALL_CITIES:
        return load_cities()
    return [find_location(scope)]


def scope_title(scope: str) -> str:
    if scope == ALL_CITIES:
        return f"🇺🇸 Вся США ({len(load_cities())} городов)"
    location = find_location(scope)
    return f"{location.city}, {location.state}"


def scope_page(scope: str) -> int:
    """Страница списка городов, на которой находится выбранный город."""
    if scope == ALL_CITIES:
        return 0
    for index, location in enumerate(load_cities()):
        if location.zip_code == scope:
            return index // CITIES_PER_PAGE
    return 0


# -- настройки чата (перекрывают .env) ---------------------------------------


def chat_tz(chat_id: int) -> float:
    with Database(db_path()) as database:
        saved = database.get_chat_settings(chat_id).get("tz_offset")
    if saved is not None:
        return float(saved)
    return config.tz_offset_hours if config else 0.0


def chat_repeat_raw(chat_id: int) -> str:
    """Сырое значение настройки повторов: «0», «24», «never»."""
    with Database(db_path()) as database:
        saved = database.get_chat_settings(chat_id).get("repeat_hours")
    if saved is not None:
        return str(saved)
    hours = config.repeat_after_hours if config else 24.0
    return "never" if hours is None else f"{hours:g}"


def chat_repeat_hours(chat_id: int) -> float | None:
    raw = chat_repeat_raw(chat_id)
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
    await fsm.update_data(step=step)
    await fsm.set_state(Wizard.choosing)

    markup = keyboard_for(step, state, scope, scope_page(scope))
    # Над вопросом показываем уже сделанный выбор — видно, что нажал до этого.
    done = state.progress(step, scope_title(scope))
    text = f"{done}\n\n{STEP_PROMPTS[step]}" if done else STEP_PROMPTS[step]
    if step == "city":
        text += f"\n\nСейчас выбрано: {scope_title(scope)}"

    if new:
        await media.send(message, text, markup)
    else:
        await media.update(message, text, markup)


async def advance(message: Message, fsm: FSMContext, step: str) -> None:
    """Перейти к следующему шагу или показать подтверждение."""
    index = STEPS.index(step)
    if index + 1 < len(STEPS):
        await show_step(message, fsm, STEPS[index + 1])
    else:
        await show_summary(message, fsm)


async def show_summary(message: Message, fsm: FSMContext) -> None:
    state = await get_state(fsm)
    scope = await current_scope(fsm)
    await fsm.update_data(step="summary")
    text = state.render(scope_title(scope))
    if state.shipping_only:
        text += f"\n\n{SHIPPING_NOTE}"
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
    with Database(db_path()) as database:
        presets = len(database.list_presets(message.chat.id))
    await media.update(
        message, "🛒 <b>OfferUp</b>\n\nКак ищем?", mode_keyboard(presets)
    )


async def show_profile(message: Message) -> None:
    """Баланс, бонусы и подписка. Значения нулевые, пока нет оплат."""
    user_id = message.from_user.id if message.from_user else message.chat.id
    with Database(db_path()) as database:
        user = database.get_user(user_id)
    await media.send(message, profile_screen.render(user), image="profile")


async def show_settings(message: Message, fsm: FSMContext, new: bool = False) -> None:
    chat_id = message.chat.id
    scope = await current_scope(fsm)
    with Database(db_path()) as database:
        presets = len(database.list_presets(chat_id))
    markup = settings_keyboard(
        scope_title(scope), chat_tz(chat_id), repeat_label(chat_repeat_raw(chat_id)), presets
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
    platform = callback.data.split(":", 1)[1]
    if platform != "offerup":
        await callback.answer("Эта площадка ещё не подключена", show_alert=True)
        return
    await state.update_data(platform=platform)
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
        await show_step(callback.message, state, "city")
    else:
        await state.update_data(presets_from="search")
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

    if value == "done":
        scope = await current_scope(state)
        if data.get("scope_from") == "settings":
            await state.update_data(scope_from=None)
            await show_settings(callback.message, state)
        else:
            await advance(callback.message, state, "city")
        await callback.answer(scope_title(scope))
        return

    await state.update_data(zip=value)
    filters = await get_state(state)
    try:
        await callback.message.edit_reply_markup(
            reply_markup=keyboard_for("city", filters, value, scope_page(value))
        )
    except TelegramBadRequest:
        pass
    await callback.answer(scope_title(value))


@router.callback_query(F.data == "nav:back")
async def on_back(callback: CallbackQuery, state: FSMContext) -> None:
    """Шаг назад: к предыдущему вопросу, а с первого — к выбору режима."""
    data = await state.get_data()
    step = data.get("step")

    if step in (None, "summary"):
        await show_step(callback.message, state, STEPS[-1])
    elif step == STEPS[0]:
        await show_mode(callback.message, state)
    else:
        await show_step(callback.message, state, STEPS[STEPS.index(step) - 1])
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
    if filters.shipping_only:
        await callback.answer(SHIPPING_NOTE, show_alert=True)
    else:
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
    await show_summary(callback.message, state)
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
        if step == "sales":
            parse_range(text)  # проверяем формат, храним как ввёл пользователь
            filters.sales = text
        elif step == "listings":
            filters.max_active_listings = parse_positive_int(text, MAX_LISTINGS_LIMIT)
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
    with Database(db_path()) as database:
        existing = database.list_presets(chat_id)
        if len(existing) >= MAX_PRESETS and all(p["name"] != clean for p in existing):
            await media.send(
                message,
                f"⚠️ Уже сохранено {MAX_PRESETS} пресетов — предел. "
                "Удалите лишние в «⚙️ Настройки → 📂 Пресеты».",
            )
            return
        database.save_preset(chat_id, clean, filters.to_dict(), scope)

    await state.set_state(Wizard.choosing)
    await state.update_data(typing=None)
    await media.send(
        message,
        f"💾 Пресет «{clean}» сохранён.\n\n{filters.render()}\n\n"
        f"🌎 Область поиска: {scope_title(scope)}",
        confirm_keyboard(),
    )


@router.callback_query(F.data == "go:save")
async def on_save_preset(callback: CallbackQuery, state: FSMContext) -> None:
    filters = await get_state(state)
    scope = await current_scope(state)
    await state.update_data(typing="preset")
    await state.set_state(Wizard.typing)
    # Фильтры остаются перед глазами — видно, что именно сохраняешь.
    await media.update(
        callback.message,
        f"{filters.render(scope_title(scope))}\n\n💾 Введите название пресета:",
        preset_name_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "pre:skip")
async def on_skip_preset(callback: CallbackQuery, state: FSMContext) -> None:
    """Передумал сохранять — возвращаемся к экрану запуска."""
    await state.set_state(Wizard.choosing)
    await state.update_data(typing=None)
    await show_summary(callback.message, state)
    await callback.answer("Не сохраняем")


@router.callback_query(F.data.startswith("pre:"))
async def on_preset(callback: CallbackQuery, state: FSMContext) -> None:
    _, action, raw = callback.data.split(":", 2)
    chat_id = callback.message.chat.id
    with Database(db_path()) as database:
        presets = database.list_presets(chat_id)
        index = int(raw)
        if index >= len(presets):
            await callback.answer("Пресет уже удалён", show_alert=True)
            await show_presets(callback.message, state)
            return
        preset = presets[index]

        if action == "del":
            database.delete_preset(chat_id, preset["name"])
            await callback.answer(f"Удалён: {preset['name']}")
            await show_presets(callback.message, state)
            return

    # Загрузка: подставляем фильтры и область, сразу показываем сводку.
    await state.update_data(filters=preset["filters"], zip=preset["scope"])
    await state.set_state(Wizard.choosing)
    await show_summary(callback.message, state)
    await callback.answer(f"Загружен: {preset['name']}")


async def show_presets(message: Message, fsm: FSMContext) -> None:
    with Database(db_path()) as database:
        presets = database.list_presets(message.chat.id)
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
                f"{scope_title(preset['scope'])}"
            )
        text = "\n".join(lines)
    data = await fsm.get_data()
    back = "mode:back" if data.get("presets_from") == "search" else "set:open"
    await media.update(message, text, presets_keyboard(presets, back))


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
        await media.update(
            callback.message,
            f"🌎 Где искать?\n\nСейчас выбрано: {scope_title(scope)}",
            keyboard_for("city", await get_state(state), scope, scope_page(scope)),
        )
    elif action == "tz":
        await media.update(
            callback.message,
            "🕒 Часовой пояс для дат в карточках:",
            timezone_keyboard(chat_tz(chat_id)),
        )
    elif action == "repeat":
        await media.update(
            callback.message,
            "🔁 Через сколько уже показанное объявление можно прислать снова:",
            repeat_keyboard(chat_repeat_raw(chat_id)),
        )
    elif action == "presets":
        await state.update_data(presets_from="settings")
        await show_presets(callback.message, state)
    elif action == "forget":
        with Database(db_path()) as database:
            removed = database.forget_shown(chat_id)
        await callback.answer(f"Забыто объявлений: {removed}", show_alert=True)
        await show_settings(callback.message, state)
        return
    await callback.answer()


@router.callback_query(F.data.startswith("tz:"))
async def on_timezone(callback: CallbackQuery, state: FSMContext) -> None:
    offset = float(callback.data.split(":", 1)[1])
    with Database(db_path()) as database:
        database.set_chat_setting(callback.message.chat.id, "tz_offset", offset)
    await show_settings(callback.message, state)
    await callback.answer()


@router.callback_query(F.data.startswith("rep:"))
async def on_repeat(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    with Database(db_path()) as database:
        database.set_chat_setting(callback.message.chat.id, "repeat_hours", value)
    await show_settings(callback.message, state)
    await callback.answer()


# -- запуск поиска -----------------------------------------------------------


@router.callback_query(F.data == "go:edit")
async def on_edit(callback: CallbackQuery, state: FSMContext) -> None:
    await show_step(callback.message, state, "city")
    await callback.answer()


@router.callback_query(F.data == "go:cancel")
async def on_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await media.update(callback.message, "Отменено. «🔍 Новый поиск» — начать заново.")
    await callback.answer()


@router.callback_query(F.data == "go:run")
async def on_run(callback: CallbackQuery, state: FSMContext) -> None:
    chat_id = callback.message.chat.id
    if chat_id in active_runs:
        await callback.answer("Поиск уже идёт", show_alert=True)
        return

    filters = await get_state(state)
    if not filters.categories:
        await callback.answer("Не выбрана ни одна категория", show_alert=True)
        return

    await callback.answer()
    await state.set_state(None)
    scope = await current_scope(state)
    settings = SearchSettings(
        locations=scope_locations(scope),
        db_path=db_path(),
        delay=config.delay if config else 0.25,
        workers=config.workers if config else 4,
        max_pages=config.max_pages if config else 20,
        cache_hours=config.cache_hours if config else 6.0,
        max_checked=config.max_checked if config else 800,
    )

    # Что уже присылали этому чату — пропустим, чтобы выдача не повторялась.
    repeat_after = chat_repeat_hours(chat_id)
    database = Database(settings.db_path)
    if repeat_after != 0:
        settings.exclude_ids = database.shown_recently(chat_id, repeat_after)

    tz = chat_tz(chat_id)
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
            views = database.bump_views(item.listing_id)
            collected.append((item, views))
            await send_listing(callback.message, item, views, tz)
            database.mark_shown(chat_id, item.listing_id)
            await asyncio.sleep(SEND_INTERVAL)
    except Exception as exc:  # noqa: BLE001 — показываем причину пользователю
        log.exception("ошибка поиска")
        await media.send(callback.message, f"⚠️ Поиск прервался: {exc}")
    finally:
        database.close()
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
    if found == 0:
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


def setup(bot_config: BotConfig) -> Router:
    """Передать конфиг обработчикам и вернуть роутер."""
    global config
    config = bot_config
    return router


__all__ = ["router", "setup", "Wizard", "STOP_BUTTON"]
