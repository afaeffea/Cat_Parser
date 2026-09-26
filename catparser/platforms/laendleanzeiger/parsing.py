"""Разбор разметки laendleanzeiger.at: карта объявлений, объявление, профиль.

Сайт отдаёт обычный server-side HTML. Весь разбор держится на селекторах и
живёт **только здесь**: поменяется вёрстка — чинить нужно один файл.

Что откуда берётся (проверено на живых страницах):

* `<script type="application/ld+json">` — название, описание, фотографии, цена
  в евро и продавец: `offers.seller.@type` равен `Person` или `Organization`,
  и это единственный признак, отличающий частника от фирмы. В блоке попадаются
  сырые переводы строк, из-за которых обычный `json.loads` падает, — поэтому
  управляющие символы вычищаются перед разбором;
* `'adReleaseDate': '2026-09-14'` в аналитическом блоке — дата публикации.
  Брать `<lastmod>` из карты сайта нельзя: там дата **создания**, а сайт
  автоматически переиздаёт объявления (`adWithAutoRepost`), и на выборке из 16
  объявлений эти даты совпали лишь у четырёх;
* `<div class="row detail-info">` — регион и город ссылками `a.maincolor`,
  рядом дата в формате `14.09.2026 16:21`;
* `<a href="/user-profile-24079999">` — идентификатор продавца. Число его
  объявлений и дата регистрации есть только в профиле, поэтому за ними
  нужен отдельный запрос (`/user-profile-<id>` robots.txt разрешает).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from html import unescape
from typing import Any

from selectolax.parser import HTMLParser, Node

from ...models import Listing, Seller
from ...net.client import PageRejected
from ..base import ListingParseError

BASE_URL = "https://www.laendleanzeiger.at"

# Адрес объявления: /anzeigen/<путь категорий>/anzeige/<слаг>/<хеш>.html
#
# Путь бывает любой глубины: у «Животных» это два сегмента, у «Авто и мото» —
# до пяти (`auto-motorrad/automarkt/reifen-und-felgen/alufelgen`). Жёсткие два
# сегмента отсекали почти всё: из 2805 объявлений раздела проходило шесть.
AD_URL_RE = re.compile(r"/anzeigen/(.+?)/anzeige/([^/]+)/([0-9a-z]+)\.html")

JSON_LD_RE = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S
)

# Аналитический блок страницы: 'adReleaseDate': '2026-09-14'
ANALYTICS_RE = re.compile(r"'(\w+)'\s*:\s*'([^']*)'")

# «14.09.2026 16:21» рядом с местом публикации.
DATE_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")

PROFILE_RE = re.compile(r"/user-profile-(\d+)")


class ProfileUnavailable(RuntimeError):
    """Профиль продавца не открылся: удалён или закрыт."""


def check_ad_page(html: str) -> None:
    """Проверка для HTTP-клиента: это действительно страница объявления.

    Играет ту же роль, что `__NEXT_DATA__` у OfferUp, — отличает нормальный
    ответ от заглушки, капчи или страницы «объявление снято».
    """
    # Маркером служит аналитический блок: он есть у обеих вёрсток. Требовать
    # schema.org или блок продавца нельзя — у объявлений в «Знакомствах» нет
    # ни того, ни другого, и они уходили в три бессмысленных повтора.
    if "adId" not in html and "user-profile-name" not in html:
        raise PageRejected("на странице нет блока объявления")


def listing_id_from_url(url: str) -> str | None:
    """Идентификатор объявления — хеш в конце адреса."""
    match = AD_URL_RE.search(url)
    return match.group(3) if match else None


def category_path(url: str) -> list[str]:
    """Путь категорий объявления от раздела к самому узкому подразделу."""
    match = AD_URL_RE.search(url)
    return match.group(1).split("/") if match else []


def category_from_url(url: str) -> str | None:
    """Раздел верхнего уровня — им размечаются объявления в кэше."""
    path = category_path(url)
    return path[0] if path else None


# Одна запись карты: адрес и дата последнего изменения.
SITEMAP_ENTRY_RE = re.compile(
    r"<loc>\s*([^<\s]+)\s*</loc>\s*(?:<lastmod>\s*([^<\s]+)\s*</lastmod>)?", re.S
)


def parse_sitemap(xml: str) -> list[tuple[str, str, str]]:
    """Разобрать карту объявлений в список `(id, раздел, адрес)`.

    **Сортируется по `<lastmod>` от новых к старым.** В самой карте порядок
    произвольный, и без сортировки фильтр «дата публикации от сегодня» не
    находил ничего: 88 проверенных объявлений шли вперемешку по датам.
    После сортировки в первых 30 записях 22 объявления оказались не старше
    двух дней.

    `lastmod` — дата создания, а не публикации: сайт переиздаёт объявления,
    и у поднятого старого дата публикации свежая при старом `lastmod`.
    Поэтому порядок приблизительный, и ранний выход по дате всё равно
    не включаем (`feed_sorted_by_date = False`) — иначе поднятые объявления
    отсекались бы.
    """
    rows: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    for url, lastmod in SITEMAP_ENTRY_RE.findall(xml):
        match = AD_URL_RE.search(url)
        if match is None:
            continue
        listing_id = match.group(3)
        if listing_id in seen:
            continue
        seen.add(listing_id)
        rows.append((lastmod or "", listing_id, match.group(1).split("/")[0], url))

    rows.sort(key=lambda row: row[0], reverse=True)
    return [(listing_id, section, url) for _lastmod, listing_id, section, url in rows]


def _text(node: Node | None) -> str:
    return re.sub(r"\s+", " ", node.text()).strip() if node is not None else ""


def parse_json_ld(html: str) -> dict[str, Any]:
    """Достать блок schema.org. Пустой словарь, если его нет или он битый."""
    match = JSON_LD_RE.search(html)
    if match is None:
        return {}
    # В описании попадаются сырые переводы строк и табуляции — для JSON это
    # недопустимые управляющие символы, поэтому заменяем их пробелами.
    cleaned = re.sub(r"[\x00-\x1f]", " ", match.group(1))
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def parse_analytics(html: str) -> dict[str, str]:
    """Пары из аналитического блока страницы.

    Значения приходят с HTML-сущностями (`K&#228;rnten`), поэтому
    раскодируются здесь — иначе они утекли бы в карточку и в выгрузку.
    """
    start = html.find("adReleaseDate")
    if start < 0:
        start = html.find("adId")
    if start < 0:
        return {}
    window = html[max(0, start - 1500) : start + 1500]
    return {key: unescape(value) for key, value in ANALYTICS_RE.findall(window)}


def parse_price(offers: Any) -> float | None:
    """Цена из `offers.price`. Ноль сайт ставит объявлениям «бесплатно»."""
    if not isinstance(offers, dict):
        return None
    raw = str(offers.get("price") or "").strip()
    if not raw:
        return None
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        return None


def parse_german_date(raw: str) -> str | None:
    """«14.09.2026» -> ISO-строка, как её ждёт `filters.to_date`."""
    match = DATE_RE.search(raw or "")
    if match is None:
        return None
    day, month, year = match.groups()
    try:
        return datetime(int(year), int(month), int(day), tzinfo=timezone.utc).isoformat()
    except ValueError:
        return None


def parse_iso_date(raw: str) -> str | None:
    """«2026-09-14» из аналитики -> ISO-строка."""
    try:
        moment = datetime.strptime((raw or "").strip(), "%Y-%m-%d")
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc).isoformat()


def _photos(data: dict[str, Any]) -> tuple[str | None, int]:
    images = data.get("image")
    if isinstance(images, dict):
        images = [images]
    urls: list[str] = []
    for item in images or []:
        if isinstance(item, dict):
            url = item.get("contentUrl") or item.get("url")
        else:
            url = item
        if isinstance(url, str) and url and url not in urls:
            urls.append(url)
    return (urls[0] if urls else None), len(urls)


def _location(tree: HTMLParser) -> str | None:
    """«Vorarlberg, Dornbirn» — регион и город из строки под заголовком."""
    block = tree.css_first("div.detail-info")
    if block is None:
        return None
    parts = [_text(node) for node in block.css("a.maincolor")]
    parts = [part for part in parts if part]
    return ", ".join(parts) or None


def parse_listing(html: str, url: str) -> Listing:
    """Страница объявления -> `Listing` вместе с заготовкой продавца.

    Продавец здесь неполный: имя и тип аккаунта есть, а число объявлений и
    дата регистрации лежат в профиле. Пустой `fetched_at` — знак оркестратору,
    что профиль нужно дочитать (`Platform.fetch_seller`).
    """
    listing_id = listing_id_from_url(url)
    if not listing_id:
        raise ListingParseError(f"не разобрал номер объявления из адреса: {url}")

    tree = HTMLParser(html)
    data = parse_json_ld(html)
    analytics = parse_analytics(html)

    title = unescape(str(data.get("name") or "")).strip() or _text(tree.css_first("h1"))
    description = unescape(str(data.get("description") or "")).strip() or None

    # Дата публикации: сначала аналитика (машинный формат), затем строка рядом
    # с местом — на случай, если аналитический блок уберут.
    post_date = parse_iso_date(analytics.get("adReleaseDate", ""))
    if post_date is None:
        info = tree.css_first("div.detail-info")
        post_date = parse_german_date(_text(info))

    photo_url, photo_count = _photos(data)
    if not photo_count and analytics.get("adPicturesNumber", "").isdigit():
        photo_count = int(analytics["adPicturesNumber"])

    return Listing(
        listing_id=listing_id,
        title=title or None,
        price=parse_price(data.get("offers")),
        category_id=category_from_url(url),
        description=description,
        post_date=post_date,
        location_name=_location(tree),
        state=analytics.get("adRegion") or None,
        country="Österreich",
        photo_url=photo_url,
        photo_count=photo_count,
        seller=_parse_seller_stub(tree, data),
        source_url=url,
        platform="laendleanzeiger",
    )


def _parse_seller_stub(tree: HTMLParser, data: dict[str, Any]) -> Seller | None:
    """Продавец в том объёме, в каком он есть на странице объявления."""
    link = tree.css_first("h2.user-profile-name a") or tree.css_first(
        "a.btn-profile-page"
    )
    href = (link.attributes.get("href") or "") if link is not None else ""
    match = PROFILE_RE.search(href)
    if match is None:
        # Часть объявлений идёт без ссылки на профиль — фирменные размещения,
        # чей раздел `/firma/` закрыт robots.txt. Продавца у них не достать.
        return None

    seller = data.get("offers", {}).get("seller") if isinstance(data.get("offers"), dict) else None
    name = None
    is_business = False
    if isinstance(seller, dict):
        name = unescape(str(seller.get("name") or "")).strip() or None
        is_business = seller.get("@type") == "Organization"
    if not name:
        name = _text(link) or None

    avatar = tree.css_first("div.user-profile-avatar img")
    return Seller(
        seller_id=match.group(1),
        name=name,
        is_business=is_business,
        # Телефон, подтверждённый сайтом, — единственная его отметка о проверке.
        is_verified="Verifizierte Nummer" in tree.html,
        avatar_url=(avatar.attributes.get("src") if avatar is not None else None),
        # Числа объявлений на странице объявления нет: оно живёт в профиле.
        # Ноль здесь означает «не знаем», поэтому помечаем как неточное —
        # иначе фильтр «не больше N» пропустил бы такого продавца, приняв
        # неизвестность за ноль. Профиль поставит точное значение.
        active_listings=0,
        active_listings_exact=False,
        # Пусто — знак оркестратору, что профиль нужно дочитать.
        fetched_at="",
        platform="laendleanzeiger",
    )


def parse_profile(html: str, seller_id: str) -> Seller:
    """Страница `/user-profile-<id>` -> продавец с числом объявлений и датами.

    Метаданные лежат парами «подпись / значение», поэтому читаются по меткам,
    а не по порядку: сайт может добавить строку и сдвинуть остальные.
    """
    tree = HTMLParser(html)
    # Снятый профиль сайт отдаёт страницей-заглушкой с кодом 200, и разобрать
    # её как продавца легко: получится «Fehler 404!» с нулём объявлений,
    # который пройдёт фильтр «мало объявлений». Поэтому проверяем явно.
    if "user-meta-label" not in html or "Fehler 404" in html:
        raise ProfileUnavailable(f"профиль {seller_id} недоступен")

    meta: dict[str, str] = {}
    for label in tree.css("div.user-meta-label"):
        value = label.next
        while value is not None and "user-meta-value" not in (
            value.attributes.get("class") or ""
        ):
            value = value.next
        if value is not None:
            meta[_text(label).casefold()] = _text(value)

    def by_label(*names: str) -> str:
        for key, value in meta.items():
            if any(name in key for name in names):
                return value
        return ""

    listings = by_label("anzeigen")
    location = tree.css_first("div.text-center.mb-4")

    return Seller(
        seller_id=seller_id,
        name=_text(tree.css_first("h1")) or None,
        active_listings=int(listings) if listings.isdigit() else 0,
        # Сайт печатает готовое число, а не оценку по страницам, — оно точное.
        active_listings_exact=True,
        joined=parse_german_date(by_label("registriert")),
        last_active=parse_german_date(by_label("letztes login", "login")),
        location=_text(location) or None,
        fetched_at=datetime.now(timezone.utc).isoformat(),
        platform="laendleanzeiger",
    )
