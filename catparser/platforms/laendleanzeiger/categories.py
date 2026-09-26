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

# «раздел/подраздел» -> русское название. Порядок внутри раздела — как на сайте.
# Пометка «от фирм» соответствует немецкому `gewerblich`: такие подразделы сайт
# отводит под коммерческие размещения.
SUBSECTIONS: dict[str, str] = {
    "haus-familie/bekleidung-accessoires": "Одежда и аксессуары",
    "haus-familie/haushalt-moebel": "Мебель и быт",
    "haus-familie/kinder-baby-spielzeug": "Детское и игрушки",
    "haus-familie/handwerk-hausbau": "Стройка и ремонт",
    "haus-familie/pflanzen-garten": "Растения и сад",

    "hobby-freizeit/bucher-unterricht": "Книги и обучение",
    "hobby-freizeit/konsolen-spiele": "Консоли и игры",
    "hobby-freizeit/musik-equipment": "Музыкальное оборудование",
    "hobby-freizeit/modellbau-hobby": "Моделизм и хобби",
    "hobby-freizeit/sammlungen-seltenes": "Коллекции и редкости",
    "hobby-freizeit/freizeit-unternehmungen": "Досуг и развлечения",
    "hobby-freizeit/urlaub-reisen": "Отпуск и путешествия",

    "bekanntschaften/partnerschaften-kontakte": "Знакомства и общение",
    "bekanntschaften/erotik": "Эротика",

    "alles-moegliche/biete-kostenlos": "Отдам даром",
    "alles-moegliche/flohmaerkte-flohmarktartikel": "Блошиный рынок",
    "alles-moegliche/alles-moegliche": "Разное",
    "alles-moegliche/alles-moegliche-gewerblich": "Разное (от фирм)",
    "alles-moegliche/restposten-gewerblich": "Остатки (от фирм)",
    "alles-moegliche/veranstaltungen-gewerblich": "Мероприятия (от фирм)",
    "alles-moegliche/geschaeftsbeziehungen-gewerblich": "Деловые связи (от фирм)",
    "alles-moegliche/kapital-versicherungen-gewerblich": "Финансы и страхование (от фирм)",

    "auto-motorrad/automarkt": "Автомобили",
    "auto-motorrad/motorradmarkt": "Мотоциклы",

    "sport-wellness/sport-fitness": "Спорт и фитнес",
    "sport-wellness/wellness-gesundheit": "Здоровье и уход",

    "elektronik/computer": "Компьютеры",
    "elektronik/handy-telefon": "Телефоны",
    "elektronik/hifi-audio-tv-video-foto": "Аудио, ТВ и фото",

    "tiermarkt/zubehoer-fuer-haustiere": "Товары для питомцев",
    "tiermarkt/zubehoer-reit-pferdesport": "Конный инвентарь",
    "tiermarkt/tierschutzvereine-heime": "Приюты",
    "tiermarkt/pferdeboxen-stellplaetze": "Денники и постой",
    "tiermarkt/tierbetreuung": "Передержка",
    "tiermarkt/reitbeteiligungen": "Совместное содержание лошади",
    "tiermarkt/tierfutter": "Корм для животных",
    "tiermarkt/entlaufen-entflogen": "Потерялись и нашлись",

    "immobilienmarkt/kaufobjekte": "Продажа",
    "immobilienmarkt/mietobjekte": "Аренда",

    "landwirtschaft/traktoren": "Тракторы",
    "landwirtschaft/landmaschinen-zubehoer": "Сельхозмашины",
    "landwirtschaft/landwirtschaftliche-werkzeuge": "Сельхозинструмент",
    "landwirtschaft/landwirtschaftliches-zubehoer": "Сельхозпринадлежности",
    "landwirtschaft/futtermittel": "Корма",

    "jobs-business/stellenmarkt": "Вакансии",
    "jobs-business/gewerbe-business": "Бизнес",
}


def parent_of(key: str) -> str:
    """Раздел, которому принадлежит ключ. Для раздела — он сам."""
    return key.split("/", 1)[0]


def subsections_of(section: str) -> list[str]:
    """Ключи подразделов раздела, в порядке объявления."""
    return [key for key in SUBSECTIONS if parent_of(key) == section]


def build_taxonomy() -> Taxonomy:
    """Дерево из двух уровней: разделы и их подразделы."""
    roots: list[Category] = []
    for slug, (_emoji, name) in SECTIONS.items():
        root = Category(id=slug, label=name, level=1, slug=slug)
        root.children = [
            Category(
                id=key,
                label=SUBSECTIONS[key],
                level=2,
                parent_id=slug,
                slug=key.split("/", 1)[1],
            )
            for key in subsections_of(slug)
        ]
        roots.append(root)
    return Taxonomy(roots)


def normalize(key: str) -> str:
    """Привести пользовательский ввод к ключу раздела или подраздела.

    Понимает слаг, русскую подпись и немецкое название — чтобы работали
    и `-c tiermarkt`, и `-c Животные`, и `-c Tiermarkt`, и `-c Автомобили`.
    """
    needle = key.strip().casefold()
    for slug, (_emoji, name) in SECTIONS.items():
        if needle in (slug.casefold(), name.casefold(), SITEMAP_NAMES[slug].casefold()):
            return slug
    for full, name in SUBSECTIONS.items():
        tail = full.split("/", 1)[1]
        if needle in (full.casefold(), tail.casefold(), name.casefold()):
            return full
    return key.strip()


# Плоский список для кнопок бота: разделы и сразу под ними их подразделы.
# Подразделы помечены точкой — видно, что это вложенный выбор, а не ещё один
# раздел. Выбор раздела означает «весь раздел целиком».
CATEGORY_BUTTONS: dict[str, tuple[str, str]] = {}
for _slug, (_emoji, _name) in SECTIONS.items():
    CATEGORY_BUTTONS[_slug] = (_emoji, _name)
    for _key in subsections_of(_slug):
        CATEGORY_BUTTONS[_key] = ("· ", SUBSECTIONS[_key])
