"""Точка входа: python -m offerup_parser"""

from __future__ import annotations

import sys


def _force_utf8() -> None:
    """Консоль Windows по умолчанию в cp1251 и падает на эмодзи и é в заголовках."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


_force_utf8()

from .cli import main  # noqa: E402  (импорт после настройки кодировки)

if __name__ == "__main__":
    sys.exit(main())
