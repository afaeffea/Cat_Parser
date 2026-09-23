"""Точки поиска: загрузка городов из CSV и разбор аргументов командной строки.

Выдача OfferUp привязана к координатам (радиус по умолчанию — 30 миль), поэтому
географию задаёт не URL, а cookie `ou.location`. Здесь всё, что нужно для её сборки.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Callable

from .models import SearchLocation

DEFAULT_CITIES_FILE = Path(__file__).resolve().parent.parent / "data" / "cities.csv"

REQUIRED_COLUMNS = {"zip", "city", "state", "lat", "lon"}


class LocationError(ValueError):
    """Город не найден или файл со списком городов некорректен."""


def load_cities(path: str | Path | None = None) -> list[SearchLocation]:
    """Прочитать CSV `zip,city,state,lat,lon`."""
    csv_path = Path(path) if path else DEFAULT_CITIES_FILE
    if not csv_path.exists():
        raise LocationError(f"файл со списком городов не найден: {csv_path}")

    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise LocationError(
                f"в {csv_path} не хватает колонок: {', '.join(sorted(missing))}"
            )

        locations: list[SearchLocation] = []
        for line_no, row in enumerate(reader, start=2):
            try:
                locations.append(
                    SearchLocation(
                        # ZIP-коды вроде 02108 обязаны сохранить ведущий ноль.
                        zip_code=row["zip"].strip(),
                        city=row["city"].strip(),
                        state=row["state"].strip().upper(),
                        latitude=float(row["lat"]),
                        longitude=float(row["lon"]),
                    )
                )
            except (ValueError, AttributeError) as exc:
                raise LocationError(f"{csv_path}, строка {line_no}: {exc}") from exc

    if not locations:
        raise LocationError(f"{csv_path} не содержит ни одного города")
    return locations


def find_location(query: str, cities: list[SearchLocation] | None = None) -> SearchLocation:
    """Найти город по ZIP-коду или по названию (регистр не важен)."""
    pool = cities if cities is not None else load_cities()
    needle = query.strip().lower()

    for location in pool:
        if location.zip_code.lower() == needle:
            return location
    for location in pool:
        if location.city.lower() == needle:
            return location
    # Частичное совпадение — удобно для "san fran" и опечаток в конце строки.
    partial = [loc for loc in pool if needle in loc.city.lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        raise LocationError(
            f"'{query}' подходит нескольким городам: "
            + ", ".join(loc.label for loc in partial[:5])
        )
    raise LocationError(
        f"город '{query}' не найден в списке. "
        "Посмотрите доступные: python -m catparser cities"
    )


def resolve_targets(
    zip_code: str | None,
    cities_file: str | Path | None,
    city_names: list[str] | None,
    limit: int | None,
    pool: list[SearchLocation] | None = None,
    finder: Callable[[str], SearchLocation] | None = None,
) -> list[SearchLocation]:
    """Собрать итоговый список точек обхода из аргументов CLI.

    Приоритет: `--zip` (одна точка) > `--city` (перечисление) > весь список.

    `pool` и `finder` задаёт площадка: у OfferUp это 128 городов США из CSV,
    у сайтов без географической привязки — одна точка на всю выдачу.
    """
    if pool is None:
        pool = load_cities(cities_file)
    if finder is None:
        def finder(name: str) -> SearchLocation:
            return find_location(name, pool)

    if zip_code:
        targets = [finder(zip_code)]
    elif city_names:
        targets = [finder(name) for name in city_names]
    else:
        targets = pool

    # Дедупликация с сохранением порядка: один и тот же город мог прийти дважды.
    seen: set[str] = set()
    unique: list[SearchLocation] = []
    for location in targets:
        if location.zip_code not in seen:
            seen.add(location.zip_code)
            unique.append(location)

    return unique[:limit] if limit else unique
