"""Площадка laendleanzeiger.at — бесплатные объявления Форарльберга (Австрия).

**Лента — это карты сайта.** У каждого раздела своя карта объявлений
(`sitemap-laendleanzeiger-articles-by-category-<Раздел>-1.xml`), всего ~33 000
объявлений в одиннадцати разделах. Поиск сайта (`/Search/`) запрещён robots.txt,
поэтому карта — единственный разрешённый способ получить ленту, и заодно самый
дешёвый: одна загрузка вместо тысяч запросов к страницам разделов.

**Порядок в карте произвольный.** Ни по дате, ни по номеру: даты соседних
записей скачут (14.09, 23.09, 18.09, 02.09…). `<lastmod>` брать за дату нельзя —
это дата создания, а сайт автоматически переиздаёт объявления, и на выборке
из 16 она совпала с реальной датой публикации лишь у четырёх. Поэтому
`feed_sorted_by_date = False`: ранний выход по дате отбрасывал бы свежее.

**Продавец собирается из двух мест.** На странице объявления есть имя и тип
аккаунта (`Person` или `Organization` в schema.org), а число объявлений и дата
регистрации — только в профиле `/user-profile-<id>`, который robots.txt
разрешает. Отсюда второй запрос на продавца; повторно он не нужен —
оркестратор кэширует профили в базе.

**География одна.** Сайт вырос из объявлений Форарльберга и тот преобладает,
но выдача не ограничена им: в выборках попадались Вена, Зальцбург, Каринтия,
Нижняя и Верхняя Австрия, Бургенланд. Отдельных лент по землям нет, а регион
виден только на странице объявления, поэтому точка поиска одна и шага «город»
в мастере нет.

**Часть объявлений живёт на поддомене** `erotik.laendleanzeiger.at` (раздел
«Эротика»). Клиент качает robots.txt для каждого хоста отдельно, так что
правила поддомена проверяются его собственными.

**Вёрстка объявления бывает двух видов.** У товаров есть schema.org и блок
продавца; у объявлений в «Знакомствах» нет ни того, ни другого — они
анонимные, ссылки на профиль там не бывает вовсе. Поэтому признаком страницы
объявления служит аналитический блок (`adId`), а не schema.org: иначе весь
раздел уходил в повторы.
"""

from __future__ import annotations

import logging
import threading
import urllib.parse
from dataclasses import replace
from typing import ClassVar

from ...models import FeedTile, Listing, SearchLocation, Seller

from ...net.client import Blocked, HttpClient
from ...taxonomy import Category, Taxonomy
from ..base import ListingParseError, Platform
from .categories import SITEMAP_NAMES, build_taxonomy, normalize, parent_of
from .parsing import (
    BASE_URL,
    ProfileUnavailable,
    check_ad_page,
    parse_listing,
    parse_profile,
    parse_sitemap,
)

log = logging.getLogger(__name__)

# Имя файла карты объявлений раздела. Пробелы и умляуты в названии кодируются.
SITEMAP_TEMPLATE = (
    BASE_URL + "/Sitemaps/sitemap-laendleanzeiger-articles-by-category-{name}-1.xml"
)

# Сколько объявлений считать одной «страницей» ленты: нарезаем мы, а не сайт.
PAGE_SIZE = 44

# Единственная точка поиска: выдача не делится по географии.
WHOLE_SITE = SearchLocation(
    zip_code="AT",
    # Не «Форарльберг»: он преобладает, но в выборке попадались Вена,
    # Зальцбург, Каринтия, Нижняя и Верхняя Австрия, Бургенланд.
    city="Австрия (весь сайт)",
    state="AT",
    latitude=47.25,
    longitude=9.9,
)


