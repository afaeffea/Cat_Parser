"""Площадка OfferUp.

Здесь собрано всё, что знает про этот конкретный сайт: адреса лент, гео-cookie,
разбор категорий, лент и страниц объявлений. Оркестратор ничего из этого
не видит — он работает через протокол `Platform`.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from typing import ClassVar

from ...locations import find_location, load_cities
from ...models import FeedTile, Listing, SearchLocation, Seller
from ...net.client import HttpClient, extract_next_data
from ...taxonomy import Category, Taxonomy
from ..base import Platform
from .feed import parse_feed_page
from .listing import fetch_listing, fetch_seller
from .taxonomy import parse_taxonomy, slugify

log = logging.getLogger(__name__)

BASE_URL = "https://offerup.com"


class OfferUp(Platform):
    """Реализация протокола площадки для offerup.com."""

    key: ClassVar[str] = "offerup"
    title: ClassVar[str] = "🛒 OfferUp"
    # props.pageProps.paginatedOptions.pageNumberLimit
    max_pages: ClassVar[int] = 50
    # Сайт отдаёт все метрики продавца, поэтому мастер идёт целиком.
    supported_filters: ClassVar[frozenset[str]] = frozenset(
        {
            "city", "categories", "sales", "shipping", "registered",
            "listings", "published", "reviews", "limit", "preset",
        }
    )
    # Объявления продавца приходят страницами по 12: выше 11 не проверить.
    max_listings_limit: ClassVar[int | None] = 11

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
            # Страница без __NEXT_DATA__ — почти всегда challenge Cloudflare,
            # поэтому такой ответ считаем неудачей и повторяем запрос.
            html_guard=extract_next_data,
        )
        self._location: SearchLocation | None = None

    def close(self) -> None:
        self.client.close()

    @property
    def stats(self) -> dict[str, int]:
        return self.client.stats

    # -- категории -----------------------------------------------------------

    def taxonomy(self, force_refresh: bool = False) -> Taxonomy:
        if not force_refresh:
            cached = Taxonomy.load(self.key)
            if cached is not None:
                return cached
        # Дерево приезжает в getTaxonomy на любой странице сайта.
        data = self.client.get_next_data(f"{BASE_URL}/")
        taxonomy = parse_taxonomy(data)
        taxonomy.save(self.key)
        return taxonomy

    def resolve_category(self, taxonomy: Taxonomy, key: str) -> Category:
        return taxonomy.get(key, slugify)

    # -- география -----------------------------------------------------------

    @classmethod
    def locations(cls) -> list[SearchLocation]:
        return load_cities()

    @classmethod
    def find_location(cls, key: str) -> SearchLocation:
        return find_location(key)

    def use_location(self, location: SearchLocation) -> None:
        """Выставить cookie `ou.location`.

        Без неё OfferUp определяет город по IP: за пределами США это даёт
        пустую ленту, поэтому вызов обязателен перед любым обходом.
        """
        value = urllib.parse.quote(
            json.dumps(location.as_cookie_value(), separators=(",", ":")), safe=""
        )
        self.client.set_cookie("ou.location", value, domain=".offerup.com")
        self._location = location
        log.debug("локация выставлена: %s", location.label)

    # -- данные --------------------------------------------------------------

    def feed_url(self, category: Category, page: int = 1, condition: str | None = None) -> str:
        """Адрес страницы ленты.

        Корневые категории читаем через человекочитаемый /c/<slug>, вложенные —
        через /search?cid=<id>. Оба маршрута разрешены robots.txt (там есть
        явное `Allow: /search?cid=`), оба проверены на живом сайте.
        """
        params: list[tuple[str, str]] = []
        if category.is_root and category.slug:
            base = f"{BASE_URL}/c/{category.slug}"
        else:
            base = f"{BASE_URL}/search"
            params.append(("cid", category.id))
        if page > 1:
            params.append(("page", str(page)))
        if condition:
            params.append(("condition", condition))
        if not params:
            return base
        return base + "?" + "&".join(f"{key}={value}" for key, value in params)

    def feed_page(
        self, category: Category, page: int, condition: str | None = None
    ) -> list[FeedTile]:
        data = self.client.get_next_data(self.feed_url(category, page, condition))
        return parse_feed_page(data)

    @classmethod
    def listing_url(cls, listing_id: str) -> str:
        return f"{BASE_URL}/item/detail/{listing_id}"

    @classmethod
    def seller_url(cls, seller_id: str) -> str:
        return f"{BASE_URL}/p/{seller_id}"

    def fetch_listing(self, listing_id: str) -> Listing:
        return fetch_listing(self.client, listing_id)

    def fetch_seller(self, seller_id: str, known: Seller | None = None) -> Seller | None:
        # Профиль OfferUp самодостаточен — заготовка со страницы товара
        # ничего к нему не добавляет.
        return fetch_seller(self.client, seller_id)
