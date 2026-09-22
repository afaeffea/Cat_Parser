"""Запуск парсера из бота: синхронный обход в потоке, результаты — в async-очередь.

Обход идёт по кругу: страница 1 в каждом городе, затем страница 2 и так далее.
Лента каждого города отсортирована от свежих к старым, поэтому карточки уходят
пользователю сразу по мере находки — ждать конца обхода не нужно.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import AsyncIterator

from ..platforms import create as create_platform
from ..models import Listing, SearchLocation
from ..scraper import ScrapeConfig, Scraper
from ..storage import open_cache
from .state import FilterState

log = logging.getLogger(__name__)

# Потолок для режима «получать самые свежие»: без него обход шёл бы
# до конца всех категорий во всех городах.
FRESH_MODE_CAP = 100

# Сколько объявлений бот готов проверить за один поиск. Страхует от прогона
# на десятки минут, когда фильтры не подходят вообще ни к чему.
DEFAULT_BUDGET = 800


@dataclass
class SearchSettings:
    """Настройки прогона, не относящиеся к фильтрам."""

    locations: list[SearchLocation] = field(default_factory=list)
    # Кэш обхода: PostgreSQL при заданном DSN, иначе файл SQLite.
    database_url: str | None = None
    db_path: str = "offerup.db"
    delay: float = 0.25
    workers: int = 4
    max_pages: int = 20
    subcategories: bool = False
    cache_hours: float = 6.0
    #: Ключ площадки из реестра `platforms`.
    platform: str = "offerup"
    max_checked: int = DEFAULT_BUDGET
    # Объявления, которые пользователю уже присылали: их пропускаем.
    exclude_ids: set[str] = field(default_factory=set)


@dataclass
class SearchProgress:
    """Служебное сообщение о ходе обхода."""

    label: str
    current: int
    total: int


class SearchRun:
    """Один запуск поиска. Умеет останавливаться по команде пользователя."""

    def __init__(self, state: FilterState, settings: SearchSettings) -> None:
        self.state = state
        self.settings = settings
        self._scraper: Scraper | None = None
        self._cancelled = False
        self.stats = None

    def cancel(self) -> None:
        self._cancelled = True
        if self._scraper is not None:
            self._scraper.stop()

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def cities_visited(self) -> int:
        return self._scraper.stats.cities_visited if self._scraper else 0

    @property
    def skipped_seen(self) -> int:
        """Сколько объявлений пропущено как уже показанные."""
        return self._scraper.stats.skipped_seen if self._scraper else 0

    @property
    def checked(self) -> int:
        """Сколько объявлений разобрано на данный момент."""
        return self._scraper.stats.checked if self._scraper else 0

    @property
    def budget_spent(self) -> bool:
        """Поиск остановлен потолком проверок, а не концом выдачи."""
        return self._scraper is not None and self._scraper.budget_spent

    def _build_config(self) -> ScrapeConfig:
        limit = self.state.result_limit
        return ScrapeConfig(
            categories=list(self.state.categories),
            locations=list(self.settings.locations),
            listing_filter=self.state.to_filter(),
            subcategories=self.settings.subcategories,
            max_pages=self.settings.max_pages,
            workers=self.settings.workers,
            use_cache=True,
            cache_hours=self.settings.cache_hours,
            db_path=self.settings.db_path,
            stop_after=limit if limit is not None else FRESH_MODE_CAP,
            max_checked=self.settings.max_checked,
            exclude_ids=self.settings.exclude_ids,
        )

    async def stream(self) -> AsyncIterator[Listing | SearchProgress]:
        """Отдавать находки и отметки прогресса по мере обхода."""
        queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        done = object()

        def push(item: object) -> None:
            # Вызывается из рабочего потока парсера.
            loop.call_soon_threadsafe(queue.put_nowait, item)

        def work() -> None:
            try:
                with create_platform(
                    self.settings.platform, delay=self.settings.delay
                ) as platform, open_cache(
                    self.settings.database_url, self.settings.db_path
                ) as database:
                    scraper = Scraper(
                        platform,
                        database,
                        self._build_config(),
                        progress=lambda label, current, total: push(
                            SearchProgress(label, current, total)
                        ),
                    )
                    self._scraper = scraper
                    if self._cancelled:
                        scraper.stop()
                    for listing in scraper.stream():
                        push(listing)
                    self.stats = scraper.stats
            except Exception as exc:  # доносим до пользователя, а не роняем бота
                log.exception("поиск упал")
                push(exc)
            finally:
                push(done)

        worker = asyncio.create_task(asyncio.to_thread(work))
        try:
            while True:
                item = await queue.get()
                if item is done:
                    break
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            self.cancel()
            await worker