class Laendleanzeiger(Platform):
    """Реализация протокола площадки для laendleanzeiger.at."""

    key: ClassVar[str] = "laendleanzeiger"
    title: ClassVar[str] = "🇦🇹 Ländleanzeiger"
    # Потолок задаёт размер самой большой карты: 13 570 / 44 ≈ 309.
    # Берём с запасом — лишние страницы просто вернут пустой список.
    max_pages: ClassVar[int] = 400
    # Продаж и отзывов сайт не показывает, доставки у частных объявлений нет,
    # география одна — эти шаги мастера не предлагаются.
    supported_filters: ClassVar[frozenset[str]] = frozenset(
        {
            "categories", "registered", "listings", "seller_type",
            "published", "limit", "preset",
        }
    )
    # Порядок в карте произвольный — обрывать ленту по дате нельзя.
    feed_sorted_by_date: ClassVar[bool] = False
    # В профиле стоит готовое число объявлений, а не оценка: потолка нет.
    max_listings_limit: ClassVar[int | None] = None
    currency: ClassVar[str] = "€"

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
            html_guard=check_ad_page,
        )
        # Карты разделов качаются по одной, по мере надобности, и делятся
        # между рабочими потоками — отсюда лок.
        self._feeds: dict[str, list[tuple[str, str, str]]] = {}
        self._urls: dict[str, str] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self.client.close()

    @property
    def stats(self) -> dict[str, int]:
        return self.client.stats

    # -- категории -----------------------------------------------------------

    def taxonomy(self, force_refresh: bool = False) -> Taxonomy:
        """Разделы сайта. Список зашит в коде, сеть не нужна."""
        return build_taxonomy()

    def resolve_category(self, taxonomy: Taxonomy, key: str) -> Category:
        return taxonomy.get(normalize(key))

    # -- география -----------------------------------------------------------

    @classmethod
    def locations(cls) -> list[SearchLocation]:
        """Точка поиска одна: выдача не привязана к карте."""
        return [WHOLE_SITE]

    @classmethod
    def find_location(cls, key: str) -> SearchLocation:
        return WHOLE_SITE

    def use_location(self, location: SearchLocation) -> None:
        """Переключать нечего — сайт отдаёт весь Форарльберг сразу."""

    # -- адреса --------------------------------------------------------------

    @classmethod
    def listing_url(cls, listing_id: str) -> str:
        """Из одного хеша адрес не собрать: в нём обязательны раздел и слаг.

        Поэтому ссылка берётся из карты сайта и хранится в `Listing.source_url`.
        """
        return ""

    @classmethod
    def seller_url(cls, seller_id: str) -> str:
        return f"{BASE_URL}/user-profile-{seller_id}"

    # -- данные --------------------------------------------------------------

    def _feed(self, section: str) -> list[tuple[str, str, str]]:
        """Карта объявлений раздела. Качается один раз за прогон."""
        with self._lock:
            cached = self._feeds.get(section)
            if cached is not None:
                return cached

        name = SITEMAP_NAMES.get(section)
        if name is None:
            return []
        url = SITEMAP_TEMPLATE.format(name=urllib.parse.quote(name))
        # guard=False: проверка рассчитана на страницу объявления, а это XML.
        entries = parse_sitemap(self.client.get_text(url, guard=False))

        with self._lock:
            self._feeds[section] = entries
            for listing_id, _section, listing_url in entries:
                self._urls[listing_id] = listing_url
        log.info("раздел %s: %d объявлений в карте", section, len(entries))
        return entries

    def feed_page(
        self, category: Category, page: int, condition: str | None = None
    ) -> list[FeedTile]:
        """Срез карты объявлений. Пустой список — раздел кончился.

        Карты бывают только по верхнему уровню, поэтому для подраздела
        берётся карта его раздела и отбирается по адресу: подраздел стоит
        в пути вторым сегментом, и лишних запросов это не стоит.
        """
        section = parent_of(category.id)
        entries = self._feed(section)
        if category.id != section:
            needle = f"/anzeigen/{category.id}/"
            entries = [item for item in entries if needle in item[2]]
        chunk = entries[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        return [FeedTile(listing_id=listing_id) for listing_id, _, _ in chunk]

    def fetch_listing(self, listing_id: str) -> Listing:
        url = self._urls.get(listing_id)
        if not url:
            raise ListingParseError(
                f"объявления {listing_id} нет в картах сайта — снято с публикации"
            )
        return parse_listing(self.client.get_text(url), url)

    def fetch_seller(self, seller_id: str, known: Seller | None = None) -> Seller | None:
        """Дочитать профиль: число объявлений, регистрацию, последний вход.

        `/user-profile-<id>` robots.txt разрешает, в отличие от `/firma/`.

        Возвращается не «профиль вместо заготовки», а заготовка, дополненная
        профилем: типа аккаунта в профиле нет вовсе, а имя там сайт печатает
        усечённым («Tr» вместо «Trr»). Заменять ими данные со страницы
        объявления было бы ухудшением.
        """
        try:
            # guard=False: у профиля своя вёрстка, без блока объявления.
            html = self.client.get_text(self.seller_url(seller_id), guard=False)
            profile = parse_profile(html, seller_id)
        except (ProfileUnavailable, Blocked) as exc:
            log.debug("профиль %s не прочитан: %s", seller_id, exc)
            return None

        if known is None:
            return profile
        merged = replace(
            known,
            active_listings=profile.active_listings,
            active_listings_exact=profile.active_listings_exact,
            joined=profile.joined,
            last_active=profile.last_active,
            location=profile.location or known.location,
            fetched_at=profile.fetched_at,
        )
        if not merged.name:
            merged.name = profile.name
        return merged
