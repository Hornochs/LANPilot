"""Bot settings: checking what an operator entered, and how they are stored.

The settings an operator chose are kept in ``servers.bots`` as a JSON object; NULL means that
LANPilot leaves the bots to the server.
"""

from __future__ import annotations

import json

from lanpilot.core.adapters import BotMode, BotOptions, BotSettings
from lanpilot.i18n import M


class BotSettingsError(ValueError):
    """The settings do not fit the game. The message is safe to show."""


def limit(options: BotOptions, max_players: int) -> int:
    """The largest number for a server with ``max_players`` places (0: unknown)."""
    return min(options.max_count, max_players) if max_players > 0 else options.max_count


def check(options: BotOptions, settings: BotSettings, max_players: int = 0) -> BotSettings:
    """``settings`` if the game offers them; raises ``BotSettingsError`` otherwise."""
    if settings.mode not in options.modes:
        raise BotSettingsError(M("This game does not offer that way of counting bots."))
    if settings.level not in options.levels:
        raise BotSettingsError(M("Pick a difficulty from the list."))
    most = limit(options, max_players)
    if not 0 <= settings.count <= most:
        raise BotSettingsError(M("Enter a number between 0 and {most}.", most=most))
    return settings


def describe(settings: BotSettings) -> dict[str, object]:
    """The settings as plain values, for the database and the audit log."""
    mode = settings.mode.value if settings.mode is not None else None
    return {"count": settings.count, "mode": mode, "level": settings.level}


def dump(settings: BotSettings) -> str:
    return json.dumps(describe(settings))


def load(stored: str | None, options: BotOptions | None) -> BotSettings | None:
    """The stored settings, or ``None`` if there are none or the game no longer offers them
    (an adapter may change between versions)."""
    if stored is None or options is None:
        return None
    try:
        values = json.loads(stored)
        count, mode, level = values["count"], BotMode(values["mode"]), values["level"]
        if type(count) is not int:
            return None
        return check(options, BotSettings(count, mode, level))
    except (ValueError, KeyError, TypeError):
        return None
