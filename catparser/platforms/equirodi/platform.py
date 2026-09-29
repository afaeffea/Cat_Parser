"""Площадка equirodi.com.

Устроена принципиально иначе, чем OfferUp, и вот почему.

**Лента — это карта сайта.** Разрешённые robots.txt страницы разделов
(`/annonces/<раздел>.htm`) отдают 25 объявлений и не листаются: ни `page=`,
ни `order=` они не понимают, а нормальный поиск `/recherche/` запрещён. Зато
`sitemap-classified-ads.xml` — тоже разрешённый — содержит **все** объявления
сайта (на момент написания 12 626) вместе с разделом и идентификатором. Одна
загрузка этого файла заменяет тысячи запросов к страницам разделов, поэтому
лента собирается из него, а «страница» — просто срез списка.

**Порядок — по убыванию идентификатора**, то есть от недавно созданных к старым
(проверено: 12 625 пар из 12 625 идут строго по убыванию). Это близко к порядку
по свежести, но не равно ему: старое объявление могут поднять, и тогда его дата
публикации будет свежей при старом идентификаторе. Поэтому
`feed_sorted_by_date = False` — ранний выход по дате здесь врал бы.

**География не задаётся запросом.** Cookie с точкой на карте, как у OfferUp,
здесь нет: сайт отдаёт объявления всех стран сразу. Регион известен только со
страницы объявления, так что область поиска — не обход точек, а обычный фильтр,
и точка поиска у площадки одна.

**Продавец виден на странице объявления** — имя, число его объявлений и регион.
Профиль (`/membre/`) открывать не нужно и нельзя: он запрещён robots.txt.
"""

from __future__ import annotations

import logging
import threading
from typing import ClassVar

from ...models import FeedTile, Listing, SearchLocation, Seller
from ...net.client import HttpClient
from ...taxonomy import Category, Taxonomy
from ..base import ListingParseError, Platform
from .categories import build_taxonomy, normalize
from .parsing import (
    BASE_URL,
    check_ad_page,
    parse_listing,
    parse_sitemap,
)

log = logging.getLogger(__name__)

SITEMAP_URL = f"{BASE_URL}/sitemap-classified-ads.xml"

# Сколько объявлений считать одной «страницей» ленты. Число произвольное:
# лента нарезается нами, а не сайтом. Держим близким к OfferUp (~44), чтобы
# оркестратор отдавал результаты такими же порциями.
PAGE_SIZE = 44

# Минимальная пауза между стартами запросов именно для этого сайта. При 0.3 с
# он заметно чаще обрывает соединение («Server disconnected», «incomplete
# chunked read»): ретраи это вытягивают, но каждый обрыв стоит лишнего запроса
# и пары секунд ожидания. На 0.5 с контрольный прогон 10 объявлений прошёл без
# единого повтора и в один поток, и в четыре — эпизодические обрывы всё равно
# бывают, но заметно реже. Более быстрый темп здесь не принимаем.
MIN_DELAY = 0.5

# Единственная точка поиска: сайт не делит выдачу по географии.
WHOLE_SITE = SearchLocation(
    zip_code="FR",
    # Не «Франция»: сайт отдаёт все страны сразу, и в выборке попадались
    # Люксембург и Марокко. Сузить выдачу по стране через разрешённые
    # маршруты нельзя — страна видна только на странице объявления.
    city="Все страны сайта",
    state="FR",
    latitude=46.6,
    longitude=2.4,
)


