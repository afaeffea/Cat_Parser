"""Соблюдение robots.txt.

Штатный `urllib.robotparser` не понимает шаблоны с `*` и `$`, а у OfferUp правила
именно такие (`Disallow: *q=`, `Disallow: *sort=`). Поэтому здесь свой матчер,
работающий по правилам Google: шаблон превращается в регулярное выражение,
побеждает самое длинное совпадение, при равной длине приоритет у Allow.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass

import httpx

from .useragents import browser_headers

ROBOTS_URL_TEMPLATE = "{origin}/robots.txt"


class DisallowedByRobots(RuntimeError):
    """URL запрещён robots.txt — запрос не выполняется."""


def _pattern_to_regex(pattern: str) -> re.Pattern[str]:
    """`/item/*/message` -> регулярка. `$` в конце означает конец строки."""
    anchored_end = pattern.endswith("$")
    if anchored_end:
        pattern = pattern[:-1]
    parts = [re.escape(part) for part in pattern.split("*")]
    body = ".*".join(parts)
    return re.compile("^" + body + ("$" if anchored_end else ""))


@dataclass
class _Rule:
    pattern: str
    allow: bool
    regex: re.Pattern[str]

    def matches(self, path: str) -> bool:
        return self.regex.match(path) is not None


class RobotsPolicy:
    """Правила для нашего user-agent (группа `*`)."""

    def __init__(self, rules: list[_Rule]) -> None:
        self._rules = rules

    @classmethod
    def fetch(
        cls,
        origin: str,
        client: httpx.Client | None = None,
        timeout: float = 30.0,
    ) -> "RobotsPolicy":
        """Скачать и разобрать robots.txt. При сетевой ошибке — пустые правила.

        Пустые правила означают «всё разрешено»: сознательный выбор, иначе временная
        недоступность robots.txt полностью блокировала бы работу парсера.
        """
        url = ROBOTS_URL_TEMPLATE.format(origin=origin.rstrip("/"))
        try:
            if client is not None:
                response = client.get(url, timeout=timeout)
            else:
                # Без браузерного User-Agent сайт может отдать 403 даже на robots.txt.
                response = httpx.get(
                    url, timeout=timeout, headers=browser_headers(), follow_redirects=True
                )
            response.raise_for_status()
        except httpx.HTTPError:
            return cls([])
        return cls.parse(response.text)

    @classmethod
    def parse(cls, text: str) -> "RobotsPolicy":
        rules: list[_Rule] = []
        # Берём только группу `User-agent: *`. Именованные группы (AhrefsBot и прочие)
        # нас не касаются — мы представляемся обычным браузером.
        in_star_group = False
        previous_was_agent = False
        for raw_line in text.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line or ":" not in line:
                continue
            field, _, value = line.partition(":")
            field = field.strip().lower()
            value = value.strip()

            if field == "user-agent":
                # Несколько подряд идущих User-agent относятся к одной группе правил.
                if not previous_was_agent:
                    in_star_group = False
                if value == "*":
                    in_star_group = True
                previous_was_agent = True
                continue

            previous_was_agent = False
            if not in_star_group or field not in ("allow", "disallow"):
                continue
            if field == "disallow" and not value:
                continue  # `Disallow:` без значения ничего не запрещает
            if value:
                rules.append(_Rule(value, field == "allow", _pattern_to_regex(value)))
        return cls(rules)

    def is_allowed(self, url: str) -> bool:
        parsed = urllib.parse.urlsplit(url)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        best: _Rule | None = None
        for rule in self._rules:
            if not rule.matches(path):
                continue
            if best is None or len(rule.pattern) > len(best.pattern):
                best = rule
            elif len(rule.pattern) == len(best.pattern) and rule.allow:
                best = rule  # при равной длине Allow важнее Disallow
        return True if best is None else best.allow

    def check(self, url: str) -> None:
        """Бросить `DisallowedByRobots`, если URL запрещён."""
        if not self.is_allowed(url):
            raise DisallowedByRobots(f"robots.txt запрещает обращение к {url}")
