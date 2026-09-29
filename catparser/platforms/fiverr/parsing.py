"""Разбор страницы гига fiverr.com.

Весь разбор держится на двух блоках и живёт **только здесь**: поменяется
вёрстка — чинить нужно один файл.

* `"overview":{"gig":{…},"seller":{…},"categories":{…}}` в состоянии страницы —
  главный источник: заголовок, рейтинг, число отзывов и, что важнее всего,
  **страна продавца** (`seller.countryCode`);
* `<script type="application/ld+json">` с `@type: Product` — цена (`offers`)
  и картинка.

Осторожно с полем `country`: в блоке `fiverr_context` лежит страна **гостя**,
определённая по IP, а не продавца. Их легко перепутать — отсюда отдельный
разбор `overview.seller.countryCode`.

Даты публикации у гига нет вовсе: сайт её не показывает, поэтому фильтра
по дате у этой площадки быть не может.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ...models import Listing, Seller
from ...net.client import PageRejected
from ..base import ListingParseError

BASE_URL = "https://www.fiverr.com"

# Страны продавцов: ISO-3166-2 -> подпись. Поле `countryCode` — стандартный
# код, поэтому список не выдуман, а взят по стандарту: ограничивать его нечем.
#
# Порядок: сначала те, что реально преобладают в выборках (из 24 гигов 10
# пришлось на Пакистан, 6 на Бангладеш, 3 на Индию), дальше по алфавиту.
# Первая страница кнопок — самые частые, остальное листается.
COUNTRIES: dict[str, str] = {
    "PK": "🇵🇰 Пакистан",
    "BD": "🇧🇩 Бангладеш",
    "IN": "🇮🇳 Индия",
    "US": "🇺🇸 США",
    "GB": "🇬🇧 Великобритания",
    "ID": "🇮🇩 Индонезия",
    "NG": "🇳🇬 Нигерия",
    "PH": "🇵🇭 Филиппины",
    "EG": "🇪🇬 Египет",
    "UA": "🇺🇦 Украина",
    "RS": "🇷🇸 Сербия",
    "CA": "🇨🇦 Канада",
    "LK": "🇱🇰 Шри-Ланка",
    "KE": "🇰🇪 Кения",
    "MA": "🇲🇦 Марокко",
    "VN": "🇻🇳 Вьетнам",
    "AR": "🇦🇷 Аргентина",
    "BR": "🇧🇷 Бразилия",
    "TR": "🇹🇷 Турция",
    "PL": "🇵🇱 Польша",
    "DE": "🇩🇪 Германия",
    "FR": "🇫🇷 Франция",
    "ES": "🇪🇸 Испания",
    "IT": "🇮🇹 Италия",
    "NL": "🇳🇱 Нидерланды",
    "RO": "🇷🇴 Румыния",
    "PT": "🇵🇹 Португалия",
    "GR": "🇬🇷 Греция",
    "AU": "🇦🇺 Австралия",
    "AT": "🇦🇹 Австрия",
    "AL": "🇦🇱 Албания",
    "DZ": "🇩🇿 Алжир",
    "AM": "🇦🇲 Армения",
    "BY": "🇧🇾 Беларусь",
    "BE": "🇧🇪 Бельгия",
    "BG": "🇧🇬 Болгария",
    "BA": "🇧🇦 Босния и Герцеговина",
    "HU": "🇭🇺 Венгрия",
    "VE": "🇻🇪 Венесуэла",
    "GE": "🇬🇪 Грузия",
    "DK": "🇩🇰 Дания",
    "DO": "🇩🇴 Доминикана",
    "IL": "🇮🇱 Израиль",
    "JO": "🇯🇴 Иордания",
    "IE": "🇮🇪 Ирландия",
    "KZ": "🇰🇿 Казахстан",
    "CM": "🇨🇲 Камерун",
    "CN": "🇨🇳 Китай",
    "CO": "🇨🇴 Колумбия",
    "CR": "🇨🇷 Коста-Рика",
    "LV": "🇱🇻 Латвия",
    "LT": "🇱🇹 Литва",
    "MY": "🇲🇾 Малайзия",
    "MX": "🇲🇽 Мексика",
    "MD": "🇲🇩 Молдова",
    "NP": "🇳🇵 Непал",
    "NZ": "🇳🇿 Новая Зеландия",
    "NO": "🇳🇴 Норвегия",
    "AE": "🇦🇪 ОАЭ",
    "PE": "🇵🇪 Перу",
    "ZA": "🇿🇦 ЮАР",
    "KR": "🇰🇷 Южная Корея",
    "RU": "🇷🇺 Россия",
    "SG": "🇸🇬 Сингапур",
    "SK": "🇸🇰 Словакия",
    "SI": "🇸🇮 Словения",
    "TH": "🇹🇭 Таиланд",
    "TN": "🇹🇳 Тунис",
    "UZ": "🇺🇿 Узбекистан",
    "UY": "🇺🇾 Уругвай",
    "FI": "🇫🇮 Финляндия",
    "HR": "🇭🇷 Хорватия",
    "CZ": "🇨🇿 Чехия",
    "CL": "🇨🇱 Чили",
    "CH": "🇨🇭 Швейцария",
    "SE": "🇸🇪 Швеция",
    "LK2": "",
    "EE": "🇪🇪 Эстония",
    "ET": "🇪🇹 Эфиопия",
    "JP": "🇯🇵 Япония",
    "GH": "🇬🇭 Гана",
    "UG": "🇺🇬 Уганда",
    "TZ": "🇹🇿 Танзания",
    "ZW": "🇿🇼 Зимбабве",
    "MK": "🇲🇰 Северная Македония",
    "ME": "🇲🇪 Черногория",
    "AZ": "🇦🇿 Азербайджан",
    "KG": "🇰🇬 Киргизия",
    "MM": "🇲🇲 Мьянма",
    "KH": "🇰🇭 Камбоджа",
    "SY": "🇸🇾 Сирия",
    "IQ": "🇮🇶 Ирак",
    "LB": "🇱🇧 Ливан",
    "SA": "🇸🇦 Саудовская Аравия",
    "QA": "🇶🇦 Катар",
    "KW": "🇰🇼 Кувейт",
    "BH": "🇧🇭 Бахрейн",
    "OM": "🇴🇲 Оман",
    "YE": "🇾🇪 Йемен",
    "SD": "🇸🇩 Судан",
    "SN": "🇸🇳 Сенегал",
    "CI": "🇨🇮 Кот-д’Ивуар",
    "BJ": "🇧🇯 Бенин",
    "RW": "🇷🇼 Руанда",
    "ZM": "🇿🇲 Замбия",
    "EC": "🇪🇨 Эквадор",
    "BO": "🇧🇴 Боливия",
    "PY": "🇵🇾 Парагвай",
    "GT": "🇬🇹 Гватемала",
    "HN": "🇭🇳 Гондурас",
    "SV": "🇸🇻 Сальвадор",
    "NI": "🇳🇮 Никарагуа",
    "JM": "🇯🇲 Ямайка",
    "TT": "🇹🇹 Тринидад и Тобаго",
    "CY": "🇨🇾 Кипр",
    "MT": "🇲🇹 Мальта",
    "IS": "🇮🇸 Исландия",
    "LU": "🇱🇺 Люксембург",
}
COUNTRIES.pop("LK2", None)

# Адрес гига: /<пользователь>/<слаг>. Идентификатором служит их пара —
# она уникальна, стабильна и позволяет собрать адрес обратно.
GIG_URL_RE = re.compile(r"fiverr\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_-]+)")

# Начало блока состояния страницы с гигом, продавцом и категориями.
# Якорь обязан включать `"gig"`: слово `overview` встречается на странице
# шесть раз, и первые вхождения — это строки перевода интерфейса
# (`"overview":"Overview"`), а не данные гига.
OVERVIEW_RE = re.compile(r'"overview"\s*:\s*(\{\s*"gig"\s*:)')

# Границы блока ищутся по балансу скобок, а не регуляркой: объекты вложенные
# (`categories` содержит три подобъекта), и нежадный шаблон обрывал их.

JSON_LD_RE = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S
)


# `"seller_online":false` на витрине продавца. Единственный разрешённый
# источник статуса: сама страница гига его не содержит, а AJAX-маршрут
# `/users/:username/is_online` запрещён robots.txt.
SELLER_ONLINE_RE = re.compile(r'"seller_online"\s*:\s*(true|false)')


def parse_seller_online(html: str) -> bool | None:
    """Статус сети с витрины продавца; None — если однозначного ответа нет."""
    values = set(SELLER_ONLINE_RE.findall(html))
    if len(values) != 1:
        return None
    return values.pop() == "true"


def check_gig_page(html: str) -> None:
    """Проверка для HTTP-клиента: это действительно страница гига."""
    if '"overview"' not in html and "application/ld+json" not in html:
        raise PageRejected("на странице нет блока гига")


def listing_id_from_url(url: str) -> str | None:
    """`/michael7878/master-your-song` -> `michael7878/master-your-song`."""
    match = GIG_URL_RE.search(url)
    return f"{match.group(1)}/{match.group(2)}" if match else None


def keyword_matches(url: str, phrase: str) -> bool:
    """Есть ли поисковая фраза в адресе гига.

    Адрес — это слаг заголовка, поэтому поиск по нему равнозначен поиску
    по названию услуги. Собственный поиск сайта (`/search/`) запрещён
    robots.txt, и это единственный разрешённый способ искать по словам.

    Фраза из нескольких слов означает «встречаются все слова», порядок
    не важен: в слагах они разделены дефисами.
    """
    haystack = url.lower()
    words = [word for word in re.split(r"[\s,]+", phrase.lower().strip()) if word]
    return all(word in haystack for word in words) if words else True


def _balanced_object(text: str, start: int) -> str | None:
    """Вырезать JSON-объект целиком, считая фигурные скобки.

    `start` указывает на открывающую скобку. Скобки внутри строк и экранирование
    учитываются, иначе адрес с `{` в описании оборвал бы разбор.
    """
    depth = 0
    in_string = escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def parse_overview(html: str) -> dict[str, Any]:
    """Блок `overview` со страницы гига: гиг, продавец, категории."""
    match = OVERVIEW_RE.search(html)
    if match is None:
        return {}
    chunk = _balanced_object(html, match.start(1))
    if chunk is None:
        return {}
    try:
        data = json.loads(chunk)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _json_ld_product(html: str) -> dict[str, Any]:
    """Блок schema.org с товаром; пустой словарь, если его нет."""
    for raw in JSON_LD_RE.findall(html):
        try:
            data = json.loads(re.sub(r"[\x00-\x1f]", " ", raw))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Product":
            return data
    return {}


def _price(offers: Any) -> float | None:
    """Нижняя граница вилки: у гига несколько пакетов услуг."""
    if not isinstance(offers, dict):
        return None
    raw = offers.get("lowPrice") or offers.get("price")
    try:
        return float(str(raw))
    except (TypeError, ValueError):
        return None


def parse_gig(html: str, url: str) -> Listing:
    """Страница гига -> `Listing` вместе с продавцом."""
    listing_id = listing_id_from_url(url)
    if not listing_id:
        raise ListingParseError(f"не разобрал адрес гига: {url}")

    overview = parse_overview(html)
    gig = overview.get("gig") or {}
    seller = overview.get("seller") or {}
    categories = overview.get("categories") or {}
    if not gig and not seller:
        raise ListingParseError(f"не нашёл блок гига: {url}")

    product = _json_ld_product(html)
    username = seller.get("username") or listing_id.split("/", 1)[0]
    category = (categories.get("subCategory") or categories.get("category") or {})

    return Listing(
        listing_id=listing_id,
        title=gig.get("title") or product.get("name") or None,
        price=_price(product.get("offers")),
        category_id=category.get("slug") or None,
        category_path=(categories.get("category") or {}).get("name") or None,
        description=product.get("description") or None,
        # Даты публикации у гига нет — сайт её не показывает.
        post_date=None,
        # Страна продавца, а не гостя: ISO-код из блока продавца.
        country=seller.get("countryCode") or None,
        # В карточке показываем страну человеку понятной подписью: своей
        # локации у гига нет, а ISO-код сам по себе ничего не говорит.
        location_name=COUNTRIES.get(
            seller.get("countryCode") or "", seller.get("countryCode") or ""
        )
        or None,
        photo_url=product.get("image") or seller.get("profilePhoto") or None,
        photo_count=1 if product.get("image") else 0,
        seller=Seller(
            seller_id=username,
            name=username,
            # Отзывы и рейтинг сайт считает по гигу, а не по продавцу,
            # но для фильтра «кол-во комментариев» это та же величина.
            reviews_count=int(gig.get("ratingsCount") or 0),
            rating_avg=float(gig["rating"]) if gig.get("rating") is not None else None,
            # `isPro` — платный статус продавца, ближайший аналог «фирмы».
            is_business=bool(seller.get("isPro")),
            location=seller.get("countryCode") or None,
            avatar_url=seller.get("profilePhoto") or None,
            fetched_at="",
            platform="fiverr",
        ),
        source_url=url,
        platform="fiverr",
    )
