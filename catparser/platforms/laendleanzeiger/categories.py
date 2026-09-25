"""Разделы laendleanzeiger.at.

Разделов одиннадцать, и они не меняются, поэтому список задан здесь: это
экономит запрос и сразу даёт русские подписи.

Ключ раздела — слаг из адреса объявления
(`/anzeigen/tiermarkt/zubehoer-fuer-haustiere/anzeige/…`), поэтому объявление
из карты сайта относится к разделу без единого дополнительного запроса.
Немецкое название нужно отдельно: из него собирается имя файла карты
(`sitemap-laendleanzeiger-articles-by-category-Tiermarkt-1.xml`).

Подписи с эмодзи живут здесь же, а не в `bot/labels.py`: иначе список пришлось
бы держать в двух местах и он бы разъехался.
"""

from __future__ import annotations

from ...taxonomy import Category, Taxonomy

# Слаг -> (эмодзи, русское название). Порядок задаёт порядок кнопок в боте:
# от крупных разделов к мелким, по числу объявлений на сайте.
SECTIONS: dict[str, tuple[str, str]] = {
    "haus-familie": ("🏠", "Дом и семья"),
    "hobby-freizeit": ("🎣", "Хобби и досуг"),
    "bekanntschaften": ("💬", "Знакомства"),
    "alles-moegliche": ("📦", "Всякое разное"),
    "auto-motorrad": ("🚗", "Авто и мото"),
    "sport-wellness": ("🏋", "Спорт и здоровье"),
    "elektronik": ("💻", "Электроника"),
    "tiermarkt": ("🐾", "Животные"),
    "immobilienmarkt": ("🏢", "Недвижимость"),
    "landwirtschaft": ("🚜", "Сельское хозяйство"),
    "jobs-business": ("💼", "Работа и бизнес"),
}

# Слаг -> немецкое название раздела в имени файла карты объявлений.
# Сопоставление снято с живого сайта, а не выведено по правилу: в названиях
# есть пробелы вокруг дефиса и умляуты, которые в слаге пишутся иначе
# («Alles Mögliche» -> alles-moegliche).
SITEMAP_NAMES: dict[str, str] = {
    "haus-familie": "Haus - Familie",
    "hobby-freizeit": "Hobby - Freizeit",
    "bekanntschaften": "Bekanntschaften",
    "alles-moegliche": "Alles Mögliche",
    "auto-motorrad": "Auto - Motorrad",
    "sport-wellness": "Sport - Wellness",
    "elektronik": "Elektronik",
    "tiermarkt": "Tiermarkt",
    "immobilienmarkt": "Immobilienmarkt",
    "landwirtschaft": "Landwirtschaft",
    "jobs-business": "Jobs - Business",
}


def build_taxonomy() -> Taxonomy:
    """Собрать плоское дерево разделов."""
    return Taxonomy(
        [
            Category(id=slug, label=name, level=1, slug=slug)
            for slug, (_emoji, name) in SECTIONS.items()
        ]
    )


def normalize(key: str) -> str:
    """Привести пользовательский ввод к слагу раздела.

    Понимает слаг, русскую подпись и немецкое название — чтобы работали
    и `-c tiermarkt`, и `-c Животные`, и `-c Tiermarkt`.
    """
    needle = key.strip().casefold()
    for slug, (_emoji, name) in SECTIONS.items():
        german = SITEMAP_NAMES[slug]
        if needle in (slug.casefold(), name.casefold(), german.casefold()):
            return slug
    return key.strip()
