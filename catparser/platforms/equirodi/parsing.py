"""Разбор разметки equirodi: карта объявлений и страница объявления.

Сайт отдаёт обычный server-side HTML, без JSON-пейлоада вроде `__NEXT_DATA__`.
Поэтому весь разбор держится на селекторах и живёт **только здесь**: поменяется
вёрстка — чинить нужно один файл.

Что откуда берётся (проверено на живых страницах):

* `<p class="ad_info_line">Annonce <b>1024747</b> déposée le 18 septembre 2026`
  — идентификатор и дата публикации; дата французская, словами;
* `<p class="price_top"> 20 000 € <span>Prix ferme</span></p>` — цена, разряды
  разделены неразрывным пробелом, в `<span>` лежит пометка о торге;
* `<a class="user_grey_block" href="/membre/...">` — продавец: имя, «N annonces»
  и адрес одной строкой «71430 Saint Aubin en Charollais - France (Saône-et-Loire)».
  Профиль продавца открывать не нужно и нельзя: `/membre/` запрещён robots.txt.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from selectolax.parser import HTMLParser, Node

from ...models import Listing, Seller
from ...net.client import PageRejected
from ..base import ListingParseError

BASE_URL = "https://www.equirodi.com"

# Адрес объявления: /annonces/<раздел>/<слаг>-<id>.htm
AD_URL_RE = re.compile(r"/annonces/([^/]+)/([^/]+?)-(\d+)\.htm")

# «Annonce <b>1024747</b> déposée le 18 septembre 2026». Слово между `Annonce`
# и датой меняется по языкам сайта, поэтому в шаблоне его нет.
AD_INFO_RE = re.compile(r"(\d+)\D+?(\d{1,2})\s+([^\s\d]+)\s+(\d{4})")

# «9 annonces» в блоке продавца.
SELLER_ADS_RE = re.compile(r"(\d+)\s+annonces?", re.I)

# «71430 Saint Aubin en Charollais - France (Saône-et-Loire)»
LOCATION_RE = re.compile(r"^\s*(\d{4,5})?\s*(.*?)\s*-\s*([^(]+?)\s*(?:\((.+)\))?\s*$")

FRENCH_MONTHS = {
    "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4,
    "mai": 5, "juin": 6, "juillet": 7, "août": 8, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12,
    "decembre": 12,
}


def check_ad_page(html: str) -> None:
    """Проверка для HTTP-клиента: это действительно страница объявления.

    Играет ту же роль, что `__NEXT_DATA__` у OfferUp, — отличает нормальный
    ответ от заглушки, капчи или страницы «объявление снято».
    """
    if "ad_info_line" not in html and "user_grey_block" not in html:
        raise PageRejected("на странице нет блока объявления")


def listing_id_from_url(url: str) -> str | None:
    match = AD_URL_RE.search(url)
    return match.group(3) if match else None


def category_from_url(url: str) -> str | None:
    match = AD_URL_RE.search(url)
    return match.group(1) if match else None


def parse_sitemap(xml: str) -> list[tuple[str, str, str]]:
    """Разобрать карту объявлений в список `(id, раздел, адрес)`.

    Карта отсортирована по убыванию идентификатора, то есть от недавно
    созданных к старым. Порядок сохраняем как есть — на нём держится выдача.
    """
    result: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for url in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml):
        match = AD_URL_RE.search(url)
        if match is None:
            continue
        listing_id = match.group(3)
        if listing_id in seen:
            continue
        seen.add(listing_id)
        result.append((listing_id, match.group(1), url))
    return result


def _text(node: Node | None) -> str:
    return re.sub(r"\s+", " ", node.text()).strip() if node is not None else ""


def parse_price(raw: str) -> float | None:
    """«20 000 €», «< 15 000 €», «6 500 € Prix ferme» -> 20000.0."""
    # Разряды сайт разделяет обычными и неразрывными пробелами.
    cleaned = raw.replace(" ", " ").replace("\xa0", " ")
    match = re.search(r"(\d[\d ]*(?:[.,]\d+)?)", cleaned)
    if match is None:
        return None
    number = match.group(1).replace(" ", "").replace(",", ".")
    try:
        return float(number)
    except ValueError:
        return None


def parse_french_date(day: str, month: str, year: str) -> str | None:
    """«18 septembre 2026» -> ISO-строка, как её ждёт `filters.to_date`."""
    number = FRENCH_MONTHS.get(month.strip().lower())
    if number is None:
        return None
    try:
        moment = datetime(int(year), number, int(day), tzinfo=timezone.utc)
    except ValueError:
        return None
    return moment.isoformat()


def parse_seller_location(raw: str) -> tuple[str | None, str | None, str | None]:
    """Строку адреса -> (локация целиком, департамент, страна).

    «71430 Saint Aubin en Charollais - France (Saône-et-Loire)»
      -> (вся строка, «Saône-et-Loire», «France»)

    Страна нужна для фильтра по стране, департамент — для карточки. Департамент
    сайт печатает в скобках не всегда, страна же стоит после последнего « - »,
    поэтому режем именно по нему: в названиях городов дефисы встречаются часто
    («Brienne-le-Château»), но без пробелов вокруг.
    """
    text = re.sub(r"\s+", " ", raw).strip()
    if not text:
        return None, None, None

    body = text.split("(")[0].strip()
    parts = [part.strip() for part in body.split(" - ") if part.strip()]
    country = parts[-1] if len(parts) > 1 else None

    match = LOCATION_RE.match(text)
    department = None
    if match is not None:
        department = (match.group(4) or "").strip() or None
    return text, department, country


def _parse_seller(tree: HTMLParser) -> Seller | None:
    block = tree.css_first("a.user_grey_block")
    if block is None:
        return None

    href = (block.attributes.get("href") or "").strip()
    # /membre/<slug> — обычный аккаунт, /<slug> — витрина с отдельной страницей.
    seller_id = href.rsplit("/", 1)[-1] if href else ""
    if not seller_id:
        return None

    infos = block.css_first(".user_infos")
    # Строки лежат плоско внутри <span>; сам .user_infos брать нельзя —
    # его текст это всё содержимое блока разом.
    lines = [_text(node) for node in (infos.css("span > div") if infos else [])]
    lines = [line for line in lines if line]

    # `<div class="text-rounded">Pro</div>` — метка профессионального аккаунта.
    # Ставит её сам сайт, поэтому это единственный честный признак типа продавца:
    # ни адрес профиля, ни наличие витрины на тип аккаунта не указывают.
    is_pro = any(_text(node).casefold() == "pro" for node in block.css(".text-rounded"))

    name = lines[0] if lines else None
    active = 1
    location_raw = ""
    for line in lines[1:]:
        found = SELLER_ADS_RE.search(line)
        if found:
            active = int(found.group(1))
        elif "-" in line or re.match(r"^\d{4,5}\b", line):
            location_raw = line

    location, _department, _country = parse_seller_location(location_raw)
    avatar = block.css_first("img")
    avatar_url = (avatar.attributes.get("src") or "") if avatar is not None else ""
    if avatar_url.startswith("/"):
        avatar_url = BASE_URL + avatar_url

    return Seller(
        seller_id=seller_id,
        name=name,
        # Сайт пишет «N annonces» только когда объявлений больше одного;
        # его отсутствие означает, что у продавца ровно это объявление.
        active_listings=active,
        # Число точное: это не постраничная оценка, а готовый счётчик.
        active_listings_exact=True,
        # Отдельного поля под «профи» нет — используем общий флаг бизнес-аккаунта.
        is_business=is_pro,
        location=location,
        avatar_url=avatar_url or None,
        fetched_at=datetime.now(timezone.utc).isoformat(),
        platform="equirodi",
    )


def _parse_photos(tree: HTMLParser, listing_id: str) -> tuple[str | None, int]:
    """Фотографии объявления. Кадры из YouTube не считаем фотографиями."""
    urls: list[str] = []
    for img in tree.css("img"):
        src = (img.attributes.get("src") or img.attributes.get("data-src") or "").strip()
        if "/images/annonces/" not in src or listing_id not in src:
            continue
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = BASE_URL + src
        if src not in urls:
            urls.append(src)
    return (urls[0] if urls else None), len(urls)


def parse_listing(html: str, url: str) -> Listing:
    """Страница объявления -> `Listing` вместе с продавцом."""
    tree = HTMLParser(html)

    # Строка «Annonce <номер> déposée le <дата>» есть не везде: у жеребцов,
    # постоя и размещения блок `ad_info_line` пустой, дату сайт там не
    # показывает вовсе. Номер в таком случае берём из адреса, а дату
    # оставляем пустой — фильтр по дате сам отсеет такое объявление.
    match = None
    for node in tree.css("p.ad_info_line"):
        match = AD_INFO_RE.search(_text(node))
        if match is not None:
            break

    if match is not None:
        listing_id, day, month, year = match.groups()
        post_date = parse_french_date(day, month, year)
    else:
        listing_id = listing_id_from_url(url)
        post_date = None
    if not listing_id:
        raise ListingParseError(f"не нашёл номер объявления: {url}")

    title_node = tree.css_first("h1")
    # Цена бывает и в <p>, и в <div> — в разделах-магазинах разметка другая.
    price_node = tree.css_first(".price_top")
    price_text = _text(price_node)
    # В `<span>` лежит пометка «Prix ferme» / «Prix à débattre» — не часть цены.
    span = price_node.css_first("span") if price_node is not None else None
    if span is not None:
        price_text = price_text.replace(_text(span), " ")

    seller = _parse_seller(tree)
    photo_url, photo_count = _parse_photos(tree, listing_id)
    _location, department, country = parse_seller_location(
        seller.location or "" if seller else ""
    )

    return Listing(
        listing_id=listing_id,
        title=_text(title_node) or None,
        price=parse_price(price_text),
        category_id=category_from_url(url),
        post_date=post_date,
        location_name=seller.location if seller else None,
        state=department,
        country=country,
        photo_url=photo_url,
        photo_count=photo_count,
        seller=seller,
        platform="equirodi",
    )
