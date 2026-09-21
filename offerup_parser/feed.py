"""Разбор страницы ленты категории.

Лента отдаёт до 50 плиток на страницу, из них часть — реклама (AD_1P,
AD_3P_GOOGLE_DISPLAY), её отбрасываем. Данных о продавце в плитке нет,
поэтому здесь собираем только идентификаторы — детали тянет listing.py,
а порядок обхода страниц задаёт scraper.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .nextdata import page_props

# Потолок сайта: props.pageProps.paginatedOptions.pageNumberLimit
MAX_PAGES = 50


@dataclass
class FeedTile:
    """Краткая карточка из ленты — то немногое, что отдаёт сама лента."""

    listing_id: str
    title: str | None = None
    price: float | None = None
    location_name: str | None = None
    image_url: str | None = None


def _to_float(value: Any) -> float | None:
    """Цены приходят строками ("700"), иногда с $ и запятыми."""
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None


def parse_feed_page(data: dict[str, Any]) -> list[FeedTile]:
    """Вытащить плитки объявлений из `__NEXT_DATA__` страницы ленты."""
    feed = page_props(data).get("searchFeedResponse") or {}
    tiles: list[FeedTile] = []
    for tile in feed.get("looseTiles") or []:
        if tile.get("tileType") != "LISTING":
            continue  # реклама и промо-блоки
        listing = tile.get("listing") or {}
        listing_id = listing.get("listingId")
        if not listing_id:
            continue
        tiles.append(
            FeedTile(
                listing_id=listing_id,
                title=listing.get("title"),
                price=_to_float(listing.get("price")),
                location_name=listing.get("locationName"),
                image_url=(listing.get("image") or {}).get("url"),
            )
        )
    return tiles
