"""Файлы, которые бот отдаёт по итогам поиска: JSON, ссылки и почты.

Формат JSON повторяет тот, что принимает внешняя система импорта: все значения
строками, отдельное поле валюты, даты в виде «ЧЧ:ММ:СС ДД-ММ-ГГГГ».
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..models import Listing
from ..platforms import currency


JSON_NAME = "atom_insert.json"
LINKS_NAME = "ads_links.txt"
MAILS_NAME = "mails.txt"

# Почты не настоящие — они собраны из имени продавца. Предупреждение уходит
# и в подпись к файлам, и внутрь самого mails.txt.
MAILS_WARNING = (
    "⚠️ Почты НЕ взяты с сайта. Ни одна из площадок почту продавца "
    "не публикует — это догадка из имени продавца плюс @gmail.com. "
    "Часть ящиков не существует, часть принадлежит посторонним людям."
)

# Что допустимо в локальной части адреса после очистки имени.
_ALLOWED = re.compile(r"[^a-z0-9._-]")


def _fmt_price(value: float | None) -> str:
    if value is None:
        return ""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _fmt_moment(value: str | None, tz_offset_hours: float) -> str:
    """ISO-отметка OfferUp -> «ЧЧ:ММ:СС ДД-ММ-ГГГГ» в нужном поясе."""
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone(timezone(timedelta(hours=tz_offset_hours)))
    return f"{local:%H:%M:%S %d-%m-%Y}"


def guess_email(name: str | None) -> str | None:
    """Собрать предполагаемый адрес из имени продавца.

    «King Brown » -> kingbrown@gmail.com, «bo hu» -> bohu@gmail.com,
    «dior.whereee» -> dior.whereee@gmail.com. Имена с нелатинскими буквами
    транслитерируются по возможности, иначе пропускаются.
    """
    if not name:
        return None
    # Убираем диакритику: «Amédée» -> «Amedee».
    plain = unicodedata.normalize("NFKD", str(name))
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    local = _ALLOWED.sub("", plain.lower().replace(" ", "")).strip("._-")
    return f"{local}@gmail.com" if local else None


def to_record(listing: Listing, views: int = 0, tz_offset_hours: float = 0.0) -> dict:
    """Одно объявление в формате atom_insert."""
    seller = listing.seller
    return {
        "title": listing.title or "",
        "price": _fmt_price(listing.price),
        # Валюта у каждой площадки своя: у OfferUp доллар, у equirodi евро.
        "currency": currency(listing.platform),
        "adLink": listing.url,
        "description": listing.description or None,
        "country": listing.location_name or "",
        "img_url": listing.photo_url or "",
        "seller_photo": (seller.avatar_url or "") if seller else "",
        "seller_link": seller.url if seller else "",
        "seller": seller.name if seller else "",
        "reg_date": _fmt_moment(seller.joined if seller else None, tz_offset_hours),
        "seller_rating": f"{seller.rating_avg:g}" if seller and seller.rating_avg else "0",
        "seller_comments": str(seller.reviews_count if seller else 0),
        "seller_items": str(seller.active_listings if seller else 0),
        "sold_items": str(seller.items_sold if seller else 0),
        "buy_items": str(seller.items_purchased if seller else 0),
        "date_pub": _fmt_moment(listing.post_date, tz_offset_hours),
        "views_count": str(views),
    }


def build_files(
    items: list[tuple[Listing, int]], directory: Path, tz_offset_hours: float = 0.0
) -> list[Path]:
    """Собрать три файла выгрузки. Возвращает пути в порядке отправки."""
    directory.mkdir(parents=True, exist_ok=True)

    records = [to_record(listing, views, tz_offset_hours) for listing, views in items]
    json_path = directory / JSON_NAME
    json_path.write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    links_path = directory / LINKS_NAME
    links_path.write_text(
        "".join(f"{listing.url}\n" for listing, _ in items), encoding="utf-8"
    )

    # Дубли убираем, порядок объявлений сохраняем.
    seen: set[str] = set()
    mails: list[str] = []
    for listing, _ in items:
        address = guess_email(listing.seller.name if listing.seller else None)
        if address and address not in seen:
            seen.add(address)
            mails.append(address)

    mails_path = directory / MAILS_NAME
    mails_path.write_text(
        f"# {MAILS_WARNING}\n" + "".join(f"{address}\n" for address in mails),
        encoding="utf-8",
    )

    return [json_path, links_path, mails_path]
