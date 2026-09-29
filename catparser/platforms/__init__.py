"""Реестр торговых площадок.

Добавить новую — значит написать класс по протоколу `Platform` и вписать его
сюда. Всё остальное (мастер фильтров, оркестратор обхода, выгрузка) уже
работает через протокол и правок не требует.
"""

from __future__ import annotations

from typing import Any

from ..models import SearchLocation
from .base import ListingParseError, Platform
from .equirodi.platform import Equirodi
from .fiverr.platform import Fiverr
from .laendleanzeiger.platform import Laendleanzeiger
from .offerup.platform import OfferUp

#: Ключ площадки -> класс. Порядок задаёт порядок кнопок в боте.
REGISTRY: dict[str, type[Platform]] = {
    OfferUp.key: OfferUp,
    Equirodi.key: Equirodi,
    Laendleanzeiger.key: Laendleanzeiger,
    Fiverr.key: Fiverr,
}


class UnknownPlatform(ValueError):
    """Запрошена площадка, которой нет в реестре."""


def create(key: str, **kwargs: Any) -> Platform:
    """Поднять площадку по ключу."""
    try:
        return REGISTRY[key](**kwargs)
    except KeyError:
        raise UnknownPlatform(
            f"площадка '{key}' не подключена. Доступные: {', '.join(REGISTRY)}"
        ) from None


def titles() -> dict[str, str]:
    """Ключ -> подпись кнопки, для экрана выбора площадки в боте."""
    return {key: cls.title for key, cls in REGISTRY.items()}


def default_key() -> str:
    return next(iter(REGISTRY))


def listing_url(key: str, listing_id: str) -> str:
    """Адрес объявления на нужной площадке — для карточек и выгрузок."""
    platform = REGISTRY.get(key)
    return platform.listing_url(listing_id) if platform else ""


def seller_url(key: str, seller_id: str) -> str:
    """Адрес профиля продавца; пусто, если площадка его не показывает."""
    platform = REGISTRY.get(key)
    return platform.seller_url(seller_id) if platform else ""


def locations(key: str) -> list[SearchLocation]:
    """Точки поиска площадки — без создания сетевого клиента."""
    platform = REGISTRY.get(key)
    return platform.locations() if platform else []


def find_location(key: str, query: str) -> SearchLocation:
    """Точка поиска по ZIP-коду или названию, в терминах площадки."""
    platform = REGISTRY[key]
    return platform.find_location(query)


def currency(key: str) -> str:
    """Символ валюты площадки."""
    platform = REGISTRY.get(key)
    return platform.currency if platform else "$"


def countries(key: str) -> dict[str, str]:
    """Страны площадки для шага «страна»."""
    platform = REGISTRY.get(key)
    return platform.countries if platform else {}


def supported_filters(key: str) -> frozenset[str]:
    """Шаги мастера, которые поддерживает площадка."""
    platform = REGISTRY.get(key)
    return platform.supported_filters if platform else frozenset()


__all__ = [
    "ListingParseError",
    "Platform",
    "REGISTRY",
    "UnknownPlatform",
    "create",
    "titles",
    "default_key",
    "listing_url",
    "seller_url",
    "supported_filters",
    "currency",
    "countries",
    "locations",
    "find_location",
]
