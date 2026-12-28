"""Counter-Strike: Source, CS:GO and CS2 (Source and Source 2 engines, Source RCON).

Everything but CS2's workshop maps comes from the Source base class. Protocol facts and how
they were measured: docs/games/counter-strike.md.

CS:GO and CS2 have game modes (``modes.py``). The server query does not name the one that runs,
so LANPilot asks for it over RCON when a new map runs, and once a minute.
"""

from __future__ import annotations

import dataclasses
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
    ServerStatus,
)
from lanpilot.games.counterstrike.modes import (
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
    ROUND_LIMIT,
    STATS_INTERVAL_SECONDS,
    TIME_LIMIT,
    WIN_LIMIT,
    RconBots,
    quota_options,
    variable_value,
)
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


class CounterStrikeSourceAdapter(RconBots, Source1PlayerControl):
    capabilities = Source1PlayerControl.capabilities | {Capability.BOTS}
    id = "css"
    family = "counterstrike"
    name = "Counter-Strike: Source"
    image_lookup: ClassVar[Mapping[str, str]] = {"gametracker": "css", "gamebanana": "2"}
    limit_fields = (TIME_LIMIT, ROUND_LIMIT, WIN_LIMIT)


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
    common_game_types = tuple(mode.name for mode in CSGO_MODES)
    id = "csgo"
    family = "counterstrike"
    name = "Counter-Strike: Global Offensive"
    image_lookup: ClassVar[Mapping[str, str]] = {
        "gametracker": "csgo",
        "gamebanana": "4660",
        "steam_app": "730",
    }


class CounterStrike2Adapter(RconBots, GameModes):
    """CS2 prints nothing for ``stats``, so it has no load values."""

    capabilities = SourceAdapter.capabilities | {Capability.BOTS}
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

    async def _is_workshop_map(self, name: str) -> bool:
        listing = await self._rcon().execute("ds_workshop_listmaps")
        return name in parse_workshop_maps(listing)


def parse_workshop_maps(listing: str) -> list[str]:
    """Map names from the answer to ``ds_workshop_listmaps``: one name per line."""
    names: dict[str, None] = {}
    for line in listing.splitlines():
        name = line.strip()
        if MAP_NAME.fullmatch(name):
            names.setdefault(name)
    return list(names)
