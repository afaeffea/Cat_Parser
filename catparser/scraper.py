"""Оркестрация обхода: города × категории → лента → детали → фильтр → результат.

Модуль ничего не знает о конкретном сайте: за адреса, гео и разбор страниц
отвечает объект площадки (`platforms.Platform`). Чтобы подключить новый сайт,
править этот файл не нужно.

Обход идёт «по кругу»: сначала первая страница ленты в каждом городе, затем
вторая и так далее. Это даёт три вещи сразу:
  * первые карточки появляются через секунды, а не после полного обхода;
  * охват всей страны, а не одного города (у OfferUp радиус максимум 50 миль,
    общенационального режима у сайта нет — только набор точек);
  * свежесть: лента каждого города отсортирована от новых к старым, поэтому
    первые страницы везде — самые новые объявления.
"""

from __future__ import annotations

import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, Iterator

from .filters import ListingFilter, to_date
from .models import Listing, SearchLocation, Seller
from .platforms import ListingParseError, Platform
from .net.client import Blocked, Challenged
from .storage import Database
from .taxonomy import Category, CategoryError, Taxonomy, expand

log = logging.getLogger(__name__)

# Заглушка для объявлений без даты публикации — они уезжают в конец сортировки.
_EPOCH = date(1970, 1, 1)

# Сколько подряд «слишком старых» объявлений на странице считать признаком того,
# что лента ушла за выбранную дату публикации. Лента отсортирована от свежих
# к старым, но не строго, поэтому обрываем не на первом же, а с запасом.
STALE_STREAK = 25

# Сколько проверок в браузере подряд считать стеной: дальше обход
# бессмысленен, площадка не отдаёт данные роботу.
CHALLENGE_LIMIT = 10


@dataclass
class ScrapeConfig:
    """Параметры одного прогона."""

    categories: list[str]
    locations: list[SearchLocation]
    listing_filter: ListingFilter
    subcategories: bool = False
    max_pages: int = 10
    workers: int = 4
    resume: bool = False
    use_cache: bool = True
    cache_hours: float | None = 24.0
    db_path: str | Path = "offerup.db"
    # Остановиться, как только столько объявлений прошло фильтр. Нужно боту:
    # без этого пришлось бы выкачивать всю категорию ради первых 30 карточек.
    stop_after: int | None = None
    # Потолок на число проверенных объявлений. Страхует от бесконечного обхода,
    # когда фильтры настолько узкие, что не подходит вообще ничего.
    max_checked: int | None = None
    # Состояние товара (NEW, OPEN_BOX, REFURBISHED, USED). Уходит в URL ленты,
    # то есть сайт сам отдаёт только подходящее.
    condition: str | None = None
    # Идентификаторы, которые нужно пропустить (например, уже показанные боту
    # пользователю). Отсеиваются на уровне ленты, до скачивания деталей.
    exclude_ids: set[str] = field(default_factory=set)


@dataclass
class ScrapeStats:
    """Счётчики прогона — то, что печатается в итоговом отчёте."""

    pages: int = 0
    tiles: int = 0
    unique_listings: int = 0
    # checked — сколько объявлений разобрано (и из сети, и из кэша).
    checked: int = 0
    # Пропущено как «уже показанное» — экономия запросов.
    skipped_seen: int = 0
    fetched: int = 0
    from_cache: int = 0
    failed: int = 0
    # Сколько раз площадка потребовала проверку в браузере (антибот).
    # Отдельно от ошибок: это не сбой, а отказ отдавать данные роботу.
    challenged: int = 0
    no_seller: int = 0
    # matched — сколько прошло фильтр всего, passed — сколько реально отдано
    # наружу (с учётом ограничения на город). Лимит считается по passed.
    matched: int = 0
    passed: int = 0
    cities_visited: int = 0
    per_city: dict[str, int] = field(default_factory=dict)


# (что делаем, сколько готово, сколько всего)
ProgressHook = Callable[[str, int, int], None]


