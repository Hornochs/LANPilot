"""Half-Life Deathmatch and the GoldSrc mods: Team Fortress Classic, Day of Defeat, Opposing
Force and Counter-Strike: Condition Zero.

All of them are the GoldSrc base class with their own id, images and round restart. Measured
against real servers (HLDS build 10211): docs/games/valve.md.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from lanpilot.core.adapters import BotMode, BotOptions, Capability
from lanpilot.games.valve.common import (
    BOT_HINT,
    FRAG_LIMIT,
    ROUND_LIMIT,
    TIME_LIMIT,
    UNPLAYABLE_IN_MODS,
    WIN_LIMIT,
    RconBots,
    quota_options,
)
from lanpilot.games.valve.goldsrc import (
    COUNTER_STRIKE_MODELS,
    GOLDSRC_CAPABILITIES,
    GoldSrcAdapter,
)

__all__ = [
    "ConditionZeroAdapter",
    "DayOfDefeatAdapter",
    "HalfLifeDeathmatchAdapter",
    "OpposingForceAdapter",
    "TeamFortressClassicAdapter",
]


class HalfLifeDeathmatchAdapter(GoldSrcAdapter):
    """No round restart: Half-Life has no command for one, only ``restart``."""

    id = "hldm"
    name = "Half-Life Deathmatch"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "34"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)


class TeamFortressClassicAdapter(GoldSrcAdapter):
    """No round restart, as on Half-Life."""

    id = "tfc"
    name = "Team Fortress Classic"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "tfc", "gamebanana": "284"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)
    unplayable_maps = UNPLAYABLE_IN_MODS


class DayOfDefeatAdapter(GoldSrcAdapter):
    """Day of Defeat restarts a round with ``mp_clan_restartround``. A server without
    players keeps the value set (also across a map change) and restarts once a round runs,
    which does no harm; the restart itself has not been seen with players yet."""

    id = "dod"
    name = "Day of Defeat"
    family = "valve"
    capabilities = GOLDSRC_CAPABILITIES | {Capability.RESTART_SOFT}
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "dod", "gamebanana": "11"}
    soft_restart_command = "mp_clan_restartround 1"
    unplayable_maps = UNPLAYABLE_IN_MODS


class OpposingForceAdapter(GoldSrcAdapter):
    """No round restart, as on Half-Life. GameTracker files its maps under Half-Life."""

    id = "opfor"
    name = "Half-Life: Opposing Force"
    family = "valve"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "hl", "gamebanana": "262"}
    limit_fields = (TIME_LIMIT, FRAG_LIMIT)


class ConditionZeroAdapter(RconBots, GoldSrcAdapter):
    """Condition Zero restarts a round like Counter-Strike 1.6. Of the two, only Condition Zero
    has bots, always a fixed number of them."""

    id = "czero"
    name = "Counter-Strike: Condition Zero"
    family = "counterstrike"
    capabilities = GOLDSRC_CAPABILITIES | {Capability.RESTART_SOFT, Capability.BOTS}
    bot_options: ClassVar[BotOptions | None] = quota_options(BOT_HINT, (BotMode.FIXED,))
    bot_quota_modes = False
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "czero", "gamebanana": "7"}
    soft_restart_command = "sv_restart 1"
    limit_fields = (TIME_LIMIT, ROUND_LIMIT, WIN_LIMIT)
    team_models = COUNTER_STRIKE_MODELS
