"""Площадка fiverr.com — биржа услуг.

Устроена не как доска объявлений, и это меняет две вещи.

**Поиск по фразе задаёт пользователь, а не список категорий.** Собственный
поиск сайта (`/search/`, `/search_results/`, `/gigs/search`) целиком запрещён
robots.txt, поэтому искать через него нельзя. Зато разрешены карты гигов
(`sitemap_gigs<N>.xml.gz`, они же перечислены в самом robots.txt), а адрес
гига — это слаг его заголовка. Значит отбор по слову в адресе равнозначен
поиску по названию услуги, и делается он на нашей стороне.

Технически фраза подставляется на место категории: `resolve_category` отдаёт
не элемент дерева, а синтетическую категорию с самой фразой. Оркестратору
менять ничего не нужно — он просто просит «ленту этой категории».

**Продавец виден на странице гига** — страна, рейтинг и число отзывов лежат
в блоке состояния. Профиль (`/users/`) открывать нельзя: он запрещён robots.

**Статуса «онлайн» получить неоткуда.** Сайт подгружает его отдельным запросом
к `/users/:username/is_online`, а весь `/users/` запрещён robots.txt; в самой
странице флага нет. Поэтому шага «статус сети» у площадки не существует —
фильтр, которым нельзя отфильтровать, не должен быть даже на экране.

**Даты публикации у гига нет вовсе**, поэтому нет и фильтра по дате.
"""

from __future__ import annotations

import gzip
import logging
import threading
from typing import ClassVar

from ...models import FeedTile, Listing, SearchLocation, Seller
from ...net.client import HttpClient
from ...taxonomy import Category, Taxonomy
from ..base import Platform
from .parsing import (
    BASE_URL,
    COUNTRIES,
    check_gig_page,
    keyword_matches,
    listing_id_from_url,
    parse_gig,
)

log = logging.getLogger(__name__)

# Карты гигов, перечисленные в robots.txt. Каждая — около 44 000 адресов
# (6 МБ в сжатом виде), качаются по мере надобности, а не все сразу.
SITEMAP_TEMPLATE = BASE_URL + "/sitemap_gigs{part}.xml.gz"
SITEMAP_PARTS = 7

# Сколько гигов считать одной «страницей» ленты: нарезаем мы, а не сайт.
PAGE_SIZE = 44

# Страна ищется по всему сайту: гео-привязки у гигов нет.
WHOLE_SITE = SearchLocation(
    zip_code="WW",
    city="Весь сайт",
    state="WW",
    latitude=0.0,
    longitude=0.0,
)

