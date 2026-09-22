"""Дерево категорий — общая часть, одинаковая для всех площадок.

Как категории достаются с конкретного сайта и какой у них URL, знает сама
площадка (`platforms/<имя>`). Здесь только структура дерева, поиск по нему
и кэш на диске.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

CACHE_DIR = Path(__file__).resolve().parent.parent / "data"


class CategoryError(ValueError):
    """Категория не найдена или дерево не удалось разобрать."""


@dataclass
class Category:
    """Узел дерева. `id` — идентификатор категории в терминах площадки."""

    id: str
    label: str
    level: int
    parent_id: str | None = None
    children: list["Category"] = field(default_factory=list)
    # Понятный кусок URL, если площадка его использует (у OfferUp — slug).
    slug: str = ""

    @property
    def is_root(self) -> bool:
        return self.level == 1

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
            "slug": self.slug,
            "children": [child.to_dict() for child in self.children],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Category":
        node = cls(
            id=data["id"],
            label=data["label"],
            level=data["level"],
            parent_id=data.get("parent_id"),
            slug=data.get("slug", ""),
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
                if node.slug:
                    self._by_slug.setdefault(node.slug, node)

    def __len__(self) -> int:
        return len(self._by_id)

    def get(self, key: str, slugify: Any = None) -> Category:
        """Найти категорию по id, slug или названию.

        `slugify` — функция площадки, приводящая название к slug; без неё
        поиск идёт только по точным совпадениям.
        """
        needle = key.strip()
        if needle in self._by_id:
            return self._by_id[needle]
        if needle in self._by_slug:
            return self._by_slug[needle]
        if slugify is not None:
            slug = slugify(needle)
            if slug in self._by_slug:
                return self._by_slug[slug]
        raise CategoryError(f"категория '{key}' не найдена")

    # -- кэш на диске --------------------------------------------------------

    @staticmethod
    def cache_path(platform: str) -> Path:
        return CACHE_DIR / f"categories_{platform}.json"

    def save(self, platform: str) -> Path:
        target = self.cache_path(platform)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"roots": [root.to_dict() for root in self.roots]}
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return target

    @classmethod
    def load(cls, platform: str) -> "Taxonomy | None":
        source = cls.cache_path(platform)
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
            tail = f"  [{root.slug}]" if root.slug else ""
            lines.append(f"{root.id:>3}  {root.label}{tail}")
            if show_children:
                for child in root.children:
                    lines.append(f"       {child.id:<6} {child.label}")
        return "\n".join(lines)


def expand(category: Category, include_subcategories: bool) -> list[Category]:
    """Категория целиком или список её подкатегорий.

    Обход подкатегорий нужен, чтобы обойти потолок страниц на одну ленту:
    у каждой дочерней категории свой счётчик.
    """
    if not include_subcategories or not category.children:
        return [category]
    return list(category.children)
