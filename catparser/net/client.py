"""HTTP-клиент: вежливые паузы, ретраи, соблюдение robots.txt, детект блокировок.

Ничего не знает о конкретной площадке — адреса и cookie задаёт вызывающий код
(`platforms/<имя>`). Разбор `__NEXT_DATA__` оставлен здесь, потому что на нём
держится детект challenge: страница без этого блока почти всегда означает,
что нас завернули.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
import urllib.parse
from typing import Any, Callable

import httpx

from .robots import RobotsPolicy
from .useragents import browser_headers, random_user_agent

log = logging.getLogger(__name__)

# Коды, при которых имеет смысл подождать и повторить.
RETRY_STATUS = {403, 408, 429, 500, 502, 503, 504}


class Blocked(RuntimeError):
    """Сайт устойчиво отдаёт challenge/403 — продолжать бессмысленно."""


class Challenged(Blocked):
    """Сайт требует пройти проверку в браузере (JS-челлендж).

    Так отвечает антибот вроде PerimeterX: приходит 403 со страницей
    «It needs a human touch» и кодом PXCR…. Повторять бессмысленно — нужен
    исполняемый JavaScript, которого у нас нет. Обходить такую проверку мы
    не будем, поэтому просто останавливаемся и говорим об этом честно.
    """


class Gone(Blocked):
    """Страницы нет и не будет: 404, 410 и прочие отказы без надежды.

    Отдельный класс нужен, чтобы такие ответы **не повторялись**: объявление
    сняли с публикации, и три попытки с паузами только жгут время и запросы.
    Наследуется от `Blocked`, поэтому вызывающий код ловит её как и раньше.
    """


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


class PageRejected(RuntimeError):
    """Ответ пришёл, но это не та страница: challenge, заглушка или 404.

    Общий предок для проверок разных площадок — клиент ловит именно его
    и повторяет запрос.
    """


class NextDataMissing(PageRejected):
    """На странице нет `__NEXT_DATA__` — обычно это challenge или 404."""


NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S
)


def extract_next_data(html: str) -> dict[str, Any]:
    """Вырезать и разобрать серверный JSON страницы Next.js."""
    match = NEXT_DATA_RE.search(html)
    if match is None:
        raise NextDataMissing("на странице нет блока __NEXT_DATA__")
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as exc:  # усечённый ответ, оборванное соединение
        raise NextDataMissing(f"__NEXT_DATA__ не разобрался как JSON: {exc}") from exc


class HttpClient:
    """Тонкая обёртка над `httpx.Client` с темпом запросов и ретраями."""

    def __init__(
        self,
        base_url: str = "",
        delay: float = 1.0,
        timeout: float = 45.0,
        max_retries: int = 3,
        proxy: str | None = None,
        respect_robots: bool = True,
        rotate_user_agent: bool = True,
        html_guard: Callable[[str], object] | None = None,
    ) -> None:
        self.base_url = base_url
        self.max_retries = max_retries
        self.rotate_user_agent = rotate_user_agent
        # Проверка «это вообще нужная страница, а не challenge». У каждой
        # площадки свой признак, поэтому её задаёт вызывающий код: у OfferUp
        # это наличие __NEXT_DATA__, у сайтов с обычной вёрсткой — свой маркер.
        self._html_guard = html_guard
        self._limiter = _RateLimiter(delay)
        self._client = httpx.Client(
            headers=browser_headers(),
            timeout=timeout,
            follow_redirects=True,
            proxy=proxy,
        )
        # robots.txt действует на свой хост, а площадка может увести на другой:
        # laendleanzeiger держит раздел «Эротика» на erotik.<домен>. Поэтому
        # правила кэшируются по источнику и докачиваются по мере надобности,
        # а не берутся одни на всё от `base_url`.
        self._respect_robots = respect_robots
        self._timeout = timeout
        self._policies: dict[str, RobotsPolicy] = {}
        self._policy_lock = threading.Lock()
        self.robots = self._policy_for(base_url) if base_url else RobotsPolicy([])
        self.stats = {"requests": 0, "retries": 0, "blocked": 0, "challenged": 0}
        self._stats_lock = threading.Lock()

    def _policy_for(self, url: str) -> RobotsPolicy:
        """Правила robots.txt для хоста этого адреса; качаются один раз."""
        if not self._respect_robots:
            return RobotsPolicy([])
        parts = urllib.parse.urlsplit(url)
        if not parts.scheme or not parts.netloc:
            return RobotsPolicy([])
        origin = f"{parts.scheme}://{parts.netloc}"
        with self._policy_lock:
            policy = self._policies.get(origin)
            if policy is None:
                policy = RobotsPolicy.fetch(origin, timeout=self._timeout)
                self._policies[origin] = policy
                log.debug("robots.txt загружен для %s", origin)
            return policy

    # -- контекстный менеджер ------------------------------------------------

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    # -- cookies -------------------------------------------------------------

    def set_cookie(self, name: str, value: str, domain: str, path: str = "/") -> None:
        """Выставить cookie сессии. Чем она управляет — дело площадки."""
        self._client.cookies.set(name, value, domain=domain, path=path)

    # -- запросы -------------------------------------------------------------

    def get_next_data(self, url: str) -> dict[str, Any]:
        """Скачать страницу и вернуть её `__NEXT_DATA__`."""
        return extract_next_data(self.get_html(url))

    def get_html(self, url: str) -> str:
        """Скачать HTML с ретраями. Бросает `Blocked`, если не вышло."""
        return self.get_text(url)

    def get_bytes(self, url: str, guard: bool = True) -> bytes:
        """Скачать ответ как есть — для архивов и прочего не-текста.

        Нужен картам сайта, которые отдаются gzip-архивом: декодировать их
        в строку нельзя, распаковывает вызывающий код.
        """
        return self._fetch(url, guard).content

    def get_text(self, url: str, guard: bool = True) -> str:
        """Скачать текст ответа с ретраями.

        `guard=False` отключает проверку содержимого: она рассчитана на
        страницы объявлений, а служебные файлы вроде карты сайта выглядят
        иначе и до неё доходить не должны.
        """
        return self._fetch(url, guard).text

    def _fetch(self, url: str, guard: bool = True) -> httpx.Response:
        """Один запрос с соблюдением robots, темпа и ретраев."""
        self._policy_for(url).check(url)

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
                    if _is_challenge(response):
                        with self._stats_lock:
                            self.stats["challenged"] = (
                                self.stats.get("challenged", 0) + 1
                            )
                        raise Challenged(
                            f"{url}: сайт требует проверку в браузере"
                        )
                    raise _Retryable(f"HTTP {response.status_code}")
                if 400 <= response.status_code < 500:
                    # Остальные клиентские коды окончательны: 410 у снятого
                    # объявления повтором не оживить. Выходим сразу, без пауз.
                    log.debug("%s -> HTTP %d, не повторяем", url, response.status_code)
                    raise Gone(f"{url}: HTTP {response.status_code}")
                response.raise_for_status()
                if guard and self._html_guard is not None:
                    self._html_guard(response.text)
                return response
            except (_Retryable, PageRejected, httpx.HTTPError) as exc:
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


# Признаки страницы-заглушки антибота. Проверяем по телу, а не по коду:
# 403 бывает и обычным, а челлендж отличается именно содержимым.
CHALLENGE_MARKERS = ("px-captcha", "PXCR", "_pxAppId", "It needs a human touch")


def _is_challenge(response: httpx.Response) -> bool:
    """Ответ — это страница проверки антибота, а не сам сайт."""
    if response.status_code != 403:
        return False
    try:
        body = response.text[:20000]
    except Exception:  # noqa: BLE001 — тело может быть нечитаемым
        return False
    return any(marker in body for marker in CHALLENGE_MARKERS)


class _Retryable(RuntimeError):
    """Внутренний маркер статуса, который стоит повторить."""
