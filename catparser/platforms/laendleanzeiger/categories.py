"""Разделы laendleanzeiger.at.

У сайта два уровня: одиннадцать разделов и 46 подразделов. Верхний уровень —
тот самый список, что стоит в выпадающем меню поиска; плитки на главной
странице к нему не сводятся: часть из них («Mode», «Erotik», «Zu verschenken»)
на самом деле подразделы, вынесенные на витрину.

Структура снята с карты категорий сайта, а не выдумана. Дерево задано здесь,
а не вытягивается при каждом запуске: это экономит запрос и сразу даёт русские
подписи.

Ключ раздела — слаг из адреса объявления
(`/anzeigen/tiermarkt/zubehoer-fuer-haustiere/anzeige/…`), у подраздела —
`раздел/подраздел`. Поэтому объявление из карты сайта относится к разделу
и подразделу без единого дополнительного запроса.

Немецкое название раздела нужно отдельно: из него собирается имя файла карты
(`sitemap-laendleanzeiger-articles-by-category-Tiermarkt-1.xml`). Карты бывают
только по верхнему уровню, поэтому подраздел отбирается уже из неё.
"""

from __future__ import annotations

from ...taxonomy import Category, Taxonomy

# Слаг раздела -> (эмодзи, русское название). Порядок задаёт порядок кнопок
# в боте: от крупных разделов к мелким, по числу объявлений на сайте.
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
    """Плоское дерево разделов.

    Подразделы у сайта есть (46 штук), но в боте они не предлагаются: список
    из 57 кнопок оказался неудобным. Объявления подраздела приходят вместе
    с его разделом, так что охват от этого не страдает.
    """
    return Taxonomy(
        [
            Category(id=slug, label=name, level=1, slug=slug)
            for slug, (_emoji, name) in SECTIONS.items()
        ]
    )


def normalize(key: str) -> str:
    """Привести пользовательский ввод к ключу раздела или подраздела.

    Понимает слаг, русскую подпись и немецкое название — чтобы работали
    и `-c tiermarkt`, и `-c Животные`, и `-c Tiermarkt`.
    """
    needle = key.strip().casefold()
    for slug, (_emoji, name) in SECTIONS.items():
        if needle in (slug.casefold(), name.casefold(), SITEMAP_NAMES[slug].casefold()):
            return slug
    return key.strip()

