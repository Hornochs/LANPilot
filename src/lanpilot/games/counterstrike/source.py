"""Counter-Strike: Source, CS:GO and CS2 (Source and Source 2 engines, Source RCON).

Everything but CS2's players and workshop maps comes from the Source base classes. Protocol
facts and how they were measured: docs/games/counter-strike.md.

CS:GO and CS2 have game modes (``modes.py``). The server query does not name the one that runs,
so LANPilot asks for it over RCON when a new map runs, and once a minute.
"""

from __future__ import annotations

import dataclasses
import re
import time
from collections.abc import Mapping, Sequence
from typing import ClassVar

from lanpilot.core.adapters import (
    AdapterError,
    BotOptions,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    LimitField,
    MapRef,
    Player,
    Rotation,
    RotationFile,
    RotationScope,
    ServerStatus,
    answer_lines,
)
from lanpilot.games.counterstrike.modes import (
    CONFIG_NAMES,
    CS2_MODES,
    CSGO_MODES,
    GameMode,
    by_name,
    by_numbers,
    sort_maps,
)
from lanpilot.games.valve.common import (
    ADAPTING_BOTS_HINT,
    MAP_NAME,
    MAX_NAME_LENGTH,
    ROUND_LIMIT,
    STATS_INTERVAL_SECONDS,
    TIME_LIMIT,
    WIN_LIMIT,
    RconBots,
    RconPlayers,
    checked_names,
    ip_of,
    quota_options,
    variable_value,
)
from lanpilot.games.valve.scripted import ScriptedRotation
from lanpilot.games.valve.source import (
    WORKSHOP,
    Source1PlayerControl,
    SourceAdapter,
    SourceConnection,
    parse_maps,
    parse_status,
)
from lanpilot.i18n import M

__all__ = [
    "CounterStrike2Adapter",
    "CounterStrikeGlobalOffensiveAdapter",
    "CounterStrikeSourceAdapter",
    "SourceConnection",
    "parse_maps",
    "parse_status",
    "parse_workshop_maps",
]


VOTE = "mp_endmatch_votenextmap"
MAP_GROUP = "mg_lanpilot"
TEAMS: Mapping[int, str] = {1: "Spectator", 2: "T", 3: "CT"}
# A player in CS2's answer to "status", below the line "---------players--------":
#      id     time ping loss      state   rate adr name
#       2    01:23   15    0     active 786432 10.0.0.5:27005 'Ada'
#       3      BOT    0    0     active      0 'Kadeem'
#   65535 [NoChan]    0    0 challenging      0unknown ''        <- a free place
CS2_PLAYER = re.compile(
    r"(?P<id>[0-9]{1,5})\s+(?P<time>BOT|[0-9:]{4,12})\s+(?P<ping>[0-9]{1,6})\s+[0-9]{1,6}\s+\S+"
    r"\s+[0-9]{1,9}(?:\s+(?P<address>[^\s']\S*))?\s+'(?P<name>.*)'"
)
CS2_PLAYERS = "-players-"


class CounterStrikeSourceAdapter(RconBots, ScriptedRotation):
    capabilities = ScriptedRotation.capabilities | {Capability.BOTS}
    id = "css"
    family = "counterstrike"
    name = "Counter-Strike: Source"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "css", "gamebanana": "2"}
    limit_fields = (TIME_LIMIT, ROUND_LIMIT, WIN_LIMIT)
    teams = TEAMS


