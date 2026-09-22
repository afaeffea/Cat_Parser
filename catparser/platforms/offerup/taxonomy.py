"""Разбор дерева категорий OfferUp.

Таксономия приезжает в `ROOT_QUERY.getTaxonomy(...)` на **любой** странице
сайта, поэтому отдельного запроса к API не нужно.
"""

from __future__ import annotations

import re
from typing import Any

from ...taxonomy import Category, CategoryError, Taxonomy
from .nextdata import apollo_state, root_query_entry


def slugify(label: str) -> str:
    """Название категории -> slug для URL вида /c/<slug>.

    Правило выведено из ссылок в шапке сайта и проверено на всех 14 корневых
    категориях: "Clothing, Shoes, & Accessories" -> clothing-shoes-and-accessories.
    """
    text = label.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def parse_taxonomy(data: dict[str, Any]) -> Taxonomy:
    """Собрать дерево категорий из `__NEXT_DATA__` любой страницы."""
    apollo = apollo_state(data)
    taxonomy = root_query_entry(apollo, "getTaxonomy")
    if not taxonomy or "children" not in taxonomy:
        raise CategoryError("в ответе нет getTaxonomy — структура сайта изменилась?")

    def build(ref: dict[str, Any], parent_id: str | None) -> Category | None:
        node = apollo.get(ref.get("__ref", ""))
        if not node:
            return None
        label = node.get("label") or str(node["id"])
        category = Category(
            id=str(node["id"]),
            label=label,
            level=int(node.get("level") or 1),
            parent_id=parent_id,
            slug=slugify(label),
        )
        for child_ref in node.get("children") or []:
            child = build(child_ref, category.id)
            if child is not None:
                category.children.append(child)
        return category

    roots = [c for c in (build(ref, None) for ref in taxonomy["children"]) if c]
    if not roots:
        raise CategoryError("таксономия пуста")
    return Taxonomy(roots)
