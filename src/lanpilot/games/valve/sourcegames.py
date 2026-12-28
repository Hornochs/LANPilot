"""Day of Defeat: Source, Half-Life 2: Deathmatch and Team Fortress 2.

All of them are the Source base class with player control, as on CS:Source: their own id
and images, ``mp_restartgame 1`` as the round restart. Measured against real servers:
docs/games/valve.md.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from lanpilot.core.adapters import BotOptions, Capability
from lanpilot.games.valve.common import (
    FRAG_LIMIT,
    ROUND_LIMIT,
    TIME_LIMIT,
    WIN_LIMIT,
    RconBots,
    quota_options,
)
from lanpilot.games.valve.source import Source1PlayerControl
from lanpilot.i18n import M

__all__ = [
    "DayOfDefeatSourceAdapter",
    "HalfLife2DeathmatchAdapter",
    "TeamFortress2Adapter",
]


class DayOfDefeatSourceAdapter(Source1PlayerControl):
    id = "dods"
    name = "Day of Defeat: Source"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "dods", "gamebanana": "10"}


class HalfLife2DeathmatchAdapter(Source1PlayerControl):
    id = "hl2dm"
    name = "Half-Life 2: Deathmatch"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl2dm", "gamebanana": "5"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)


class TeamFortress2Adapter(RconBots, Source1PlayerControl):
    """Its bots come by themselves only when a person joins, and only on maps with a
    navigation mesh."""

    id = "tf2"
    name = "Team Fortress 2"
    family = "valve"
    capabilities = Source1PlayerControl.capabilities | {Capability.BOTS}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "tf2", "gamebanana": "297"}
    limit_fields = (TIME_LIMIT, ROUND_LIMIT, WIN_LIMIT)
    bot_options: ClassVar[BotOptions | None] = quota_options(
        M(
            "The game's bots wait until a person joins (tf_bot_join_after_player), and play only "
            "on maps with a navigation mesh."
        )
    )
    bot_prefix = "tf_bot_"
    bot_kick_command = "tf_bot_kick all"  # needs the word; the plain command does nothing