class GameModes(SourceAdapter):
    """``game_type`` and ``game_mode``: set over RCON, they count for the next map that is
    loaded and stay for the maps after it; no restart of the server is needed. A restart of the
    server brings back the mode of its command line. Not registered itself."""

    modes: ClassVar[tuple[GameMode, ...]]

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._mode: str | None = None
        self._mode_of: str | None = None  # the map that ran when LANPilot asked
        self._mode_checked_at = 0.0

    async def query(self) -> ServerStatus:
        status = await super().query()
        level = status.map.key if status.map is not None else ""
        now = time.monotonic()
        if level != self._mode_of or now - self._mode_checked_at >= STATS_INTERVAL_SECONDS:
            self._mode_of, self._mode_checked_at = level, now
            try:
                self._mode = await self._game_type()
            except AdapterError:
                self._mode = None  # the status must work without remote control
        return dataclasses.replace(status, game_type=self._mode or None)

    async def _game_type(self) -> str:
        game_type = variable_value(await self._execute("game_type"), "game_type")
        game_mode = variable_value(await self._execute("game_mode"), "game_mode")
        mode = by_numbers(self.modes, game_type or "", game_mode or "")
        return mode.name if mode is not None else ""

    async def list_maps(self) -> Sequence[MapRef]:
        return sort_maps(self.modes, await super().list_maps())

    async def change_map(self, target: MapRef) -> None:
        mode = by_name(self.modes, target.game_type) if target.game_type else None
        if target.game_type and mode is None:
            raise CommandRejectedError(M("This map or game type cannot be sent to the server."))
        if mode is None or not MAP_NAME.fullmatch(target.key):
            await super().change_map(target)
            return
        before = by_name(self.modes, await self._game_type())
        await self._set_mode(mode)
        try:
            await super().change_map(target)
        except CommandRejectedError:
            # Otherwise the server would load its next map with the new mode.
            if before is not None:
                await self._set_mode(before)
            raise
        self._mode_of = None

    # --- the order of the maps ----------------------------------------------------------

    rotation_scope = RotationScope.PER_GAME_TYPE
    rotation_hint = M(
        "While LANPilot sets the order, the players do not vote on the next map "
        "(mp_endmatch_votenextmap): their vote would win."
    )

    @classmethod
    def in_rotation(cls, item: MapRef) -> bool:
        return item.extra.get(WORKSHOP) != "1"  # nextlevel finds the server's own maps only

    async def read_rotation(self) -> Rotation:
        current = await super().read_rotation()
        vote = variable_value(await self._execute(VOTE), VOTE)
        votes = vote is not None and vote.lower() not in ("0", "false")
        # With a vote at the end of the match, nextlevel says nothing about what comes.
        coming = None if votes else current.next
        return Rotation(await self._game_type(), (), coming, "1" if votes else "0")

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        # The configuration of the game mode switches the vote on again with every map.
        await self._execute(f"{VOTE} {'1' if not maps and source == '1' else '0'}")
        await super().set_rotation(maps, first)

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        mode = by_name(self.modes, game_type)
        names = CONFIG_NAMES.get((mode.game_type, mode.game_mode)) if mode else None
        listed = "".join(f'\t\t\t\t"{name}"\t\t""\n' for name in checked_names(maps))
        modes = ""
        if names is not None:
            modes = (
                '\t"gameTypes"\n\t{\n'
                f'\t\t"{names[0]}"\n\t\t{{\n\t\t\t"gameModes"\n\t\t\t{{\n'
                f'\t\t\t\t"{names[1]}"\n\t\t\t\t{{\n'
                f'\t\t\t\t\t"mapgroupsMP"\n\t\t\t\t\t{{\n\t\t\t\t\t\t"{MAP_GROUP}"\t\t""\n'
                "\t\t\t\t\t}\n\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n"
            )
        text = (
            f'"GameModes_Server.txt"\n{{\n{modes}\t"mapgroups"\n\t{{\n'
            f'\t\t"{MAP_GROUP}"\n\t\t{{\n\t\t\t"name"\t\t"{MAP_GROUP}"\n'
            f'\t\t\t"maps"\n\t\t\t{{\n{listed}\t\t\t}}\n\t\t}}\n\t}}\n}}\n'
        )
        return RotationFile(
            "gamemodes_server.txt",
            text,
            M(
                "Put this file into the csgo folder on the server and start the server with "
                "'+mapgroup {group}'. If you have such a file already, add the map group to it.",
                group=MAP_GROUP,
            ),
        )

    async def _set_mode(self, mode: GameMode) -> None:
        await self._execute(f"game_type {mode.game_type}")
        await self._execute(f"game_mode {mode.game_mode}")

    def _fields(self, game_type: str) -> tuple[LimitField, ...]:
        mode = by_name(self.modes, game_type)
        if mode is None or not mode.timed:
            return ()
        return (TIME_LIMIT, ROUND_LIMIT) if mode.rounds else (TIME_LIMIT,)


