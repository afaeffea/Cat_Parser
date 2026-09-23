"""Разделы equirodi.

Разделов на сайте два десятка, и они не меняются годами, поэтому дерево задано
прямо здесь, а не вытягивается с сайта: это экономит запрос и сразу даёт русские
подписи.

Ключ раздела — тот же слаг, что стоит в адресе объявления
(`/annonces/cheval-a-vendre/...`), поэтому объявление из карты сайта относится
к разделу без единого дополнительного запроса.

Подписи с эмодзи лежат здесь же, а не в `bot/labels.py`: иначе список разделов
пришлось бы держать в двух местах и он бы разъехался.
"""

from __future__ import annotations

from ...taxonomy import Category, Taxonomy

# Разделы-магазины: товары там продаёт сама площадка через корзину
# («Ajouter au panier», доставка Chronopost), а продавца-человека у них нет —
# блока `user_grey_block` на странице просто не существует. Фильтры бота все
# про продавца, поэтому такой раздел не вернул бы ни одного объявления.
# Держим список здесь, чтобы было видно, что они пропущены сознательно.
SHOP_SECTIONS = {
    "selle-a-vendre": "Сёдла",
    "materiel-equitation": "Снаряжение для верховой езды",
}

# Слаг раздела -> (эмодзи, русское название). Порядок задаёт порядок кнопок
# в боте: от крупных разделов к мелким, по числу объявлений на сайте.
SECTIONS: dict[str, tuple[str, str]] = {
    "cheval-a-vendre": ("🐎", "Лошади"),
    "poney-a-vendre": ("🐴", "Пони"),
    "etalon": ("🏆", "Жеребцы-производители"),
    "ane-a-vendre": ("🫏", "Ослы"),
    "van-a-vendre": ("🚐", "Коневозные прицепы"),
    "camion-a-vendre": ("🚚", "Коневозы"),
    "remorque-a-vendre": ("🛻", "Прицепы"),
    "attelage-a-vendre": ("🛞", "Экипажи и упряжь"),
    "materiel-agricole-a-vendre": ("🚜", "Сельхозтехника"),
    "pension-chevaux": ("🏇", "Постой лошадей"),
    "immobilier-equestre": ("🏡", "Конная недвижимость"),
    "immobilier-rural": ("🌾", "Загородная недвижимость"),
    "immobilier-agricole": ("🚧", "Сельхознедвижимость"),
    "hebergement-equestre": ("🛏️", "Размещение с лошадьми"),
    "randonnee-a-cheval": ("🥾", "Конные походы"),
    "stage-equitation": ("📚", "Стажировки и сборы"),
    "offre-emploi-equitation": ("💼", "Вакансии"),
    "cv-equitation": ("📄", "Резюме"),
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

    Понимает и слаг, и русскую подпись — чтобы `-c Лошади` тоже работало.
    """
    needle = key.strip().casefold()
    for slug, (_emoji, name) in SECTIONS.items():
        if needle in (slug.casefold(), name.casefold()):
            return slug
    return key.strip()
