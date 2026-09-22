"""Навигация по серверному JSON OfferUp (`__NEXT_DATA__`).

Сам блок вырезает HTTP-клиент, здесь — helpers по кэшу Apollo. Разбор
сосредоточен тут и в `listing.py`: при смене схемы чинить эти два места.
"""

from __future__ import annotations

from typing import Any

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
