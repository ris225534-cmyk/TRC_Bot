from __future__ import annotations

import random
from dataclasses import dataclass


RICE_COOLDOWN_SECONDS = 24 * 60 * 60


@dataclass(frozen=True, slots=True)
class RiceLevel:
    threshold: int
    title: str


RICE_LEVELS: tuple[RiceLevel, ...] = (
    RiceLevel(0, "Сырой рис"),
    RiceLevel(5, "Промытый рис"),
    RiceLevel(10, "Вареный рис"),
    RiceLevel(15, "Горячий рис"),
    RiceLevel(20, "Вкусный рис"),
    RiceLevel(25, "Плов"),
    RiceLevel(30, "Онигири"),
    RiceLevel(35, "Рис с карри"),
    RiceLevel(40, "Фирменный рис"),
    RiceLevel(50, "Рис TRC"),
)


def resolve_rice_level(rep: int) -> RiceLevel:
    """Return the current level for a reputation value."""
    current_level = RICE_LEVELS[0]
    for level in RICE_LEVELS:
        if rep >= level.threshold:
            current_level = level
        else:
            break
    return current_level


def get_next_rice_level(rep: int) -> RiceLevel | None:
    """Return the next level above the current reputation, if any."""
    for level in RICE_LEVELS:
        if rep < level.threshold:
            return level
    return None


def build_rice_progress_bar(rep: int, *, width: int = 10) -> str:
    """Return a compact rice-style progress bar."""
    current_level = resolve_rice_level(rep)
    next_level = get_next_rice_level(rep)
    if next_level is None:
        return "🍚 " + ("▰" * width) + " MAX"

    span = max(1, next_level.threshold - current_level.threshold)
    progressed = max(0, rep - current_level.threshold)
    filled = max(0, min(width, round((progressed / span) * width)))
    empty = width - filled
    return f"🍚 {'▰' * filled}{'▱' * empty} {rep}/{next_level.threshold}"


def format_rice_cooldown(seconds_left: int) -> str:
    """Format a human-readable cooldown string."""
    total_seconds = max(0, int(seconds_left))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, _ = divmod(remainder, 60)
    if hours and minutes:
        return f"{hours} ч {minutes} мин"
    if hours:
        return f"{hours} ч"
    if minutes:
        return f"{minutes} мин"
    return "меньше минуты"


def roll_rice_amount() -> int:
    """Return the gifted reputation amount with a small rare bonus chance."""
    roll = random.random()
    if roll < 0.01:
        return 3
    if roll < 0.05:
        return 2
    return 1