class Equirodi(Platform):
    """Реализация протокола площадки для equirodi.com."""

    key: ClassVar[str] = "equirodi"
    title: ClassVar[str] = "🐴 Equirodi"
    # Потолок задаёт не сайт, а размер карты объявлений: 12 626 / 44 ≈ 287.
    # Берём с запасом — лишние страницы просто вернут пустой список.
    max_pages: ClassVar[int] = 400
    # Чего на сайте нет: продаж, отзывов, даты регистрации и доставки.
    # Шаги мастера под них не показываются — фильтр, который не работает,
    # хуже отсутствующего.
    supported_filters: ClassVar[frozenset[str]] = frozenset(
        {
            # Шага «city» здесь нет: точка поиска одна, и экран с единственной
            # кнопкой только мешал бы. Географию спрашивает шаг «country».
            "country", "categories", "listings", "seller_type",
            "published", "limit", "preset",
        }
    )
    # Порядок карты — по времени создания объявления, а не по дате публикации:
    # поднятое старое объявление лежит глубоко со свежей датой.
    feed_sorted_by_date: ClassVar[bool] = False
    # «N annonces» — готовый счётчик, а не оценка по страницам: потолка нет.
    max_listings_limit: ClassVar[int | None] = None
    currency: ClassVar[str] = "€"
    # Страны в объявлениях пишутся по-французски; список собран по замерам
    # (~500 объявлений), а не угадан — см. CLAUDE.md.
    countries: ClassVar[dict[str, str]] = {
        "France": "🇫🇷 Франция",
        "Belgique": "🇧🇪 Бельгия",
        "Suisse": "🇨🇭 Швейцария",
        "Espagne": "🇪🇸 Испания",
        "Canada": "🇨🇦 Канада",
        "Luxembourg": "🇱🇺 Люксембург",
        "Maroc": "🇲🇦 Марокко",
    }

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
            delay=max(delay, MIN_DELAY),
            timeout=timeout,
            max_retries=max_retries,
            proxy=proxy,
            respect_robots=respect_robots,
            html_guard=check_ad_page,
        )
        # Карта объявлений: качается один раз за прогон и делится между
        # рабочими потоками, поэтому под локом.
        self._sitemap: dict[str, list[tuple[str, str, str]]] | None = None
        # Номер объявления -> канонический адрес: детали качают из нескольких
        # потоков, перебирать ради каждого 12 тысяч записей незачем.
        self._urls: dict[str, str] = {}
        self._sitemap_lock = threading.Lock()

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
        """Точка поиска одна: выдача сайта не привязана к карте."""
        return [WHOLE_SITE]

    @classmethod
    def find_location(cls, key: str) -> SearchLocation:
        return WHOLE_SITE

    def use_location(self, location: SearchLocation) -> None:
        """Переключать нечего — сайт отдаёт все страны сразу."""

    # -- адреса --------------------------------------------------------------

    @classmethod
    def listing_url(cls, listing_id: str, section: str = "") -> str:
        """Адрес объявления.

        Слаг в конце может быть любым — сайт находит объявление по номеру, —
        а вот раздел обязателен: без верного раздела приходит 404. Поэтому
        раздел берётся из карты сайта и сохраняется в `Listing.source_url`,
        чтобы ссылка пережила перезапуск и попала в выгрузку из кэша.
        """
        if not section:
            return ""
        return f"{BASE_URL}/annonces/{section}/a-{listing_id}.htm"

    @classmethod
    def seller_url(cls, seller_id: str) -> str:
        # `/membre/` запрещён robots.txt: ссылку на профиль не показываем.
        return ""

    # -- данные --------------------------------------------------------------

    def _sections(self) -> dict[str, list[tuple[str, str, str]]]:
        """Карта объявлений, разложенная по разделам. Качается один раз."""
        with self._sitemap_lock:
            if self._sitemap is None:
                # guard=False: проверка рассчитана на страницу объявления,
                # а это XML — до неё доходить не должно.
                xml = self.client.get_text(SITEMAP_URL, guard=False)
                grouped: dict[str, list[tuple[str, str, str]]] = {}
                for listing_id, section, url in parse_sitemap(xml):
                    grouped.setdefault(section, []).append((listing_id, section, url))
                    self._urls[listing_id] = url
                self._sitemap = grouped
                log.info(
                    "карта объявлений: %d шт. в %d разделах",
                    sum(len(items) for items in grouped.values()),
                    len(grouped),
                )
            return self._sitemap

    def feed_page(
        self, category: Category, page: int, condition: str | None = None
    ) -> list[FeedTile]:
        """Срез карты объявлений. Пустой список — раздел кончился."""
        entries = self._sections().get(category.id, [])
        chunk = entries[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        # Заголовок и цена в карте не указаны — они приедут со страницы
        # объявления, как и у OfferUp.
        return [FeedTile(listing_id=listing_id) for listing_id, _, _ in chunk]

    def _url_for(self, listing_id: str) -> str:
        """Канонический адрес объявления из карты сайта."""
        self._sections()  # карта заодно наполняет индекс адресов
        return self._urls.get(listing_id, "")

    def fetch_listing(self, listing_id: str) -> Listing:
        url = self._url_for(listing_id)
        if not url:
            raise ListingParseError(
                f"объявления {listing_id} нет в карте сайта — снято с публикации"
            )
        html = self.client.get_text(url)
        listing = parse_listing(html, url)
        listing.source_url = url
        return listing

    def fetch_seller(self, seller_id: str, known: Seller | None = None) -> Seller | None:
        """Профиль продавца запрещён robots.txt — данных сверх объявления нет."""
        return None
