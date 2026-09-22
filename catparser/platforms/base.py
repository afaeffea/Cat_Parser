"""Протокол площадки: всё, что оркестратору нужно знать о конкретном сайте.

Оркестратор (`scraper.py`) не знает ни про URL, ни про разметку, ни про то,
где сайт прячет данные о продавце. Он умеет только одно: ходить по кругу
«город × категория × страница», просить у площадки список объявлений и их
детали. Чтобы подключить новый сайт, достаточно реализовать этот класс.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from ..models import FeedTile, Listing, SearchLocation
from ..taxonomy import Taxonomy


class Platform(ABC):
    """Одна торговая площадка."""

    #: Короткий ключ, он же имя файла кэша категорий: "offerup".
    key: ClassVar[str]
    #: Подпись кнопки в боте: "🛒 OfferUp".
    title: ClassVar[str]
    #: Потолок страниц ленты, дальше сайт всё равно ничего не отдаёт.
    max_pages: ClassVar[int] = 50

    # -- жизненный цикл ------------------------------------------------------

    def __enter__(self) -> "Platform":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @abstractmethod
    def close(self) -> None:
        """Закрыть сетевые ресурсы."""

    @property
    @abstractmethod
    def stats(self) -> dict[str, int]:
        """Счётчики запросов для итогового отчёта."""

    # -- категории -----------------------------------------------------------

    @abstractmethod
    def taxonomy(self, force_refresh: bool = False) -> Taxonomy:
        """Дерево категорий площадки."""

    def resolve_category(self, taxonomy: Taxonomy, key: str):
        """Найти категорию по тому, что ввёл пользователь."""
        return taxonomy.get(key)

    # -- география -----------------------------------------------------------

    @abstractmethod
    def locations(self) -> list[SearchLocation]:
        """Все точки поиска, поддерживаемые площадкой."""

    @abstractmethod
    def find_location(self, key: str) -> SearchLocation:
        """Точка поиска по ZIP-коду или названию города."""

    @abstractmethod
    def use_location(self, location: SearchLocation) -> None:
        """Переключить выдачу на эту точку (у OfferUp — cookie `ou.location`)."""

    # -- данные --------------------------------------------------------------

    @abstractmethod
    def feed_page(self, category, page: int, condition: str | None = None) -> list[FeedTile]:
        """Одна страница ленты категории. Пустой список — лента кончилась."""

    @abstractmethod
    def fetch_listing(self, listing_id: str) -> Listing:
        """Полные данные объявления вместе с продавцом."""

    def fetch_seller(self, seller_id: str):
        """Запасной путь: профиль со страницы продавца. Может вернуть None."""
        return None
