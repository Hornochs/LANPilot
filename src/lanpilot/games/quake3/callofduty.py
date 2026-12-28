"""Call of Duty (1.5), United Offensive (1.51), Call of Duty 2 (1.3), Call of Duty 4 (CoD4X
1.8, which LAN parties run instead of the stock 1.7 server) and World at War (1.7).

Call of Duty and United Offensive keep their multiplayer maps as bsp files in ``maps/mp``,
Call of Duty 2 as d3dbsp files there, so ``dir`` lists them. Call of Duty 4 and World at War
load maps from fast files and cannot list them (CoD4X has no ``dir``, WaW's finds nothing):
their list is the stock maps from the catalogue plus every map named in ``sv_mapRotation``
(where custom maps are configured). None offers a ban: they ban by player id, which LAN
players without a key share (measured on CoD4X: bots all have id 0). Facts:
docs/games/quake3.md.

Every game type has limits of its own (``scr_<game type>_timelimit`` and ``_scorelimit``); the
running match takes new ones over within a second.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import ClassVar

from pydantic import Field

from lanpilot.core import catalog
from lanpilot.core.adapters import LimitField, Limits
from lanpilot.games.quake3.common import (
    MAP_NAME,
    Quake3Connection,
    Quake3FamilyAdapter,
    cvar_value,
    directory_maps,
    rotation_maps,
)
from lanpilot.i18n import M

TIME_LIMIT = LimitField("timelimit", M("Time limit"), M("minutes"))
ROUND_TIME_LIMIT = LimitField("timelimit", M("Time limit per round"), M("minutes"))
SCORE_LIMIT = LimitField("scorelimit", M("Score limit"), most=10_000)
ROUND_WIN_LIMIT = LimitField("scorelimit", M("Rounds to win"))
WAR_SCORE_LIMIT = LimitField("scorelimit", M("Score limit"), most=5)  # the game takes no more
# Game types that are played in rounds: a team scores one point per round it wins.
ROUND_GAME_TYPES = frozenset({"sd", "re", "sab"})


class CallOfDutyFamily(Quake3FamilyAdapter):
    """What all Call of Duty games share. Not registered itself."""

    #: Whether the time limit is the one of a round in game types with rounds.
    time_per_round: ClassVar[bool] = False

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        rounds = code in ROUND_GAME_TYPES
        time = ROUND_TIME_LIMIT if rounds and self.time_per_round else TIME_LIMIT
        score = ROUND_WIN_LIMIT if rounds else SCORE_LIMIT
        return {f"scr_{code}_{field.key}": field for field in (time, score)}


class CallOfDutyConnection(Quake3Connection):
    port: int = Field(
        default=28960,
        title=M("Port"),
        description=M("The game port; status and RCON use it too."),
        ge=1,
        le=65535,
    )


class CallOfDutyAdapter(CallOfDutyFamily):
    id = "cod"
    name = "Call of Duty"
    connection_schema = CallOfDutyConnection
    game_types: ClassVar[Mapping[str, str]] = {
        "dm": "Deathmatch",
        "tdm": "Team Deathmatch",
        "sd": "Search and Destroy",
        "re": "Retrieval",
        "bel": "Behind Enemy Lines",
        "hq": "Headquarters",
    }
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "cod"}
    # No fast_restart in Call of Duty 1; map_restart keeps the players.

    async def _reported_maps(self) -> list[str]:
        return directory_maps(await self._execute("dir maps/mp bsp"))

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("gamename", "").lower() == "call of duty"


class CallOfDutyUnitedOffensiveAdapter(CallOfDutyAdapter):
    """United Offensive (1.51): the commands of Call of Duty 1, with three more game types;
    ``dir maps/mp bsp`` lists its maps and those of Call of Duty."""

    id = "coduo"
    name = "Call of Duty: United Offensive"
    game_types: ClassVar[Mapping[str, str]] = {
        **CallOfDutyAdapter.game_types,
        "bas": "Base Assault",
        "ctf": "Capture the Flag",
        "dom": "Domination",
    }
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "uo"}
    #: Its own game types read the score limit only when a match starts.
    late_game_types: ClassVar[Mapping[str, str]] = {
        "Base Assault": "bas",
        "Capture the Flag": "ctf",
        "Domination": "dom",
    }

    async def read_limits(self) -> Limits:
        limits = await super().read_limits()
        code = self.late_game_types.get(limits.game_type)
        if code is None:
            return limits
        name = f"ui_{code}_scorelimit"  # what the running match uses
        running = cvar_value(await self._execute(name), name)
        waits = running is not None and running != str(limits.values[SCORE_LIMIT.key])
        return replace(limits, pending=waits)

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("gamename", "").lower() == "cod:united offensive"


class CallOfDuty2Adapter(CallOfDutyFamily):
    """Call of Duty 2 (1.3): maps are ``.d3dbsp`` files in ``maps/mp``; restarts as on
    CoD4; the kick takes the slot only."""

    id = "cod2"
    name = "Call of Duty 2"
    connection_schema = CallOfDutyConnection
    game_types: ClassVar[Mapping[str, str]] = {
        "dm": "Deathmatch",
        "tdm": "Team Deathmatch",
        "sd": "Search and Destroy",
        "hq": "Headquarters",
        "ctf": "Capture the Flag",
    }
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "cod2"}
    soft_restart = "fast_restart"
    hard_restart = "map_restart"

    async def _reported_maps(self) -> list[str]:
        return directory_maps(await self._execute("dir maps/mp d3dbsp"), "d3dbsp")

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("gamename", "").lower() == "call of duty 2"


async def stock_and_rotation_maps(adapter: Quake3FamilyAdapter) -> list[str]:
    """The catalogue's stock maps of the game, then the maps of ``sv_mapRotation``."""
    names = dict.fromkeys(catalog.load().keys(adapter.id))
    rotation = cvar_value(await adapter._execute("sv_mapRotation"), "sv_mapRotation")
    names.update(dict.fromkeys(rotation_maps(rotation or "")))
    return [name for name in names if MAP_NAME.fullmatch(name)]


