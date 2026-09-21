"""Экран профиля пользователя: баланс, бонусы, подписка."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

# Пока оплат нет, все значения нулевые — таблица `users` уже готова их принять.
NO_SUBSCRIPTION = "❌ Подписка не активна"


def _bonus_text(minutes: int) -> str:
    hours, rest = divmod(max(0, int(minutes)), 60)
    return f"{hours} часов {rest} минут"


def _money(value: float) -> str:
    return f"{float(value or 0):.1f} $"


def subscription_line(until: str | None) -> str:
    """Строка статуса подписки: активна до даты либо не активна."""
    if not until:
        return NO_SUBSCRIPTION
    try:
        expires = datetime.fromisoformat(str(until).replace("Z", "+00:00"))
    except ValueError:
        return NO_SUBSCRIPTION
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= datetime.now(timezone.utc):
        return NO_SUBSCRIPTION
    return f"✅ Подписка активна до {expires:%d-%m-%Y}"


def render(user: dict[str, Any]) -> str:
    """Подпись экрана профиля."""
    return "\n".join(
        [
            f"<blockquote>🧿 <b>Профиль</b>\n"
            f"👤 ID: <code>{user['user_id']}</code></blockquote>",
            "",
            "📱 Ваши бонусы:",
            f"👤 {_bonus_text(user['bonus_minutes'])}",
            "",
            "💳 Ваш текущий баланс:",
            f"👤 {_money(user['balance'])}",
            "",
            "🧾 Всего подписок куплено на сумму:",
            f"👤 {_money(user['total_spent'])}",
            "",
            subscription_line(user.get("subscription_until")),
        ]
    )