class Scraper:
    """Связывает клиент, базу и разбор в один проход."""

    def __init__(
        self,
        platform: Platform,
        database: Database,
        config: ScrapeConfig,
        progress: ProgressHook | None = None,
    ) -> None:
        self.platform = platform
        self.db = database
        self.config = config
        self.progress = progress
        self.stats = ScrapeStats()
        self.processed: list[Listing] = []
        self._seen: set[str] = set()
        # Ленты (категория, город), которые уже отдали пустую страницу:
        # дальше в них смотреть незачем.
        self._exhausted: set[tuple[str, str]] = set()
        # Можно ли обрывать ленту, наткнувшись на череду старых объявлений.
        self.date_ordered = platform.feed_sorted_by_date
        # Продавцы, прочитанные до загрузки объявления: чтобы не читать дважды.
        self._early_sellers: dict[str, Seller] = {}
        # Счётчики инкрементируются из воркеров, поэтому под локом.
        self._stats_lock = threading.Lock()
        self._stop = threading.Event()

    # -- управление прогоном -------------------------------------------------

    @property
    def limit_reached(self) -> bool:
        stop_after = self.config.stop_after
        return stop_after is not None and self.stats.passed >= stop_after

    @property
    def challenge_wall(self) -> bool:
        """Площадка отвечает проверками в браузере, а не данными.

        Дальше идти бессмысленно: каждый запрос упирается в ту же заглушку,
        а пользователь ждёт. Лучше остановиться и сказать об этом.
        """
        return self.stats.challenged >= CHALLENGE_LIMIT

    @property
    def budget_spent(self) -> bool:
        """Бюджет на проверку объявлений исчерпан."""
        budget = self.config.max_checked
        return budget is not None and self.stats.checked >= budget

    def stop(self) -> None:
        """Попросить прогон завершиться (лимит достигнут или отмена извне)."""
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def done(self) -> bool:
        return (
            self.stopped
            or self.limit_reached
            or self.budget_spent
            or self.challenge_wall
        )

    # -- план обхода ---------------------------------------------------------

    def targets(self, taxonomy: Taxonomy) -> list[Category]:
        """Развернуть запрошенные категории (с подкатегориями, если попросили).

        Подкатегория выбранной категории отбрасывается: её объявления уже
        приходят с родителем, и обходить её отдельно — значит гонять ту же
        ленту дважды. Без этого «Все категории» у площадки с двумя уровнями
        разворачивались в 57 лент вместо 11.
        """
        result: list[Category] = []
        seen: set[str] = set()
        for key in self.config.categories:
            root = self.platform.resolve_category(taxonomy, key)
            for category in expand(root, self.config.subcategories):
                if category.id not in seen:
                    seen.add(category.id)
                    result.append(category)

        if self.config.subcategories:
            # Расширение запрошено явно (`--subcategories`): подкатегории здесь
            # и нужны — у OfferUp это способ обойти потолок в 50 страниц.
            return result

        chosen = {category.id for category in result}
        return [
            category
            for category in result
            if not self._has_chosen_ancestor(category, chosen, taxonomy)
        ]

    @staticmethod
    def _has_chosen_ancestor(
        category: Category, chosen: set[str], taxonomy: Taxonomy
    ) -> bool:
        """Есть ли среди выбранных категория, в которую эта уже входит."""
        parent_id = category.parent_id
        while parent_id:
            if parent_id in chosen:
                return True
            try:
                parent_id = taxonomy.get(parent_id).parent_id
            except CategoryError:
                return False
        return False

    def _page_cap(self) -> int | None:
        """Сколько находок брать с одной страницы одного города.

        При обходе многих городов лимит выдачи иначе целиком выбрался бы в первом
        же городе. Ограничение растягивает его по стране.
        """
        stop_after = self.config.stop_after
        if stop_after is None or len(self.config.locations) <= 1:
            return None
        return max(1, math.ceil(stop_after / len(self.config.locations)))

    def _plan(self, categories: list[Category]) -> Iterator[tuple[int, SearchLocation, Category]]:
        """Страница за страницей, по кругу через все города и категории."""
        for page in range(1, min(self.config.max_pages, self.platform.max_pages) + 1):
            for location in self.config.locations:
                for category in categories:
                    yield page, location, category

    # -- шаг 1: одна страница ленты -----------------------------------------

    def _feed_ids(self, category: Category, location: SearchLocation, page: int) -> list[str]:
        """Забрать страницу ленты и вернуть новые (ещё не виденные) идентификаторы."""
        if self.config.resume and page <= self.db.last_page(category.id, location.zip_code):
            return []

        try:
            tiles = self.platform.feed_page(category, page, self.config.condition)
        except Blocked as exc:
            log.warning("лента %s / %s стр.%d: %s", category.label, location.city, page, exc)
            return []

        self.stats.pages += 1
        self.stats.tiles += len(tiles)
        self.db.mark_page(category.id, location.zip_code, page, len(tiles))
        if not tiles:
            self._exhausted.add((category.id, location.zip_code))
            return []

        fresh: list[str] = []
        for tile in tiles:
            # Радиусы соседних городов пересекаются — без дедупликации одно и то же
            # объявление пришло бы несколько раз.
            if tile.listing_id in self._seen:
                continue
            self._seen.add(tile.listing_id)
            if tile.listing_id in self.config.exclude_ids:
                self.stats.skipped_seen += 1
                continue  # уже показывали — деталь даже не качаем
            fresh.append(tile.listing_id)
        return fresh

    # -- шаг 2: детали одной страницы ---------------------------------------

    def _too_old(self, listing: Listing) -> bool:
        """Объявление старше выбранной даты публикации."""
        cutoff = self.config.listing_filter.published_from
        if cutoff is None:
            return False
        posted = to_date(listing.post_date)
        return posted is not None and posted < cutoff

    def _page_listings(
        self,
        listing_ids: list[str],
        location: SearchLocation,
        cap: int | None,
        feed_key: tuple[str, str] | None = None,
    ) -> Iterator[Listing]:
        """Скачать детали пачки объявлений, отдавая прошедшие фильтр по мере готовности."""
        if not listing_ids:
            return

        matches = 0
        stale = 0
        fresh = 0
        pool = ThreadPoolExecutor(max_workers=self.config.workers)
        futures = [
            pool.submit(self._process_one, listing_id, location)
            for listing_id in listing_ids
        ]
        try:
            for done, future in enumerate(as_completed(futures), start=1):
                listing, passed = future.result()
                if listing is not None:
                    self.processed.append(listing)
                    if self._too_old(listing):
                        stale += 1
                    else:
                        fresh += 1
                if self.progress and done % 10 == 0:
                    self.progress("детали", done, len(listing_ids))

                if self.budget_spent:
                    break

                # Свежих не встретилось, а старых уже много — дальше в этой ленте
                # только ещё более старые объявления. Работает лишь там, где
                # лента отсортирована по дате: иначе за «старым» участком
                # вполне может идти свежее объявление.
                if self.date_ordered and fresh == 0 and stale >= STALE_STREAK:
                    if feed_key:
                        self._exhausted.add(feed_key)
                    break

                if not passed or listing is None:
                    continue
                yield listing
                matches += 1
                if self.done or (cap is not None and matches >= cap):
                    break
            else:
                # Страница дочитана до конца и ни одного свежего — лента исчерпана.
                if self.date_ordered and feed_key and fresh == 0 and stale:
                    self._exhausted.add(feed_key)
        finally:
            # Квота на город набрана — не дочитываем остаток страницы.
            for future in futures:
                future.cancel()
            pool.shutdown(wait=False)

    def _process_one(
        self, listing_id: str, location: SearchLocation
    ) -> tuple[Listing | None, bool]:
        """Взять объявление из кэша или скачать, затем проверить фильтром."""
        # `done`, а не только `stopped`: когда бюджет исчерпан, лимит набран
        # или площадка встала стеной проверок, оставшиеся задачи в пуле
        # должны выйти сразу, а не доделывать свои запросы.
        if self.done:
            return None, False

        key = self.platform.key
        # Если продавца можно узнать по идентификатору из ленты, условия по
        # нему проверяются до загрузки объявления: на Fiverr это отсекает
        # девять из десяти кандидатов, не качая двухмегабайтную страницу.
        if self.config.listing_filter.has_seller_conditions:
            if not self._seller_passes_early(listing_id):
                with self._stats_lock:
                    self.stats.checked += 1
                return None, False

        listing: Listing | None = None
        if self.config.use_cache and self.db.has_listing(
            listing_id, self.config.cache_hours, platform=key
        ):
            listing = next(iter(self.db.iter_listings([listing_id], platform=key)), None)
            if listing is not None:
                with self._stats_lock:
                    self.stats.from_cache += 1

        if listing is None:
            listing = self._fetch_one(listing_id, location)
        if listing is None:
            return None, False

        passed = self.config.listing_filter.matches(listing)
        if passed:
            # Профиль продавца дочитываем только у прошедших фильтр: он нужен
            # карточке, но не проверке. Когда условий по продавцу нет, это
            # вдвое сокращает расход — у площадок, где профиль лежит отдельной
            # страницей, каждое объявление иначе стоит двух запросов.
            self._enrich_seller(listing)
        with self._stats_lock:
            self.stats.checked += 1
            if passed:
                self.stats.matched += 1
        return listing, passed

    def _seller_passes_early(self, listing_id: str) -> bool:
        """Проверить условия по продавцу, ещё не скачав объявление.

        Возвращает True и когда проверить нечем: тогда решение примет обычный
        путь после загрузки.
        """
        seller_id = self.platform.seller_id_for(listing_id)
        if seller_id is None:
            return True

        seller = None
        if self.config.use_cache and not self.config.listing_filter.needs_fresh_seller:
            seller = self.db.get_seller(
                seller_id, self.config.cache_hours, platform=self.platform.key
            )
        if seller is None:
            try:
                seller = self.platform.fetch_seller(seller_id)
            except Blocked as exc:
                if isinstance(exc, Challenged):
                    with self._stats_lock:
                        self.stats.challenged += 1
                log.debug("продавец %s не прочитан: %s", seller_id, exc)
                seller = None
        if seller is None:
            # Условия по продавцу заданы, а проверить их нечем. Пропускать
            # нельзя (неподтверждённое не проходит), но и качать объявление
            # незачем — оно всё равно не пройдёт фильтр.
            return False

        self._early_sellers[listing_id] = seller
        return self.config.listing_filter.matches_seller(seller)

    def _enrich_seller(self, listing: Listing) -> None:
        """Дочитать профиль продавца, если он ещё не полный."""
        seller = listing.seller
        if seller is None or seller.fetched_at:
            return
        listing.seller = self._resolve_seller(listing)
        self.db.upsert_listing(listing)

    def _fetch_one(self, listing_id: str, location: SearchLocation) -> Listing | None:
        try:
            listing = self.platform.fetch_listing(listing_id)
        except (Blocked, ListingParseError) as exc:
            with self._stats_lock:
                if isinstance(exc, Challenged):
                    self.stats.challenged += 1
                else:
                    self.stats.failed += 1
            log.debug("объявление %s пропущено: %s", listing_id, exc)
            return None

        listing.source_city = location.label
        early = self._early_sellers.pop(listing_id, None)
        if early is not None and listing.seller is not None:
            # Продавца уже читали до загрузки — переносим оттуда то, чего нет
            # на странице объявления, и второй раз за ним не ходим.
            listing.seller.is_online = early.is_online
        elif self.config.listing_filter.has_seller_conditions:
            # Полный профиль нужен сразу, только если по нему будут фильтровать.
            # Иначе он дочитается после фильтра, у прошедших (`_enrich_seller`).
            listing.seller = self._resolve_seller(listing)
        with self._stats_lock:
            if listing.seller is None or not listing.seller.fetched_at:
                self.stats.no_seller += 1
            self.stats.fetched += 1
        self.db.upsert_listing(listing)
        return listing

    def _resolve_seller(self, listing: Listing):
        """Вернуть полный профиль продавца: из кэша, со страницы товара или с /p/<id>."""
        seller = listing.seller
        if seller is None:
            return None

        # Статус сети живёт минуты: когда по нему фильтруют, кэш продавца
        # отвечал бы на вопрос «был ли он онлайн утром».
        if self.config.use_cache and not self.config.listing_filter.needs_fresh_seller:
            cached = self.db.get_seller(
                seller.seller_id, self.config.cache_hours, platform=self.platform.key
            )
            if cached is not None:
                return cached

        # Пустой fetched_at — это заготовка: страница товара профиль не отдала.
        if seller.fetched_at:
            return seller

        try:
            recovered = self.platform.fetch_seller(seller.seller_id, known=seller)
        except Blocked as exc:
            log.debug("профиль %s недоступен: %s", seller.seller_id, exc)
            return seller
        return recovered or seller

    # -- прогон целиком ------------------------------------------------------

    def stream(self, taxonomy: Taxonomy | None = None) -> Iterator[Listing]:
        """Отдавать подходящие объявления по мере обхода."""
        taxonomy = taxonomy or self.platform.taxonomy()
        categories = self.targets(taxonomy)
        cap = self._page_cap()
        visited: set[str] = set()

        log.info(
            "обход: %d городов × %d категорий, до %d страниц",
            len(self.config.locations), len(categories), self.config.max_pages,
        )

        for page, location, category in self._plan(categories):
            if self.done:
                return
            if (category.id, location.zip_code) in self._exhausted:
                continue

            self.platform.use_location(location)
            if location.zip_code not in visited:
                visited.add(location.zip_code)
                self.stats.cities_visited = len(visited)
            if self.progress:
                self.progress(f"{category.label} / {location.city}", page, len(self._seen))

            feed_key = (category.id, location.zip_code)
            ids = self._feed_ids(category, location, page)
            for listing in self._page_listings(ids, location, cap, feed_key):
                self.stats.passed += 1
                self.stats.per_city[location.label] = (
                    self.stats.per_city.get(location.label, 0) + 1
                )
                self.stats.unique_listings = len(self._seen)
                yield listing
                if self.done:
                    return

        self.stats.unique_listings = len(self._seen)

    def run(self, taxonomy: Taxonomy | None = None) -> list[Listing]:
        """Синхронный прогон целиком: вернуть все обработанные объявления."""
        for _ in self.stream(taxonomy):
            pass
        self.stats.unique_listings = len(self._seen)
        return self.processed


def newest_first(listings: list[Listing]) -> list[Listing]:
    """Отсортировать по дате публикации, свежие первыми."""

    def key(item: Listing):
        posted = to_date(item.post_date)
        return (posted is not None, posted or _EPOCH)

    return sorted(listings, key=key, reverse=True)
