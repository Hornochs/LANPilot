"""A simulated game server.

Lets people try LANPilot without a game server, and gives the user interface and the tests
something that exercises every capability and every error. Enabled with
``enable_demo_adapter``; it never opens a network connection.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
import shlex
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    ConsoleCommand,
    GameAdapter,
    LimitField,
    Limits,
    MapRef,
    Player,
    RestartMode,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.i18n import M

DEMO_PASSWORD = "demo"  # noqa: S105 - documented password of the simulation
MAPS = (
    MapRef("dm_foundry", "Foundry", "Deathmatch"),
    MapRef("dm_overgrown", "Overgrown", "Deathmatch"),
    MapRef("dm_reactor", "Reactor", "Deathmatch"),
    MapRef("dm_overgrown", "Overgrown", "Team Deathmatch"),
    MapRef("dm_reactor", "Reactor", "Team Deathmatch"),
    MapRef("ctf_twin_forts", "Twin Forts", "Capture the Flag"),
    MapRef("ctf_canyon", "Canyon", "Capture the Flag"),
    MapRef("race_a01", "A01 Race", "Race"),
    MapRef("test_box", None, "Deathmatch"),  # not offered: nobody plays it
)
PLAYER_NAMES = ("Ada", "Grace", "Linus", "Margaret", "Dennis", "Barbara")
BOT_INDEX = 3
# What the simulated server starts every map with, like games whose configuration does.
DEFAULT_BOTS = BotSettings(1, BotMode.FIXED, "normal")
TIME_LIMIT = LimitField("time", M("Time limit"), M("minutes"))
SCORE_LIMITS = {
    "Deathmatch": LimitField("frags", M("Frag limit")),
    "Team Deathmatch": LimitField("frags", M("Frag limit")),
    "Capture the Flag": LimitField("captures", M("Capture limit"), most=50),
}
# The rotation in the simulated server's configuration; a restart ("reboot") brings it back.
CONFIGURED_ROTATION = (MAPS[0], MAPS[2], MAPS[5])
DEFAULT_LIMITS = {"time": 20, "frags": 30, "captures": 5}


class DemoConnection(ConnectionSettings):
    host: str = Field(
        default="demo.invalid",
        title=M("Host"),
        description=M("Only a label: the simulation does not connect anywhere."),
        max_length=253,
    )
    port: int = Field(default=27015, title=M("Port"), ge=1, le=65535)
    password: SecretStr = Field(
        title=M("Remote-control password"),
        description=M(
            "The simulated server accepts the password '{DEMO_PASSWORD}'.",
            DEMO_PASSWORD=DEMO_PASSWORD,
        ),
    )
    behaviour: Literal["normal", "slow", "offline"] = Field(
        default="normal",
        title=M("Behaviour"),
        description=M("'slow' answers after a delay, 'offline' does not answer at all."),
    )
    players: int = Field(default=4, title=M("Simulated players"), ge=0, le=len(PLAYER_NAMES))


class DemoAdapter(GameAdapter):
    id = "demo"
    name = "Demo server (simulated)"
    family = "demo"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_SOFT,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.LOAD_STATS,
            Capability.BOTS,
            Capability.LIMITS,
            Capability.CHAT,
            Capability.ROTATION,
        }
    )
    connection_schema = DemoConnection
    rotation_storage = RotationStorage.MEMORY
    rotation_scope = RotationScope.MIXED
    unplayable_maps = re.compile(r"test_.*")
    bot_options = BotOptions(
        modes=(BotMode.FILL, BotMode.FIXED),
        levels={"easy": M("Easy"), "normal": M("Normal"), "hard": M("Hard"), "expert": M("Expert")},
        max_count=16,
        hint=M("The simulated server forgets its bots with every map."),
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, DemoConnection)  # noqa: S101 - checked by the base class
        self._settings = connection
        self._map = MAPS[0]
        # The fourth player is a bot that cannot be kicked, as on some real servers.
        self._players = [
            Player(
                id=str(index + 1),
                name=name,
                score=index * 3,
                ping=20 + index * 7,
                bot=index == BOT_INDEX,
                can_kick=index != BOT_INDEX,
            )
            for index, name in enumerate(PLAYER_NAMES[: connection.players])
        ]
        self.restarts: list[RestartMode] = []
        self.bots = DEFAULT_BOTS
        self.limits = dict(DEFAULT_LIMITS)
        self.messages: list[str] = []
        self.configured_rotation: tuple[MapRef, ...] = CONFIGURED_ROTATION
        self.rotation: tuple[MapRef, ...] = self.configured_rotation
        self.rotation_next = 1

    async def _connect(self, *, authenticated: bool = True) -> None:
        if self._settings.behaviour == "offline":
            raise ServerUnreachableError(M("The server did not answer."))
        if self._settings.behaviour == "slow":
            await asyncio.sleep(1.5)
        if authenticated and self._settings.password.get_secret_value() != DEMO_PASSWORD:
            raise AuthenticationError(M("The server refused the remote-control password."))

    async def query(self) -> ServerStatus:
        await self._connect(authenticated=False)  # status needs no password, as with real games
        return ServerStatus(
            name=f"Demo server {self._settings.host}:{self._settings.port}",
            players=len(self._players),
            max_players=len(PLAYER_NAMES),
            map=self._map,
            game_type=self._map.game_type,
            password_protected=False,
            load={"cpu": 7.5 + 2 * len(self._players), "fps": 512.0},
            details={"Version": "1.0 (simulated)"},
        )

    async def list_maps(self) -> Sequence[MapRef]:
        await self._connect()
        return MAPS

    async def change_map(self, target: MapRef) -> None:
        await self._connect()
        found = [item for item in MAPS if item.key == target.key]
        match = next(
            (item for item in found if item.game_type == target.game_type),
            found[0] if found else None,
        )
        if match is None:
            raise CommandRejectedError(
                M("The server has no map named {key}.", key=repr(target.key))
            )
        self._map = match
        self._load_configuration()

    def _load_configuration(self) -> None:
        self.bots = DEFAULT_BOTS
        self.limits = dict(DEFAULT_LIMITS)

    async def restart(self, mode: RestartMode) -> None:
        await self._connect()
        self.restarts.append(mode)
        if mode is RestartMode.HARD:
            self._load_configuration()
        self._players = [dataclasses.replace(player, score=0) for player in self._players]

    async def list_players(self) -> Sequence[Player]:
        await self._connect()
        return list(self._players)

    async def kick(self, player: Player, reason: str = "") -> None:
        await self._connect()
        if not any(item.id == player.id for item in self._players):
            raise CommandRejectedError(M("That player is not on the server."))
        self._players = [item for item in self._players if item.id != player.id]

    async def read_bots(self) -> BotSettings:
        await self._connect()
        return self.bots

    async def set_bots(self, settings: BotSettings) -> None:
        await self._connect()
        self.bots = settings

    async def read_limits(self) -> Limits:
        await self._connect()
        game_type = self._map.game_type or ""
        score = SCORE_LIMITS.get(game_type)
        fields = (TIME_LIMIT, score) if score is not None else (TIME_LIMIT,)
        return Limits(game_type, fields, {item.key: self.limits[item.key] for item in fields})

    async def set_limits(self, values: Mapping[str, int]) -> None:
        await self._connect()
        self.limits.update(values)

    async def say(self, message: str) -> None:
        await self._connect()
        self.messages.append(message)

    async def read_rotation(self) -> Rotation:
        await self._connect()
        maps = tuple(MapRef(item.key, None, item.game_type) for item in self.rotation)
        return Rotation("", maps, maps[self.rotation_next % len(maps)] if maps else None)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        await self._connect()
        self.rotation = tuple(maps)
        self.rotation_next = first

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        lines = [f"{item.key} {item.game_type}" for item in maps]
        return RotationFile(
            "rotation.txt",
            "\n".join(lines) + "\n",
            M("The simulated server has no files; this only shows what one looks like."),
        )

    def end_match(self) -> None:
        """The match is over: the server loads the next map of its rotation."""
        if self.rotation:
            entry = self.rotation[self.rotation_next % len(self.rotation)]
            self.rotation_next = (self.rotation_next + 1) % len(self.rotation)
            self._map = next(
                item
                for item in MAPS
                if (item.key, item.game_type or "") == (entry.key, entry.game_type or "")
            )
        self._load_configuration()

    def reboot(self) -> None:
        """The server is restarted and reads its configuration."""
        self.rotation, self.rotation_next = self.configured_rotation, 1
        self._map = self.rotation[0]
        self._load_configuration()

    async def list_commands(self) -> CommandList:
        await self._connect()
        return CommandList(
            [
                ConsoleCommand("echo", M("<text>"), M("Print a text")),
                ConsoleCommand("endmatch", "", M("End the match and load the next map")),
                ConsoleCommand("reboot", "", M("Restart the simulated server")),
                ConsoleCommand("status", "", M("Show the map and the number of players")),
            ]
        )

    async def console(self, command: str) -> str:
        await self._connect()
        words = shlex.split(command)
        if not words:
            return ""
        if words[0] == "status":
            return f"map: {self._map.key}\nplayers: {len(self._players)}"
        if words[0] in ("endmatch", "reboot"):
            (self.end_match if words[0] == "endmatch" else self.reboot)()
            return f"map: {self._map.key}"
        if words[0] == "echo":
            return " ".join(words[1:])
        return f"Unknown command: {words[0]}"