class Fiverr(Platform):
    """Реализация протокола площадки для fiverr.com."""

    key: ClassVar[str] = "fiverr"
    title: ClassVar[str] = "🟩 Fiverr"
    # Потолок задаёт размер карт: 7 частей по ~44 000 адресов.
    max_pages: ClassVar[int] = 400
    # Поисковая фраза вместо списка категорий; даты публикации у гига нет,
    # продаж и активных объявлений сайт не показывает, статус «онлайн»
    # лежит за запрещённым `/users/`.
    supported_filters: ClassVar[frozenset[str]] = frozenset(
        {"query", "country", "reviews", "limit", "preset"}
    )
    # В картах нет ни дат, ни осмысленного порядка.
    feed_sorted_by_date: ClassVar[bool] = False
    currency: ClassVar[str] = "$"
    countries: ClassVar[dict[str, str]] = COUNTRIES

    def __init__(
        self,
        delay: float = 1.0,
        timeout: float = 45.0,
        max_retries: int = 3,
        proxy: str | None = None,
        respect_robots: bool = True,
    ) -> None:
        self.client = HttpClient(
            base_url=BASE_URL,
            delay=delay,
            timeout=timeout,
            max_retries=max_retries,
            proxy=proxy,
            respect_robots=respect_robots,
            html_guard=check_gig_page,
        )
        # Адреса гигов из уже скачанных частей карты и номер следующей части.
        self._urls: list[str] = []
        self._loaded_parts = 0
        self._lock = threading.Lock()

    def close(self) -> None:
        self.client.close()

    @property
    def stats(self) -> dict[str, int]:
        return self.client.stats

    # -- «категория» = поисковая фраза ---------------------------------------

    def taxonomy(self, force_refresh: bool = False) -> Taxonomy:
        """Дерева категорий у площадки нет: ищем по фразе."""
        return Taxonomy([])

    def resolve_category(self, taxonomy: Taxonomy, key: str) -> Category:
        """Фраза пользователя в роли категории.

        Оркестратор умеет обходить «категории», поэтому фраза приходит к нему
        под видом одной — так не приходится менять протокол ради поиска.
        """
        phrase = key.strip()
        return Category(id=phrase, label=phrase, level=1, slug=phrase)

    # -- география -----------------------------------------------------------

    @classmethod
    def locations(cls) -> list[SearchLocation]:
        """Гиги не привязаны к точке на карте — точка поиска одна."""
        return [WHOLE_SITE]

    @classmethod
    def find_location(cls, key: str) -> SearchLocation:
        return WHOLE_SITE

    def use_location(self, location: SearchLocation) -> None:
        """Переключать нечего."""

    # -- адреса --------------------------------------------------------------

    @classmethod
    def listing_url(cls, listing_id: str) -> str:
        return f"{BASE_URL}/{listing_id}"

    @classmethod
    def seller_url(cls, seller_id: str) -> str:
        # `/users/` запрещён robots.txt, но витрина продавца по имени открыта.
        return f"{BASE_URL}/{seller_id}"

    # -- данные --------------------------------------------------------------

    def _ensure_loaded(self, needed: int) -> list[str]:
        """Догрузить частей карты столько, чтобы набралось `needed` адресов."""
        while True:
            with self._lock:
                if len(self._urls) >= needed or self._loaded_parts >= SITEMAP_PARTS:
                    return list(self._urls)
                part = self._loaded_parts + 1

            url = SITEMAP_TEMPLATE.format(part=part)
            # guard=False: это архив с XML, а не страница гига.
            raw = self.client.get_bytes(url, guard=False)
            try:
                xml = gzip.decompress(raw).decode("utf-8", "replace")
            except (OSError, EOFError) as exc:
                log.warning("карта гигов %s не распаковалась: %s", url, exc)
                xml = raw.decode("utf-8", "replace")
            found = [
                line.strip()
                for line in xml.split("<loc>")[1:]
            ]
            found = [item.split("</loc>", 1)[0].strip() for item in found]

            with self._lock:
                self._loaded_parts = max(self._loaded_parts, part)
                self._urls.extend(found)
                log.info(
                    "карта гигов, часть %d: %d адресов (всего %d)",
                    part, len(found), len(self._urls),
                )

    def feed_page(
        self, category: Category, page: int, condition: str | None = None
    ) -> list[FeedTile]:
        """Гиги, чей адрес содержит поисковую фразу, срезом по странице."""
        phrase = category.id
        wanted = page * PAGE_SIZE
        matched: list[str] = []
        scanned = 0
        while True:
            urls = self._ensure_loaded(scanned + 20_000)
            matched += [
                url for url in urls[scanned:] if keyword_matches(url, phrase)
            ]
            if len(urls) == scanned:  # карты кончились
                break
            scanned = len(urls)
            if len(matched) >= wanted:
                break

        chunk = matched[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        tiles = []
        for url in chunk:
            listing_id = listing_id_from_url(url)
            if listing_id:
                tiles.append(FeedTile(listing_id=listing_id))
        return tiles

    def fetch_listing(self, listing_id: str) -> Listing:
        url = self.listing_url(listing_id)
        return parse_gig(self.client.get_text(url), url)

    def fetch_seller(self, seller_id: str, known: Seller | None = None) -> Seller | None:
        """Профиль продавца запрещён robots.txt — данных сверх гига нет."""
        return None