class CallOfDuty4Adapter(CallOfDutyFamily):
    time_per_round = True
    id = "cod4"
    name = "Call of Duty 4: Modern Warfare"
    connection_schema = CallOfDutyConnection
    game_types: ClassVar[Mapping[str, str]] = {
        "dm": "Free-for-all",
        "war": "Team Deathmatch",
        "sd": "Search and Destroy",
        "sab": "Sabotage",
        "dom": "Domination",
        "koth": "Headquarters",
    }
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "cod4"}
    soft_restart = "fast_restart"  # the round, players and level stay
    hard_restart = "map_restart"  # reloads the level; players stay connected
    kick_takes_reason = True
    open_without_flag = "0"
    rcon_interval_seconds = 0.0  # CoD4X answers every command, however close

    async def _reported_maps(self) -> list[str]:
        return await stock_and_rotation_maps(self)

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("gamename", "").lower() == "call of duty 4"


class CallOfDutyWorldAtWarAdapter(CallOfDutyFamily):
    time_per_round = True
    id = "codwaw"
    name = "Call of Duty: World at War"
    connection_schema = CallOfDutyConnection
    game_types: ClassVar[Mapping[str, str]] = {
        "dm": "Free-for-all",
        "tdm": "Team Deathmatch",
        "sd": "Search and Destroy",
        "sab": "Sabotage",
        "dom": "Domination",
        "koth": "Headquarters",
        "ctf": "Capture the Flag",
        "twar": "War",
    }
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "codww"}
    soft_restart = "fast_restart"
    hard_restart = "map_restart"  # reloads the level and keeps the game type

    def _limit_fields(self, code: str) -> dict[str, LimitField]:
        fields = super()._limit_fields(code)
        if code == "twar":
            fields["scr_twar_scorelimit"] = WAR_SCORE_LIMIT
        return fields

    # clientkick takes the slot only; with a reason it prints its usage and kicks nobody.

    async def _reported_maps(self) -> list[str]:
        return await stock_and_rotation_maps(self)

    @classmethod
    def _is_mine(cls, info: Mapping[str, str]) -> bool:
        return info.get("gamename", "").lower() == "call of duty: world at war"
