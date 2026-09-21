"""Извлечение полезной нагрузки Next.js (`__NEXT_DATA__`) из HTML-страницы OfferUp.

Весь сайт отдаёт данные server-side в одном JSON-блоке. Разбор сосредоточен здесь
и в `listing.py`: если OfferUp поменяет схему, чинить нужно только эти два места.
"""

from __future__ import annotations

import json
import re
from typing import Any

NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S
)


class NextDataMissing(RuntimeError):
    """На странице нет `__NEXT_DATA__`.

    Практически всегда означает challenge Cloudflare, редирект на страницу-заглушку
    или 404. `client.py` трактует это как повод для ретрая с backoff.
    """


def extract_next_data(html: str) -> dict[str, Any]:
    """Вернуть разобранный `__NEXT_DATA__` или бросить `NextDataMissing`."""
    match = NEXT_DATA_RE.search(html)
    if match is None:
        raise NextDataMissing("на странице нет блока __NEXT_DATA__")
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as exc:  # усечённый ответ, оборванное соединение
        raise NextDataMissing(f"__NEXT_DATA__ не разобрался как JSON: {exc}") from exc


def page_props(data: dict[str, Any]) -> dict[str, Any]:
    """Сокращение для `props.pageProps`."""
    return data.get("props", {}).get("pageProps", {})


def apollo_state(data: dict[str, Any]) -> dict[str, Any]:
    """Сокращение для нормализованного кэша Apollo — там лежат Listing и User."""
    return page_props(data).get("initialApolloState", {}) or {}


def root_query_entry(apollo: dict[str, Any], prefix: str) -> Any:
    """Найти в ROOT_QUERY первое поле, имя которого начинается с `prefix`.

    Ключи в ROOT_QUERY содержат сериализованные аргументы запроса, например
    `listing({"listingId":"f6c7..."})`, поэтому точное совпадение не работает.
    """
    for key, value in apollo.get("ROOT_QUERY", {}).items():
        if key.startswith(prefix):
            return value
    return None


def resolve_ref(apollo: dict[str, Any], node: Any) -> Any:
    """Развернуть ссылку Apollo вида `{"__ref": "User:123"}` в саму сущность."""
    if isinstance(node, dict) and "__ref" in node:
        return apollo.get(node["__ref"])
    return node
