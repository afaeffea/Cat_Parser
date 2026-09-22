"""Реестр торговых площадок.

Добавить новую — значит написать класс по протоколу `Platform` и вписать его
сюда. Всё остальное (мастер фильтров, оркестратор обхода, выгрузка) уже
работает через протокол и правок не требует.
"""

from __future__ import annotations

from typing import Any

from .base import Platform
from .offerup.platform import OfferUp

#: Ключ площадки -> класс.
REGISTRY: dict[str, type[Platform]] = {
    OfferUp.key: OfferUp,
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


__all__ = ["Platform", "REGISTRY", "UnknownPlatform", "create", "titles", "default_key"]
