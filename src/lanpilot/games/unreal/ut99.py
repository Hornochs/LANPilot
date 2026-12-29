"""Unreal Tournament (UT99, Unreal Engine 1, also the OldUnreal 469 patches): status over the
GameSpy query, control over the WebAdmin. Shared with UT2004 in ``webadmin.py``; protocol
facts and how they were measured: docs/games/unreal-tournament.md.

The WebAdmin lists maps with their file extension (``DM-Deck16][.unr``). A change posts the
current game page with ``SwitchGameTypeAndMap``, the button the page offers after a game
type was chosen; ``SwitchMap`` would keep the running game type. The hard restart is a plain
request of ``current_restart``.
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
    RotationFile,
)
from lanpilot.core.transports.uweb import Page, read_page
from lanpilot.games.unreal.commands import UT99_COMMANDS
from lanpilot.games.unreal.common import (
    BOT_LEVELS,
    bot_level,
    query_info,
    query_status,
    whole_number,
)
from lanpilot.games.unreal.discovery import discover_ut99
from lanpilot.games.unreal.limits import (
    CAPTURE_LIMIT,
    FRAG_LIMIT,
    LIVES,
    SCORE_LIMIT,
    TIME_LIMIT,
    UrlLimit,
)
from lanpilot.games.unreal.webadmin import ROOT, WebAdminAdapter, WebAdminConnection
from lanpilot.i18n import M

_TIME = UrlLimit(TIME_LIMIT, "TimeLimit")
# The class whose section of the ini file holds the maps of a game type. All kinds of
# deathmatch share one list.
MAP_LISTS: Mapping[str, str] = {
    "DeathMatchPlus": "Botpack.TDMmaplist",
    "TeamGamePlus": "Botpack.TDMmaplist",
    "LastManStanding": "Botpack.TDMmaplist",
    "CTFGame": "Botpack.CTFmaplist",
    "Domination": "Botpack.DOMmaplist",
    "Assault": "Botpack.ASmaplist",
}


# The lists built into the game have at most this many maps. A line that is missing in the ini
# file keeps its built-in map, so the file empties the rest.
BUILT_IN_MAPS = 32


class UT99Connection(WebAdminConnection):
    port: int = Field(
        default=8076,
        title=M("WebAdmin port"),
        description=M(
            "ListenPort in [UWeb.WebServer] of the server's ini file "
            "(LinuxGSM: 8076; the game's own default is 80)."
        ),
        ge=1,
        le=65535,
    )
    query_port: int = Field(
        default=7778,
        title=M("Query port"),
        description=M("The GameSpy query port: the game port plus 1 (7778 for game port 7777)."),
        ge=1,
        le=65535,
    )
    username: str = Field(
        default="admin",
        title=M("WebAdmin user"),
        description=M("AdminUsername in [UTServerAdmin.UTServerAdmin] of the server's ini file."),
        min_length=1,
        max_length=64,
    )
    password: SecretStr = Field(
        title=M("WebAdmin password"),
        description=M("AdminPassword in [UTServerAdmin.UTServerAdmin] of the server's ini file."),
    )


class UT99Adapter(WebAdminAdapter):
    id = "ut99"
    name = "Unreal Tournament (UT99)"
    connection_schema = UT99Connection
    capabilities = WebAdminAdapter.capabilities | {Capability.DISCOVER}
    console_commands = UT99_COMMANDS
    image_lookup: ClassVar[Mapping[str, str]] = {
        "unreal_archive": "Unreal Tournament",
        "liandri": "Unreal Tournament",
    }
    map_extension = ".unr"
    # Bots have neither box: UT99's WebAdmin cannot remove them. A ban is by IP address.
    url_limits: ClassVar[Mapping[str, tuple[UrlLimit, ...]]] = {
        "DeathMatchPlus": (_TIME, UrlLimit(FRAG_LIMIT, "FragLimit")),
        "LastManStanding": (_TIME, UrlLimit(LIVES, "FragLimit")),
        "TeamGamePlus": (_TIME, UrlLimit(SCORE_LIMIT, "GoalTeamScore")),
        "CTFGame": (_TIME, UrlLimit(CAPTURE_LIMIT, "GoalTeamScore")),
        "Domination": (_TIME, UrlLimit(SCORE_LIMIT, "GoalTeamScore")),
        # Assault takes its time from the map.
    }
    limit_option_names = ("TimeLimit",)
    empty_option_resets = False
    limits_saved_by_game = True  # when the level starts
    rotation_hint = M(
        "Deathmatch, team deathmatch and Last Man Standing share one list on the server: "
        "a change for one of them changes the others."
    )
    kick_box = ("KickPlayer", "kick")
    ban_box = ("BanPlayer", "ban")
    bot_options = BotOptions(
        modes=(BotMode.FILL,),
        levels=BOT_LEVELS,
        max_count=16,  # the WebAdmin takes no more
        hint=M(
            "Bots play only while a person plays, and leave when they are killed. A new "
            "difficulty applies to bots that join from then on."
        ),
    )

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return await discover_ut99(cls.id, networks, wait)

    async def _url_limits(self) -> tuple[str, Sequence[UrlLimit], Mapping[str, int | None]]:
        info = await query_info(self._host, self._query_port)
        game_class = info.get("gametype", "")
        limits = self.url_limits.get(game_class, ())
        running = {item.field.key: whole_number(info.get(item.option.lower())) for item in limits}
        return self._label_of(game_class), limits, running

    async def _complete(self, game_class: str, options: dict[str, str]) -> dict[str, str]:
        # UT99 takes an empty option for none, so the last value would stay. The server's own
        # one is the default of the class, which comes from its ini file.
        complete = {}
        for name, value in options.items():
            own = whole_number(await self._default(game_class, name)) if not value else None
            if value or own is not None:
                complete[name] = value or f"{own:d}"
        return complete

    async def _write_maps(self, game_class: str, page: Page, values: Sequence[str]) -> None:
        await self._map_page(game_class, {"MapListType": "Custom", "DelAllMap": "< <"})
        for value in values:
            await self._map_page(
                game_class, {"MapListType": "Custom", "ExcludeMapsSelect": value, "AddMap": "  > "}
            )

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        section = MAP_LISTS.get(self._class_of(game_type).rpartition(".")[2])
        if section is None:
            raise CommandRejectedError(
                M("LANPilot does not know where the server keeps the maps of this game type.")
            )
        names = [item.key + self.map_extension for item in maps]
        names += [""] * (BUILT_IN_MAPS - len(names))
        lines = [f"[{section}]", *(f"Maps[{n}]={name}" for n, name in enumerate(names)), "MapNum=0"]
        return RotationFile(
            "UnrealTournament.ini",
            "\n".join(lines) + "\n",
            M(
                "Replace this section in the server's ini file (LinuxGSM: ut99server.ini in "
                "System) while the server is stopped: it writes the file itself."
            ),
        )

    async def _default(self, game_class: str, name: str) -> str:
        return (await self.console(f"get {game_class} {name}")).strip()

    async def _travel(self, game_class: str, name: str, options: str) -> None:
        self._expect_wait(
            await self._web.post(
                f"{ROOT}/current_game",
                {
                    "GameTypeSelect": game_class,
                    "MapSelect": name + self.map_extension + options,
                    "SwitchGameTypeAndMap": "Switch",
                },
            )
        )

    async def _bot_difficulty(self, game_class: str) -> str | None:
        page = await read_page(
            await self._web.get(f"{ROOT}/defaults_bots", {"GameType": game_class})
        )
        if "AutoAdjustSkill" in page.checked:
            return None
        chosen = [option.value for option in page.options("BotDifficulty") if option.selected]
        return bot_level(chosen[0]) if chosen else None

    async def _set_bot_difficulty(self, game_class: str, level: str, running: str | None) -> None:
        # "set" changes the running level and what the server starts the next one with. All
        # game types share this class.
        await self._run("set Botpack.ChallengeBotInfo bAdjustSkill False")
        await self._run(f"set Botpack.ChallengeBotInfo Difficulty {level}")

    async def _reload(self) -> None:
        game_class = await self._current_class()
        if limits := await self._limits_for(game_class):
            current = (await query_status(self._host, self._query_port)).map
            if current is not None:
                await self._travel(game_class, current.key, limits)
                return
        # Requesting this page restarts the current map; it is a link, not a form.
        self._expect_wait(await self._web.get(f"{ROOT}/current_restart"))
