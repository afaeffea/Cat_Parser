"""Русские подписи и эмодзи для интерфейса бота."""

from __future__ import annotations

from ..platforms.equirodi.categories import SECTIONS as EQUIRODI_SECTIONS
from ..platforms.laendleanzeiger.categories import CATEGORY_BUTTONS as LAENDLE_SECTIONS

# cid корневой категории OfferUp -> (эмодзи, русское название).
# Порядок совпадает с порядком кнопок в боте и с нумерацией категорий на сайте.
CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    "1": ("📱", "Электроника и медиа"),
    "2": ("🏡", "Дом и сад"),
    "3": ("👗", "Одежда, обувь и аксессуары"),
    "4": ("🍼", "Дети и малыши"),
    "5": ("🚗", "Транспорт"),
    "6": ("🧸", "Игрушки, игры и хобби"),
    "7": ("⚽", "Спорт и отдых"),
    "8": ("🎨", "Коллекции и искусство"),
    "9": ("🐾", "Зоотовары"),
    "10": ("💄", "Здоровье и красота"),
    "11": ("💍", "Свадьба"),
    "12": ("💼", "Бизнес-оборудование"),
    "13": ("🎫", "Билеты"),
    "14": ("📦", "Общее"),
}

CATEGORY_ORDER = list(CATEGORY_LABELS)

# Подписи разделов у каждой площадки свои. У equirodi они живут в самой
# площадке рядом со слагами — так список разделов остаётся в одном месте.
CATEGORIES_BY_PLATFORM: dict[str, dict[str, tuple[str, str]]] = {
    "offerup": CATEGORY_LABELS,
    "equirodi": EQUIRODI_SECTIONS,
    "laendleanzeiger": LAENDLE_SECTIONS,
}


def categories_for(platform: str) -> dict[str, tuple[str, str]]:
    """Категории площадки: идентификатор -> (эмодзи, название)."""
    return CATEGORIES_BY_PLATFORM.get(platform, CATEGORY_LABELS)


def category_order(platform: str) -> list[str]:
    """Порядок кнопок категорий на площадке."""
    return list(categories_for(platform))


def category_button(cid: str, selected: bool, platform: str = "offerup") -> str:
    """Подпись кнопки категории; выбранная помечается галочкой."""
    emoji, name = categories_for(platform).get(cid, ("", cid))
    return f"{'✅ ' if selected else ''}{emoji}{name}"


def category_line(cid: str, platform: str = "offerup") -> str:
    """Подпись категории для блока с фильтрами."""
    emoji, name = categories_for(platform).get(cid, ("", cid))
    return f"{emoji}{name}"


# Состояние товара на OfferUp -> человекочитаемая подпись (для карточек).
CONDITION_LABELS = {
    "New": "Новое",
    "Open box": "Вскрытая упаковка",
    "Reconditioned": "Восстановленное",
    "Used": "Б/у",
    "For parts": "На запчасти",
}

SHIPPING_YES = "🚛С доставкой"
SHIPPING_ANY = "🈚Без фильтра"
NO_FILTER = "🔴Без фильтра"
