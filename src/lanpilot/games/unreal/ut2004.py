"""Unreal Tournament 2004 (Unreal Engine 2): status over the GameSpy query, control over the
WebAdmin. Shared with UT99 in ``webadmin.py``; protocol facts and how they were measured:
docs/games/unreal-tournament.md.

A change uses the WebAdmin's restart form, which loads map and game type together; the hard
restart sends that form with the running map and game type.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from ipaddress import IPv4Network
from typing import ClassVar

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    Capability,
    CommandRejectedError,
    DiscoveredServer,
    MapRef,
    ProtocolError,
    RotationFile,
)
from lanpilot.core.transports.uweb import Page, read_page
from lanpilot.games.unreal.commands import UT2004_COMMANDS
from lanpilot.games.unreal.common import (
    BOT_LEVELS,
    GAME_CLASS,
    bot_level,
    split_options,
    whole_number,
)
from lanpilot.games.unreal.discovery import discover_ut2004
from lanpilot.games.unreal.limits import (
    CAPTURE_LIMIT,
    FRAG_LIMIT,
    SCORE_LIMIT,
    TIME_LIMIT,
    UrlLimit,
)
from lanpilot.games.unreal.webadmin import (
    OPTIONS_KEY,
    ROOT,
    WebAdminAdapter,
    WebAdminConnection,
)
from lanpilot.i18n import M

_TIME = UrlLimit(TIME_LIMIT, "TimeLimit")
_SCORE = UrlLimit(SCORE_LIMIT, "GoalScore")
_CAPTURES = UrlLimit(CAPTURE_LIMIT, "GoalScore")


def running_value(answer: str, name: str) -> str | None:
    """The value the running game has, from the answer to ``getall``. It lists the classes with
    their defaults and the one object, without anything between the entries:
    ``0) Class X.Game.Name = 201) Game DM-Map.Game.Name = 5``."""
    start, number = answer.find("0) "), 0
    while start >= 0:
        end = answer.find(f"{number + 1}) ", start + 1)
        entry = answer[start:end] if end >= 0 else answer[start:]
        kind, _, value = entry.partition(f".{name} = ")
        if value and not kind.startswith(f"{number}) Class "):
            return value.strip()
        start, number = end, number + 1
    return None


class UT2004Connection(WebAdminConnection):
    port: int = Field(
        default=8075,
        title=M("WebAdmin port"),
        description=M(
            "ListenPort in [UWeb.WebServer] of the server's ini file "
            "(LinuxGSM: 8075; the game's own default is 80)."
        ),
        ge=1,
        le=65535,
    )
    query_port: int = Field(
        default=7787,
        title=M("Query port"),
        description=M("The GameSpy query port: the game port plus 10 (7787 for game port 7777)."),
        ge=1,
        le=65535,
    )
    username: str = Field(
        default="admin",
        title=M("WebAdmin user"),
        description=M("With the standard access control the user is admin."),
        min_length=1,
        max_length=64,
    )
    password: SecretStr = Field(
        title=M("WebAdmin password"),
        description=M("AdminPassword in [Engine.AccessControl] of the server's ini file."),
    )


class UT2004Adapter(WebAdminAdapter):
    id = "ut2004"
    name = "Unreal Tournament 2004"
    connection_schema = UT2004Connection
    capabilities = WebAdminAdapter.capabilities | {Capability.DISCOVER}
    console_commands = UT2004_COMMANDS
    image_lookup: ClassVar[Mapping[str, str]] = {
        "unreal_archive": "Unreal Tournament 2004",
        "liandri": "Unreal Tournament 2004",
    }
    url_limits: ClassVar[Mapping[str, tuple[UrlLimit, ...]]] = {
        "xDeathMatch": (_TIME, UrlLimit(FRAG_LIMIT, "GoalScore")),
        "xTeamGame": (_TIME, _SCORE),
        "xCTFGame": (_TIME, _CAPTURES),
        "InstagibCTF": (_TIME, _CAPTURES),
        "xVehicleCTFGame": (_TIME, _CAPTURES),
        "xBombingRun": (_TIME, _SCORE),
        "xDoubleDom": (_TIME, _SCORE),
        "xMutantGame": (_TIME, _SCORE),
        "ONSOnslaughtGame": (_TIME, _SCORE),
        # Assault, Invasion and Last Man Standing ignore these options.
    }
    # XWebAdmin's CheckBox(): value "True". Bots have a kick box but no ban box.
    kick_box = ("Kick", "True")
    ban_box = ("Ban", "True")
    bot_options = BotOptions(
        modes=(BotMode.FILL,),
        levels=BOT_LEVELS,
        max_count=32,
        hint=M(
            "Bots play only while a person plays, and leave when they are killed. A new "
            "difficulty takes effect with the next map."
        ),
    )

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await discover_ut2004(cls.id, networks, wait)

    async def _url_limits(self) -> tuple[str, Sequence[UrlLimit], Mapping[str, int | None]]:
        game_class = await self._current_class()
        limits = self.url_limits.get(game_class.rpartition(".")[2], ())
        running = {}
        for item in limits:
            answer = await self.console(f"getall {game_class} {item.option}")
            running[item.field.key] = whole_number(running_value(answer, item.option))
        return self._label_of(game_class), limits, running

    async def _travel(self, game_class: str, name: str, options: str) -> None:
        # The restart page's form loads the map with this game type. The rule overrides it
        # may offer as checkboxes ("Restart Conflicts") are left out, so the running values
        # stay as they are.
        self._expect_wait(
            await self._web.post(
                f"{ROOT}/server_restart",
                {"GameType": game_class, "MapName": name + options, "Save": "Accept"},
            )
        )

    async def _write_maps(self, game_class: str, page: Page, values: Sequence[str]) -> None:
        # A game type can have several named lists; the page shows the one that is in use. The
        # changes belong to the session until "Save".
        numbers = page.options("MapListNum")
        chosen = next((item for item in numbers if item.selected), numbers[0] if numbers else None)
        fields = {
            "MapListNum": chosen.value if chosen else "0",
            "Session": page.inputs.get("Session", "Session"),
        }
        await self._map_page(game_class, {**fields, "MoveMap": "<<"})
        for value in values:
            await self._map_page(
                game_class, {**fields, "ExcludeMapsSelect": value, "MoveMap": " > "}
            )
        name = page.inputs.get("ListName", "") or (chosen.label if chosen else "")
        await self._map_page(game_class, {**fields, "ListName": name, "Save": "Save"})

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        game_class = self._class_of(game_type)
        title = f"LANPilot {game_class.rpartition('.')[2]}"
        lines = [
            f"[{title.replace(' ', '')} MaplistRecord]",
            f"DefaultTitle={title}",
            f"DefaultGameType={game_class}",
            "DefaultActive=0",
            *(f"DefaultMaps={item.key}{item.extra.get(OPTIONS_KEY, '')}" for item in maps),
        ]
        return RotationFile(
            "UT2004.ini",
            "\n".join(lines) + "\n",
            M(
                "Add this list to the server's ini file (LinuxGSM: ut2k4server.ini in System) "
                "while the server is stopped, then choose it in the WebAdmin under Defaults, "
                "Maps. To change the server's own list instead, put the DefaultMaps lines there."
            ),
        )

    async def _bot_difficulty(self, game_class: str) -> str | None:
        page = await read_page(
            await self._web.get(
                f"{ROOT}/defaults_rules", {"GameType": game_class, "Filter": "Bots"}
            )
        )
        if any(name.endswith(".bAdjustSkill") for name in page.checked):
            return None
        for name, options in page.selects.items():
            if name.endswith(".GameDifficulty"):
                return next((bot_level(item.value) for item in options if item.selected), None)
        raise ProtocolError(M("The WebAdmin did not tell the difficulty of the bots."))

    async def _set_bot_difficulty(self, game_class: str, level: str, running: str | None) -> None:
        # The running level keeps its difficulty: the game refuses to change that one.
        if not GAME_CLASS.fullmatch(game_class):
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        await self._run(f"set {game_class} bAdjustSkill False")
        await self._run(f"set Engine.GameInfo GameDifficulty {level}")
        if self._old_difficulty is None:
            self._old_difficulty = running or ""

    async def _remove_bots(self) -> None:
        await self._run("killbots")

    async def _reload(self) -> None:
        page = await read_page(await self._web.get(f"{ROOT}/current_restart"))
        game_class, current = page.inputs.get("GameType", ""), page.inputs.get("MapName", "")
        if not GAME_CLASS.fullmatch(game_class) or not current:
            raise ProtocolError(M("The WebAdmin did not tell which game is running."))
        name, options = split_options(current)
        self._check(game_class, name, options)
        await self._travel(game_class, name, options + await self._limits_for(game_class))
