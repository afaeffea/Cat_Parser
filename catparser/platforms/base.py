"""Протокол площадки: всё, что оркестратору нужно знать о конкретном сайте.

Оркестратор (`scraper.py`) не знает ни про URL, ни про разметку, ни про то,
где сайт прячет данные о продавце. Он умеет только одно: ходить по кругу
«город × категория × страница», просить у площадки список объявлений и их
детали. Чтобы подключить новый сайт, достаточно реализовать этот класс.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from ..models import FeedTile, Listing, SearchLocation, Seller
from ..taxonomy import Taxonomy


class ListingParseError(RuntimeError):
    """Страница объявления не разобралась: снято с публикации или сменилась схема.

    Общий для всех площадок, чтобы оркестратор не знал про конкретный сайт.
    """


class Platform(ABC):
    """Одна торговая площадка."""

    #: Короткий ключ, он же имя файла кэша категорий: "offerup".
    key: ClassVar[str]
    #: Подпись кнопки в боте: "🛒 OfferUp".
    title: ClassVar[str]
    #: Потолок страниц ленты, дальше сайт всё равно ничего не отдаёт.
    max_pages: ClassVar[int] = 50
    #: Шаги мастера фильтров, которые на этой площадке имеют смысл
    #: (имена из `bot.state.STEPS`). Мастер показывает только их: фильтр,
    #: который сайт не поддерживает, не должен существовать даже на экране.
    supported_filters: ClassVar[frozenset[str]] = frozenset()
    #: Отсортирована ли лента от свежих к старым. Если нет, оркестратор
    #: не применяет ранний выход по дате публикации: за «старым» участком
    #: там вполне может идти свежее объявление.
    feed_sorted_by_date: ClassVar[bool] = True
    #: Символ валюты для карточек и выгрузки.
    currency: ClassVar[str] = "$"
    #: Страны для шага «страна»: значение, как его пишет площадка -> подпись.
    #: У каждой площадки свои обозначения (у одной названия, у другой ISO-коды),
    #: поэтому список живёт в ней, а не в общем коде.
    countries: ClassVar[dict[str, str]] = {}
    #: Потолок для фильтра «кол-во объявлений продавца». None — потолка нет,
    #: сайт отдаёт точное число. Число означает «выше этого проверить нечем».
    max_listings_limit: ClassVar[int | None] = None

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

    @classmethod
    @abstractmethod
    def locations(cls) -> list[SearchLocation]:
        """Все точки поиска, поддерживаемые площадкой.

        Метод класса: список нужен интерфейсу бота ещё до того, как поднят
        сетевой клиент, — рисовать клавиатуру не должно стоить запроса.
        """

    @classmethod
    @abstractmethod
    def find_location(cls, key: str) -> SearchLocation:
        """Точка поиска по ZIP-коду или названию города."""

    @abstractmethod
    def use_location(self, location: SearchLocation) -> None:
        """Переключить выдачу на эту точку (у OfferUp — cookie `ou.location`)."""

    # -- адреса --------------------------------------------------------------

    @classmethod
    @abstractmethod
    def listing_url(cls, listing_id: str) -> str:
        """Публичный адрес объявления — уходит в карточку бота и в выгрузку."""

    @classmethod
    def seller_url(cls, seller_id: str) -> str:
        """Публичный адрес продавца. Пустая строка — если его нет."""
        return ""

    # -- данные --------------------------------------------------------------

    @abstractmethod
    def feed_page(self, category, page: int, condition: str | None = None) -> list[FeedTile]:
        """Одна страница ленты категории. Пустой список — лента кончилась."""

    def seller_id_for(self, listing_id: str) -> str | None:
        """Продавец, известный уже по идентификатору из ленты.

        Позволяет проверить условия по продавцу **до** загрузки объявления.
        Возвращает None там, где продавца заранее не узнать, — тогда обход
        идёт обычным путём.
        """
        return None

    @abstractmethod
    def fetch_listing(self, listing_id: str) -> Listing:
        """Полные данные объявления вместе с продавцом."""

    def fetch_seller(self, seller_id: str, known: "Seller | None" = None):
        """Дочитать продавца с его страницы. Может вернуть None.

        `known` — то, что удалось снять со страницы объявления. Площадка сама
        решает, что с чем объединять: бывает, что профиль знает число
        объявлений и дату регистрации, но не знает имени и типа аккаунта.
        """
        return None