class CounterStrikeGlobalOffensiveAdapter(RconBots, GameModes, Source1PlayerControl):
    """The configuration of the game mode (``gamemode_*.cfg``) sets the bots with every map."""

    bot_options: ClassVar[BotOptions | None] = quota_options(ADAPTING_BOTS_HINT)
    bots_adapt = True
    capabilities = Source1PlayerControl.capabilities | {Capability.BOTS}
    modes = CSGO_MODES
    teams = TEAMS
    scores = False  # its scripts cannot read them
    client_rate = "64"  # nor the player's own; the game's standard, and the least a server takes
    common_game_types = tuple(mode.name for mode in CSGO_MODES)
    id = "csgo"
    family = "counterstrike"
    name = "Counter-Strike: Global Offensive"
    image_lookup: ClassVar[Mapping[str, str]] = {
        "gametracker": "csgo",
        "gamebanana": "4660",
        "steam_app": "730",
    }


class CounterStrike2Adapter(RconBots, RconPlayers, GameModes):
    """CS2 prints nothing for ``stats``, so it has no load values. No command of its console
    tells the team of a player, and it has no address filter (``addip``) for a ban."""

    capabilities = SourceAdapter.capabilities | {
        Capability.BOTS,
        Capability.PLAYERS,
        Capability.KICK,
    }
    bot_options: ClassVar[BotOptions | None] = quota_options(ADAPTING_BOTS_HINT)
    bots_adapt = True

    id = "cs2"
    family = "counterstrike"
    name = "Counter-Strike 2"
    # GameTracker has no CS2 section; its CS:GO pictures show the same layouts.
    image_lookup: ClassVar[Mapping[str, str]] = {
        "gametracker": "csgo",
        "gamebanana": "18134",
        "steam_app": "730",
    }
    cs2_listing = True
    modes = CS2_MODES
    common_game_types = tuple(mode.name for mode in CS2_MODES)

    async def list_maps(self) -> Sequence[MapRef]:
        stock = await super().list_maps()
        workshop = parse_workshop_maps(await self._rcon().execute("ds_workshop_listmaps"))
        # A downloaded workshop map shows up in "maps *" too, but only
        # ds_workshop_changelevel can load it, so the workshop entry wins.
        return [
            *(item for item in stock if item.key not in workshop),
            *(MapRef(name, extra={WORKSHOP: "1"}) for name in workshop),
        ]

    def _parse_status(self, answer: str) -> list[tuple[Player, str | None]]:
        return parse_cs2_status(answer)

    def _kick_command(self, user_id: str, message: str) -> str:
        return f"kickid {user_id} {message}".rstrip()

    async def _is_workshop_map(self, name: str) -> bool:
        listing = await self._rcon().execute("ds_workshop_listmaps")
        return name in parse_workshop_maps(listing)


def parse_cs2_status(answer: str) -> list[tuple[Player, str | None]]:
    """Players and their IP addresses from CS2's answer to ``status``."""
    players = []
    _, _, table = answer.partition(CS2_PLAYERS)
    for line in answer_lines(table):
        match = CS2_PLAYER.fullmatch(line.strip())
        if match is None:
            continue
        bot = match["time"] == "BOT"
        player = Player(
            id=match["id"],
            name=match["name"][:MAX_NAME_LENGTH],
            ping=None if bot else int(match["ping"]),
            bot=bot,
            can_ban=False,
        )
        players.append((player, None if bot else ip_of(match["address"])))
    return players


def parse_workshop_maps(listing: str) -> list[str]:
    """Map names from the answer to ``ds_workshop_listmaps``: one name per line."""
    names: dict[str, None] = {}
    for line in listing.splitlines():
        name = line.strip()
        if MAP_NAME.fullmatch(name):
            names.setdefault(name)
    return list(names)
