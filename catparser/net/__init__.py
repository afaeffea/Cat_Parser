"""Сетевой слой: HTTP-клиент, robots.txt и заголовки браузера."""

from .client import Blocked, HttpClient
from .robots import DisallowedByRobots, RobotsPolicy

__all__ = ["HttpClient", "Blocked", "RobotsPolicy", "DisallowedByRobots"]
