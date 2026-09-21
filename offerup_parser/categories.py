"""Дерево категорий OfferUp.

Таксономия приезжает в `ROOT_QUERY.getTaxonomy(...)` на **любой** странице сайта,
поэтому отдельного запроса к API не нужно — берём с первой же загруженной страницы
и кэшируем в `data/categories.json`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from . import BASE_URL
from .nextdata import apollo_state, root_query_entry

CACHE_FILE = Path(__file__).resolve().parent.parent / "data" / "categories.json"


class CategoryError(ValueError):
    """Категория не найдена или таксономию не удалось разобрать."""


def slugify(label: str) -> str:
    """Превратить название категории в slug для URL вида /c/<slug>.

    Правило выведено из ссылок в шапке сайта и проверено на всех 14 корневых
    категориях: "Clothing, Shoes, & Accessories" -> clothing-shoes-and-accessories.
    """
    text = label.lower().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


@dataclass
class Category:
    """Узел дерева. Поле id — это cid вида 1 или 1.1."""

    id: str
    label: str
    level: int
    parent_id: str | None = None
    children: list["Category"] = field(default_factory=list)

    @property
    def slug(self) -> str:
        return slugify(self.label)

    @property
    def is_root(self) -> bool:
        return self.level == 1

    def feed_url(self, page: int = 1, condition: str | None = None) -> str:
        """URL ленты для этой категории.

        Корневые категории читаем через человекочитаемый /c/<slug>, вложенные —
        через /search?cid=<id>. Оба маршрута разрешены robots.txt
        (там есть явное Allow: /search?cid=), оба проверены на живом сайте.

        `condition` сужает выдачу на стороне сайта (NEW, OPEN_BOX, USED и т.д.) —
        это дешевле, чем отбрасывать лишнее после скачивания деталей.
        """
        params: list[tuple[str, str]] = []
        if self.is_root:
            base = f"{BASE_URL}/c/{self.slug}"
        else:
            base = f"{BASE_URL}/search"
            params.append(("cid", self.id))
        if page > 1:
            params.append(("page", str(page)))
        if condition:
            params.append(("condition", condition))
        if not params:
            return base
        return base + "?" + "&".join(f"{key}={value}" for key, value in params)

    def walk(self) -> Iterator["Category"]:
        yield self
        for child in self.children:
            yield from child.walk()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "level": self.level,
            "parent_id": self.parent_id,
            "children": [child.to_dict() for child in self.children],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Category":
        node = cls(
            id=data["id"],
            label=data["label"],
            level=data["level"],
            parent_id=data.get("parent_id"),
        )
        node.children = [cls.from_dict(child) for child in data.get("children", [])]
        return node


class Taxonomy:
    """Плоский индекс дерева категорий."""

    def __init__(self, roots: list[Category]) -> None:
        self.roots = roots
        self._by_id: dict[str, Category] = {}
        self._by_slug: dict[str, Category] = {}
        for root in roots:
            for node in root.walk():
                self._by_id[node.id] = node
                self._by_slug.setdefault(node.slug, node)

    def __len__(self) -> int:
        return len(self._by_id)

    def get(self, key: str) -> Category:
        """Найти категорию по cid (1.1), slug (electronics-and-media) или названию."""
        needle = key.strip()
        if needle in self._by_id:
            return self._by_id[needle]
        slug = slugify(needle)
        if slug in self._by_slug:
            return self._by_slug[slug]
        raise CategoryError(
            f"категория '{key}' не найдена. "
            "Список доступных: python -m offerup_parser categories"
        )

    # -- разбор и кэш --------------------------------------------------------

    @classmethod
    def from_next_data(cls, data: dict[str, Any]) -> "Taxonomy":
        apollo = apollo_state(data)
        taxonomy = root_query_entry(apollo, "getTaxonomy")
        if not taxonomy or "children" not in taxonomy:
            raise CategoryError("в ответе нет getTaxonomy — структура сайта изменилась?")

        def build(ref: dict[str, Any], parent_id: str | None) -> Category | None:
            node = apollo.get(ref.get("__ref", ""))
            if not node:
                return None
            category = Category(
                id=str(node["id"]),
                label=node.get("label") or str(node["id"]),
                level=int(node.get("level") or 1),
                parent_id=parent_id,
            )
            for child_ref in node.get("children") or []:
                child = build(child_ref, category.id)
                if child is not None:
                    category.children.append(child)
            return category

        roots = [c for c in (build(ref, None) for ref in taxonomy["children"]) if c]
        if not roots:
            raise CategoryError("таксономия пуста")
        return cls(roots)

    def save(self, path: str | Path | None = None) -> Path:
        target = Path(path) if path else CACHE_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"roots": [root.to_dict() for root in self.roots]}
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Taxonomy | None":
        source = Path(path) if path else CACHE_FILE
        if not source.exists():
            return None
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
            return cls([Category.from_dict(root) for root in payload["roots"]])
        except (json.JSONDecodeError, KeyError, TypeError):
            return None  # битый кэш — просто перекачаем

    def render(self, show_children: bool = True) -> str:
        """Дерево для вывода в консоль."""
        lines: list[str] = []
        for root in self.roots:
            lines.append(f"{root.id:>3}  {root.label}  [{root.slug}]")
            if show_children:
                for child in root.children:
                    lines.append(f"       {child.id:<6} {child.label}")
        return "\n".join(lines)


def fetch_taxonomy(client: Any, force_refresh: bool = False) -> Taxonomy:
    """Взять таксономию из кэша либо скачать её с главной страницы."""
    if not force_refresh:
        cached = Taxonomy.load()
        if cached is not None:
            return cached
    data = client.get_next_data(f"{BASE_URL}/")
    taxonomy = Taxonomy.from_next_data(data)
    taxonomy.save()
    return taxonomy


def expand(category: Category, include_subcategories: bool) -> list[Category]:
    """Категория целиком или список её подкатегорий.

    Обход подкатегорий нужен, чтобы обойти потолок в 50 страниц на одну ленту:
    у каждой дочерней категории свой счётчик страниц.
    """
    if not include_subcategories or not category.children:
        return [category]
    return list(category.children)
