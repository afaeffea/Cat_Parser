"""Командный интерфейс: categories / cities / scrape / export."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date

from . import __version__
from .net.client import Blocked
from .platforms import UnknownPlatform, create as create_platform, default_key, titles
from .taxonomy import CategoryError
from .filters import (
    MAX_EXACT_ACTIVE_LISTINGS,
    FilterError,
    ListingFilter,
    Range,
    parse_date,
    parse_range,
    resolve_sales_field,
)
from .locations import LocationError, resolve_targets
from .net.robots import DisallowedByRobots
from .scraper import ScrapeConfig, Scraper
from .storage import ExportError, build_rows, export, open_cache

log = logging.getLogger("catparser")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m catparser",
        description="Парсер объявлений: обход по категориям выбранной площадки "
        "и фильтры по продавцу.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Примеры:\n"
            "  python -m catparser categories\n"
            "  python -m catparser cities\n"
            "  python -m catparser scrape -c electronics-and-media "
            "--zip 90012 --sales 0-20 --max-pages 2 -o results.csv\n"
            "  python -m catparser scrape -c 1 --city miami seattle "
            "--sales 0-20 --subcategories -o out.xlsx\n"
            "  python -m catparser export --sales 0-5 -o новички.csv\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="подробный лог")
    parser.add_argument(
        "--db", default="offerup.db", help="файл базы (по умолчанию offerup.db)"
    )
    parser.add_argument(
        "-p",
        "--platform",
        default=default_key(),
        choices=sorted(titles()),
        help="площадка для парсинга (по умолчанию %(default)s)",
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL") or None,
        help="DSN PostgreSQL; по умолчанию берётся из DATABASE_URL",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # -- categories ----------------------------------------------------------
    categories = subparsers.add_parser("categories", help="показать дерево категорий")
    categories.add_argument(
        "--refresh", action="store_true", help="перекачать таксономию, игнорируя кэш"
    )
    categories.add_argument(
        "--flat", action="store_true", help="только корневые категории, без подкатегорий"
    )

    # -- cities --------------------------------------------------------------
    cities = subparsers.add_parser("cities", help="показать доступные города")
    cities.add_argument("--cities-file", help="свой CSV: zip,city,state,lat,lon")

    # -- scrape --------------------------------------------------------------
    scrape = subparsers.add_parser("scrape", help="собрать объявления")
    scrape.add_argument(
        "-c", "--category", required=True,
        help="категория: slug (electronics-and-media), cid (1 или 1.2) или название",
    )
    scrape.add_argument(
        "--subcategories", action="store_true",
        help="обойти все подкатегории — снимает потолок в 50 страниц на ленту",
    )

    location_group = scrape.add_argument_group("география")
    location_group.add_argument("--zip", dest="zip_code", help="одна точка по ZIP-коду")
    location_group.add_argument(
        "--city", nargs="+", help="один или несколько городов по названию"
    )
    location_group.add_argument("--cities-file", help="свой CSV со списком городов")
    location_group.add_argument(
        "--limit-cities", type=int, help="взять только первые N городов из файла"
    )

    filter_group = scrape.add_argument_group("фильтры")
    filter_group.add_argument(
        "--sales", default="0-20",
        help="диапазон продаж продавца: 0-20, 5-, -30 (по умолчанию 0-20)",
    )
    filter_group.add_argument(
        "--sales-field", default="items_sold",
        help="метрика: items_sold (по умолчанию), reviews, items_purchased",
    )
    filter_group.add_argument("--price-min", type=float, help="минимальная цена")
    filter_group.add_argument("--price-max", type=float, help="максимальная цена")
    filter_group.add_argument(
        "--exclude-business", action="store_true", help="исключить бизнес-аккаунты"
    )
    filter_group.add_argument(
        "--condition",
        choices=["NEW", "OPEN_BOX", "REFURBISHED", "USED", "BROKEN"],
        help="состояние товара; фильтрует сам сайт, это экономит запросы",
    )
    filter_group.add_argument(
        "--registered-from",
        help="продавец зарегистрирован не раньше: год (2026) или дата ДД-ММ-ГГГГ",
    )
    filter_group.add_argument(
        "--published-from", help="объявление опубликовано не раньше: ДД-ММ-ГГГГ"
    )
    filter_group.add_argument(
        "--max-listings", type=int,
        help="максимум активных объявлений у продавца "
        f"(на OfferUp точно до {MAX_EXACT_ACTIVE_LISTINGS})",
    )
    filter_group.add_argument(
        "--max-reviews", type=int, help="максимум отзывов у продавца"
    )
    filter_group.add_argument(
        "--limit", type=int,
        help="остановиться, как только найдено столько подходящих объявлений",
    )
    filter_group.add_argument(
        "--all-rows", action="store_true",
        help="выгрузить все объявления с колонкой passed_filter, а не только прошедшие",
    )

    network_group = scrape.add_argument_group("сеть")
    network_group.add_argument(
        "--max-pages", type=int, default=10, help="страниц ленты на категорию (макс. 50)"
    )
    network_group.add_argument("--workers", type=int, default=4, help="потоков (по умолчанию 4)")
    network_group.add_argument(
        "--delay", type=float, default=1.0, help="пауза между запросами, с (по умолчанию 1.0)"
    )
    network_group.add_argument("--proxy", help="прокси, напр. http://user:pass@host:port")
    network_group.add_argument(
        "--ignore-robots", action="store_true",
        help="не проверять robots.txt (по умолчанию проверка включена)",
    )

    cache_group = scrape.add_argument_group("кэш")
    cache_group.add_argument("--resume", action="store_true", help="продолжить прерванный обход")
    cache_group.add_argument("--no-cache", action="store_true", help="игнорировать кэш в базе")
    cache_group.add_argument(
        "--refresh-after", type=float, default=24.0,
        help="считать кэш устаревшим через N часов (по умолчанию 24)",
    )

    scrape.add_argument("-o", "--out", default="results.csv", help="файл выгрузки")
    scrape.add_argument("--format", dest="fmt", choices=["csv", "xlsx", "json"])

    # -- export --------------------------------------------------------------
    export_cmd = subparsers.add_parser(
        "export", help="пересобрать выгрузку из базы без обращений к сайту"
    )
    export_cmd.add_argument("--sales", default="0-20", help="диапазон продаж продавца")
    export_cmd.add_argument("--sales-field", default="items_sold")
    export_cmd.add_argument("--price-min", type=float)
    export_cmd.add_argument("--price-max", type=float)
    export_cmd.add_argument("--exclude-business", action="store_true")
    export_cmd.add_argument("--registered-from")
    export_cmd.add_argument("--published-from")
    export_cmd.add_argument("--max-listings", type=int)
    export_cmd.add_argument("--max-reviews", type=int)
    export_cmd.add_argument("--all-rows", action="store_true")
    export_cmd.add_argument("--category", help="ограничить категорией (cid, напр. 1 или 1.2)")
    export_cmd.add_argument("-o", "--out", default="results.csv")
    export_cmd.add_argument("--format", dest="fmt", choices=["csv", "xlsx", "json"])

    # -- bot ------------------------------------------------------------------
    subparsers.add_parser(
        "bot", help="запустить телеграм-бота (нужен BOT_TOKEN в .env)"
    )

    return parser


def _price_range(args: argparse.Namespace) -> Range:
    return Range(args.price_min, args.price_max)


def _registered_from(value: str | None):
    """`--registered-from` принимает и год (2026), и полную дату."""
    if not value:
        return None
    text = value.strip()
    if text.isdigit() and len(text) == 4:
        return date(int(text), 1, 1)
    return parse_date(text)


def build_filter(args: argparse.Namespace) -> ListingFilter:
    """Собрать фильтр из аргументов — общий код для scrape и export."""
    return ListingFilter(
        sales=parse_range(args.sales),
        sales_field=resolve_sales_field(args.sales_field),
        price=_price_range(args),
        exclude_business=args.exclude_business,
        registered_from=_registered_from(getattr(args, "registered_from", None)),
        published_from=parse_date(getattr(args, "published_from", None)),
        max_active_listings=getattr(args, "max_listings", None),
        max_reviews=getattr(args, "max_reviews", None),
    )


# -- команды ----------------------------------------------------------------


def cmd_categories(args: argparse.Namespace) -> int:
    with create_platform(args.platform, delay=0.5) as platform:
        taxonomy = platform.taxonomy(force_refresh=args.refresh)
    print(taxonomy.render(show_children=not args.flat))
    print(f"\nвсего категорий: {len(taxonomy)}")
    return 0


def cmd_cities(args: argparse.Namespace) -> int:
    # Список точек задаёт площадка: у сайтов без географической привязки
    # она одна на всю выдачу.
    with create_platform(args.platform, delay=0.5, respect_robots=False) as platform:
        locations = platform.locations()
    for location in locations:
        print(f"{location.zip_code:>6}  {location.city}, {location.state}")
    print(f"\nвсего точек поиска: {len(locations)}")
    return 0


def cmd_scrape(args: argparse.Namespace) -> int:
    # Площадку поднимаем до разбора географии: список точек задаёт она.
    platform = create_platform(
        args.platform,
        delay=args.delay,
        proxy=args.proxy,
        respect_robots=not args.ignore_robots,
    )
    locations = resolve_targets(
        args.zip_code,
        args.cities_file,
        args.city,
        args.limit_cities,
        pool=platform.locations(),
        finder=platform.find_location,
    )
    listing_filter = build_filter(args)

    print(f"область:  {', '.join(location.label for location in locations)}")
    print(f"фильтр:   {listing_filter.describe()}")
    print(f"страниц:  до {args.max_pages} на категорию\n")

    config = ScrapeConfig(
        categories=[args.category],
        locations=locations,
        listing_filter=listing_filter,
        subcategories=args.subcategories,
        max_pages=args.max_pages,
        workers=args.workers,
        resume=args.resume,
        use_cache=not args.no_cache,
        cache_hours=args.refresh_after,
        db_path=args.db,
        stop_after=args.limit,
        condition=args.condition,
    )

    def progress(label: str, current: int, total: int) -> None:
        print(f"  {label}: {current}/{total}", flush=True)

    with platform, open_cache(args.database_url, args.db) as database:
        scraper = Scraper(platform, database, config, progress=progress)
        listings = scraper.run()

    rows = build_rows(listings, listing_filter)
    if not args.all_rows:
        rows = [row for row in rows if row["passed_filter"]]

    target = export(rows, args.out, args.fmt)
    stats = scraper.stats

    print(f"\nстраниц ленты:      {stats.pages}")
    print(f"плиток всего:       {stats.tiles}")
    print(f"уникальных:         {stats.unique_listings}")
    print(f"скачано деталей:    {stats.fetched}  (из кэша: {stats.from_cache})")
    print(f"без продавца:       {stats.no_seller}")
    print(f"ошибок:             {stats.failed}")
    print(f"прошло фильтр:      {stats.matched}")
    print(f"точек пройдено:     {stats.cities_visited}")
    print(
        f"HTTP-запросов:      {platform.stats['requests']} "
        f"(повторов: {platform.stats['retries']})"
    )
    print(f"\nзаписано строк: {len(rows)} -> {target}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    listing_filter = build_filter(args)
    with open_cache(args.database_url, args.db) as database:
        listings = list(database.iter_listings(category_prefix=args.category))

    rows = build_rows(listings, listing_filter)
    if not args.all_rows:
        rows = [row for row in rows if row["passed_filter"]]
    target = export(rows, args.out, args.fmt)
    print(f"в базе: {len(listings)} | фильтр: {listing_filter.describe()}")
    print(f"записано строк: {len(rows)} -> {target}")
    return 0


def cmd_bot(args: argparse.Namespace) -> int:
    from .bot.app import main as run_bot

    return run_bot()


COMMANDS = {
    "categories": cmd_categories,
    "cities": cmd_cities,
    "scrape": cmd_scrape,
    "export": cmd_export,
    "bot": cmd_bot,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    if not args.verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)

    try:
        return COMMANDS[args.command](args)
    except (FilterError, LocationError, CategoryError, ExportError, UnknownPlatform) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    except DisallowedByRobots as exc:
        print(f"Запрещено robots.txt: {exc}", file=sys.stderr)
        return 3
    except Blocked as exc:
        print(f"Сайт заблокировал запросы: {exc}", file=sys.stderr)
        print("Попробуйте увеличить --delay или уменьшить --workers.", file=sys.stderr)
        return 4
    except KeyboardInterrupt:
        print("\nПрервано. Запустите с --resume, чтобы продолжить.", file=sys.stderr)
        return 130
