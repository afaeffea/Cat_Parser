"""Разбор страницы объявления: сам товар плюс профиль продавца.

Здесь живёт главное для задачи поле — `itemsSold`. В ленте его нет, поэтому
страницу объявления приходится открывать для каждого товара.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from ...models import Listing, Seller
from ...net.client import HttpClient
from .nextdata import apollo_state, resolve_ref, root_query_entry

log = logging.getLogger(__name__)

BASE_URL = "https://offerup.com"


class ListingParseError(RuntimeError):
    """На странице нет объявления — снято с публикации или изменилась схема."""


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None


def _to_int(value: Any) -> int:
    """itemsSold и подобные счётчики приходят строками, у новичков — None."""
    if value in (None, ""):
        return 0
    try:
        return int(float(str(value).replace(",", "").strip()))
    except ValueError:
        return 0


def parse_active_listings(apollo: dict[str, Any]) -> tuple[int, bool]:
    """Сколько объявлений сейчас размещено у продавца.

    Блок userListings отдаётся страницами по 12. Если пришёл pageCursor, значит
    объявлений больше — тогда число неточное и трактуется как «12 или больше».
    """
    block = root_query_entry(apollo, "userListings")
    if not block:
        return 0, False
    listings = block.get("listings") or []
    active = sum(1 for item in listings if (item or {}).get("state") == "LISTED")
    return active, block.get("pageCursor") is None


def parse_seller(
    profile: dict[str, Any], seller_id: str, active: tuple[int, bool] | None = None
) -> Seller:
    rating = profile.get("ratingSummary") or {}
    return Seller(
        seller_id=str(seller_id),
        name=profile.get("name"),
        items_sold=_to_int(profile.get("itemsSold")),
        items_purchased=_to_int(profile.get("itemsPurchased")),
        rating_avg=_to_float(rating.get("average")),
        reviews_count=_to_int(rating.get("count")),
        joined=profile.get("dateJoined"),
        is_business=bool(profile.get("isBusinessAccount")),
        is_premium=bool(profile.get("isPremium")),
        is_verified=bool(profile.get("isTruyouVerified")),
        active_listings=active[0] if active else 0,
        active_listings_exact=active[1] if active else True,
        last_active=profile.get("lastActive"),
        response_time=profile.get("responseTime"),
        location=profile.get("publicLocationName"),
        avatar_url=(profile.get("avatars") or {}).get("squareImage"),
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )


def _parse_category(apollo: dict[str, Any], raw: dict[str, Any]) -> tuple[str | None, str | None]:
    """Вернуть (cid, читаемый путь) объявления.

    Сущность ListingCategory имеет составной id вида "<listingId>:1.2" — брать его
    нельзя. Настоящий cid и названия уровней лежат во вложенном categoryV2.
    """
    node = resolve_ref(apollo, raw.get("listingCategory")) or {}
    category = node.get("categoryV2") or {}
    cid = category.get("id")
    if not cid:
        # Запасной вариант: хвост составного ключа ("<listingId>:1.2" -> "1.2").
        raw_id = str(node.get("id") or "")
        cid = raw_id.rsplit(":", 1)[-1] if ":" in raw_id else None
    names = [category.get(key) for key in ("l1Name", "l2Name", "l3Name")]
    path = " > ".join(name for name in names if name) or None
    return cid, path


def parse_listing(data: dict[str, Any], listing_id: str) -> Listing:
    """Собрать `Listing` (вместе с продавцом) из `__NEXT_DATA__` страницы товара."""
    apollo = apollo_state(data)
    raw = root_query_entry(apollo, "listing(")
    if not raw:
        raise ListingParseError(f"объявление {listing_id} отсутствует в ответе")

    location = raw.get("locationDetails") or {}
    fulfillment = raw.get("fulfillmentDetails") or {}
    photos = raw.get("photos") or []
    first_photo = photos[0] if photos else {}
    # detailFull — максимальное разрешение; detail и list мельче.
    image = (
        first_photo.get("detailFull")
        or first_photo.get("detail")
        or first_photo.get("list")
        or {}
    )

    category_id, category_path = _parse_category(apollo, raw)

    listing = Listing(
        listing_id=raw.get("listingId") or listing_id,
        title=raw.get("title") or raw.get("originalTitle"),
        price=_to_float(raw.get("price")),
        original_price=_to_float(raw.get("originalPrice")),
        condition=raw.get("condition"),
        category_id=category_id,
        category_path=category_path,
        description=raw.get("description"),
        post_date=raw.get("postDate"),
        state=raw.get("state"),
        location_name=location.get("locationName"),
        latitude=_to_float(location.get("latitude")),
        longitude=_to_float(location.get("longitude")),
        shipping_enabled=bool(fulfillment.get("shippingEnabled")),
        local_pickup=bool(fulfillment.get("localPickupEnabled")),
        photo_url=image.get("url"),
        photo_count=len(photos),
    )

    owner_id = raw.get("ownerId")
    owner = resolve_ref(apollo, raw.get("owner")) or (
        apollo.get(f"User:{owner_id}") if owner_id else None
    )
    if owner and owner.get("profile"):
        listing.seller = parse_seller(
            owner["profile"], owner_id or owner.get("id"), parse_active_listings(apollo)
        )
    elif owner_id:
        # Профиля на странице нет, но id известен — оставляем заготовку с пустым
        # fetched_at, по ней scraper.py поймёт, что данные надо добрать с /p/<id>.
        listing.seller = Seller(seller_id=str(owner_id))
    else:
        log.debug("у объявления %s не нашёлся продавец", listing_id)

    return listing


def fetch_listing(client: HttpClient, listing_id: str) -> Listing:
    """Скачать и разобрать страницу объявления."""
    data = client.get_next_data(f"{BASE_URL}/item/detail/{listing_id}")
    return parse_listing(data, listing_id)


def fetch_seller(client: HttpClient, seller_id: str) -> Seller | None:
    """Запасной путь: взять профиль прямо со страницы продавца (/p/<id>).

    Нужен редко — когда страница объявления отдала товар без сущности User.
    """
    data = client.get_next_data(f"{BASE_URL}/p/{seller_id}")
    apollo = apollo_state(data)
    active = parse_active_listings(apollo)
    node = apollo.get(f"UserProfile:{seller_id}")
    if node:
        return parse_seller(node, seller_id, active)
    user = apollo.get(f"User:{seller_id}") or {}
    if user.get("profile"):
        return parse_seller(user["profile"], seller_id, active)
    return None
