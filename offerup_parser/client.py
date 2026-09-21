"""HTTP-клиент для OfferUp: гео-cookie, вежливые паузы, ретраи, детект блокировок."""

from __future__ import annotations

import json
import logging
import random
import threading
import time
import urllib.parse
from typing import Any

import httpx

from . import BASE_URL
from .models import SearchLocation
from .nextdata import NextDataMissing, extract_next_data
from .robots import RobotsPolicy
from .useragents import browser_headers, random_user_agent

log = logging.getLogger(__name__)

# Коды, при которых имеет смысл подождать и повторить.
RETRY_STATUS = {403, 408, 429, 500, 502, 503, 504}


class Blocked(RuntimeError):
    """Сайт устойчиво отдаёт challenge/403 — продолжать бессмысленно."""


class _RateLimiter:
    """Общая на все потоки пауза между СТАРТАМИ запросов, с джиттером.

    Важно для настройки: пропускная способность определяется именно этой паузой,
    а не числом воркеров. При delay=0.6 (джиттер до 1.8x) выходит примерно
    1.2 запроса в секунду, сколько бы потоков ни стояло. Воркеры лишь позволяют
    запросам перекрываться по времени — ускоряет их уменьшение delay.
    """

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        if self.delay <= 0:
            return
        with self._lock:
            now = time.monotonic()
            # Джиттер до 1.8x, чтобы интервалы не выглядели машинно-ровными.
            gap = random.uniform(self.delay, self.delay * 1.8)
            start_at = max(now, self._next_at)
            self._next_at = start_at + gap
            sleep_for = start_at - now
        if sleep_for > 0:
            time.sleep(sleep_for)


class OfferUpClient:
    """Тонкая обёртка над `httpx.Client`, знающая про особенности OfferUp."""

    def __init__(
        self,
        delay: float = 1.0,
        timeout: float = 45.0,
        max_retries: int = 3,
        proxy: str | None = None,
        respect_robots: bool = True,
        rotate_user_agent: bool = True,
    ) -> None:
        self.max_retries = max_retries
        self.rotate_user_agent = rotate_user_agent
        self._limiter = _RateLimiter(delay)
        self._client = httpx.Client(
            headers=browser_headers(),
            timeout=timeout,
            follow_redirects=True,
            proxy=proxy,
        )
        self.robots = RobotsPolicy.fetch(timeout=timeout) if respect_robots else RobotsPolicy([])
        self._location: SearchLocation | None = None
        self.stats = {"requests": 0, "retries": 0, "blocked": 0}
        self._stats_lock = threading.Lock()

    # -- контекстный менеджер ------------------------------------------------

    def __enter__(self) -> "OfferUpClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    # -- геолокация ----------------------------------------------------------

    @property
    def location(self) -> SearchLocation | None:
        return self._location

    def set_location(self, location: SearchLocation) -> None:
        """Выставить cookie `ou.location`.

        Без неё OfferUp определяет город по IP: за пределами США это даёт пустую
        ленту, поэтому вызов обязателен перед любым обходом.
        """
        value = urllib.parse.quote(
            json.dumps(location.as_cookie_value(), separators=(",", ":")), safe=""
        )
        self._client.cookies.set("ou.location", value, domain=".offerup.com", path="/")
        self._location = location
        log.debug("локация выставлена: %s", location.label)

    # -- запросы -------------------------------------------------------------

    def get_next_data(self, url: str) -> dict[str, Any]:
        """Скачать страницу и вернуть её `__NEXT_DATA__`."""
        return extract_next_data(self.get_html(url))

    def get_html(self, url: str) -> str:
        """Скачать HTML с ретраями. Бросает `Blocked`, если не вышло."""
        self.robots.check(url)

        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._limiter.wait()
            headers = {}
            if self.rotate_user_agent:
                headers["User-Agent"] = random_user_agent()
            try:
                response = self._client.get(url, headers=headers)
                with self._stats_lock:
                    self.stats["requests"] += 1
                if response.status_code in RETRY_STATUS:
                    raise _Retryable(f"HTTP {response.status_code}")
                response.raise_for_status()
                html = response.text
                # Страница без __NEXT_DATA__ — почти всегда challenge Cloudflare.
                extract_next_data(html)
                return html
            except (_Retryable, NextDataMissing, httpx.HTTPError) as exc:
                last_error = exc
                if attempt == self.max_retries:
                    break
                backoff = 2**attempt + random.uniform(0, 1)
                with self._stats_lock:
                    self.stats["retries"] += 1
                log.warning(
                    "%s -> %s; повтор %d/%d через %.1f с",
                    url,
                    exc,
                    attempt,
                    self.max_retries,
                    backoff,
                )
                time.sleep(backoff)

        with self._stats_lock:
            self.stats["blocked"] += 1
        raise Blocked(f"не удалось получить {url}: {last_error}")

    # -- утилиты -------------------------------------------------------------

    @staticmethod
    def category_url(slug: str, page: int = 1) -> str:
        """`page` — единственный параметр, разрешённый robots.txt для /c/."""
        url = f"{BASE_URL}/c/{slug}"
        return url if page <= 1 else f"{url}?page={page}"

    @staticmethod
    def listing_url(listing_id: str) -> str:
        return f"{BASE_URL}/item/detail/{listing_id}"

    @staticmethod
    def profile_url(seller_id: str) -> str:
        return f"{BASE_URL}/p/{seller_id}"


class _Retryable(RuntimeError):
    """Внутренний маркер статуса, который стоит повторить."""
