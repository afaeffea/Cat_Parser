"""Структуры данных: продавец, объявление, точка поиска."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# Числовой код состояния товара -> человекочитаемая метка (поле Listing.condition).
CONDITION_LABELS = {
    10: "New",
    20: "Open box",
    30: "Reconditioned",
    40: "Used",
    50: "For parts",
}


@dataclass
class Seller:
    """Профиль продавца. `items_sold` — метрика, ради которой всё затевалось."""

    seller_id: str
    name: str | None = None
    items_sold: int = 0
    items_purchased: int = 0
    rating_avg: float | None = None
    reviews_count: int = 0
    joined: str | None = None
    is_business: bool = False
    is_premium: bool = False
    is_verified: bool = False
    # Сейчас ли продавец в сети. Значение живёт минуты, поэтому **не пишется
    # в кэш**: колонки под него нет, а из базы продавец приходит с None.
    # Фильтр по нему заставляет перечитать профиль (см. `needs_fresh_seller`).
    is_online: bool | None = None
    # Сколько активных объявлений сейчас у продавца. Сайт отдаёт страницами по 12,
    # поэтому при 12 значение неточное — это нижняя граница (см. active_listings_exact).
    active_listings: int = 0
    active_listings_exact: bool = True
    last_active: str | None = None
    response_time: str | None = None
    location: str | None = None
    avatar_url: str | None = None
    fetched_at: str = ""
    #: Ключ площадки из реестра `platforms` — от него зависит адрес профиля.
    platform: str = "offerup"

    @property
    def url(self) -> str:
        from .platforms import seller_url

        return seller_url(self.platform, self.seller_id)


@dataclass
class Listing:
    """Объявление вместе с продавцом."""

    listing_id: str
    title: str | None = None
    price: float | None = None
    original_price: float | None = None
    condition: int | None = None
    category_id: str | None = None
    category_path: str | None = None
    description: str | None = None
    post_date: str | None = None
    state: str | None = None
    location_name: str | None = None
    # Страна объявления, как её пишет площадка («France», «Belgique»).
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    shipping_enabled: bool = False
    local_pickup: bool = False
    photo_url: str | None = None
    photo_count: int = 0
    seller: Seller | None = None
    source_city: str | None = None
    #: Ключ площадки из реестра `platforms`. Хранится вместе с объявлением,
    #: потому что кэш общий на все площадки: по нему собирается адрес и
    #: разводятся одинаковые идентификаторы с разных сайтов.
    platform: str = "offerup"
    #: Канонический адрес, если по одному идентификатору его не собрать.
    #: У equirodi в адресе обязателен раздел, поэтому ссылка приходит с ленты.
    source_url: str | None = None
    scraped_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def url(self) -> str:
        if self.source_url:
            return self.source_url
        from .platforms import listing_url

        return listing_url(self.platform, self.listing_id)

    @property
    def condition_label(self) -> str | None:
        return CONDITION_LABELS.get(self.condition) if self.condition is not None else None


@dataclass
class FeedTile:
    """Краткая карточка из ленты — то немногое, что отдаёт сама лента.

    Данных о продавце тут нет ни у одной площадки, поэтому обход всегда
    двухступенчатый: лента даёт идентификаторы, детали тянутся отдельно.
    """

    listing_id: str
    title: str | None = None
    price: float | None = None
    location_name: str | None = None
    image_url: str | None = None


@dataclass(frozen=True)
class SearchLocation:
    """Географическая точка, вокруг которой OfferUp строит выдачу."""

    zip_code: str
    city: str
    state: str
    latitude: float
    longitude: float

    @property
    def label(self) -> str:
        return f"{self.city}, {self.state} ({self.zip_code})"

    def as_cookie_value(self) -> dict[str, Any]:
        """JSON, который сайт кладёт в cookie `ou.location`.

        Порядок и набор ключей повторяют то, что выставляет сам сайт.
        """
        return {
            "city": self.city,
            "state": self.state,
            "zipCode": self.zip_code,
            "longitude": self.longitude,
            "latitude": self.latitude,
            "source": "manual",
        }


# Порядок колонок в выгрузке. Держим здесь, чтобы CSV, XLSX и JSON не разъезжались.
EXPORT_COLUMNS = [
    "listing_id",
    "url",
    "title",
    "price",
    "original_price",
    "condition",
    "category_id",
    "category_path",
    "post_date",
    "location_name",
    "country",
    "latitude",
    "longitude",
    "shipping_enabled",
    "local_pickup",
    "photo_url",
    "photo_count",
    "description",
    "seller_id",
    "seller_url",
    "seller_name",
    "seller_items_sold",
    "seller_items_purchased",
    "seller_active_listings",
    "seller_rating_avg",
    "seller_reviews_count",
    "seller_joined",
    "seller_is_business",
    "seller_is_premium",
    "seller_is_verified",
    "seller_last_active",
    "seller_response_time",
    "seller_location",
    "seller_avatar_url",
    "source_city",
    "passed_filter",
    "scraped_at",
]


def listing_to_row(listing: Listing, passed_filter: bool) -> dict[str, Any]:
    """Разложить объявление в плоскую строку для выгрузки."""
    seller = listing.seller
    return {
        "listing_id": listing.listing_id,
        "url": listing.url,
        "title": listing.title,
        "price": listing.price,
        "original_price": listing.original_price,
        "condition": listing.condition_label,
        "category_id": listing.category_id,
        "category_path": listing.category_path,
        "post_date": listing.post_date,
        "location_name": listing.location_name,
        "country": listing.country,
        "latitude": listing.latitude,
        "longitude": listing.longitude,
        "shipping_enabled": listing.shipping_enabled,
        "local_pickup": listing.local_pickup,
        "photo_url": listing.photo_url,
        "photo_count": listing.photo_count,
        "description": listing.description,
        "seller_id": seller.seller_id if seller else None,
        "seller_url": seller.url if seller else None,
        "seller_name": seller.name if seller else None,
        "seller_items_sold": seller.items_sold if seller else None,
        "seller_items_purchased": seller.items_purchased if seller else None,
        "seller_active_listings": seller.active_listings if seller else None,
        "seller_rating_avg": seller.rating_avg if seller else None,
        "seller_reviews_count": seller.reviews_count if seller else None,
        "seller_joined": seller.joined if seller else None,
        "seller_is_business": seller.is_business if seller else None,
        "seller_is_premium": seller.is_premium if seller else None,
        "seller_is_verified": seller.is_verified if seller else None,
        "seller_last_active": seller.last_active if seller else None,
        "seller_response_time": seller.response_time if seller else None,
        "seller_location": seller.location if seller else None,
        "seller_avatar_url": seller.avatar_url if seller else None,
        "source_city": listing.source_city,
        "passed_filter": passed_filter,
        "scraped_at": listing.scraped_at,
    }
