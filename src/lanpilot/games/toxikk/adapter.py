"""TOXIKK: status from the LAN beacon, control over the game connection.

TOXIKK has no RCON, WebAdmin or other remote control. Its administrators join the game, log
in and use the game's console, so LANPilot does the same as a spectator
(``session.Session``). Protocol facts and how they were measured: docs/games/toxikk.md.

* LANPilot visits the server only while it is needed and leaves after a short idle time.
  Looking at the player list needs no login; the other players see the message about an
  administrator only when a command is sent.
* The map list is the one of the server's map vote: one entry per map and game type.
  **A map the server does not have ends the server process**, so before every change the
  map is looked up in the server's current list.
* After it has sent a change of the map, LANPilot stays until the server ends the visit: a
  server without any visitor drops the change and loads its first map.
* The server looks a player up by name first and by number second. A player who takes
  another's number as a name would be kicked instead of them; the kick avoids that.
* Console commands run, but their output stays in the server's log: the game throws it away
  before it could be sent. Commands that end the server are refused.
* Bots fill the server up. The number changes at once (``KillBots``, ``AddBots``), the
  difficulty only with options for the next map, which LANPilot adds when it changes the map.
* Time and score limit are options for the next map, too; the beacon tells the running ones.
* There is no ban: it would block an IP address LANPilot cannot see, possibly its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from ipaddress import IPv4Network
from typing import Any

from opengsq.protocols.toxikk import Toxikk
from pydantic import Field, SecretStr

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AuthenticationError,
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    Player,
    ProtocolError,
    RestartMode,
    ServerStatus,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.transports.udk_beacon import query_beacon
from lanpilot.games.toxikk.session import Entry, Session, visit
from lanpilot.games.unreal.commands import TOXIKK_COMMANDS
from lanpilot.games.unreal.common import GAME_CLASS, MAP_NAME, one_command
from lanpilot.games.unreal.discovery import find_beacons
from lanpilot.games.unreal.limits import SCORE_LIMIT, TIME_LIMIT, UrlLimit, UrlLimits, as_url
from lanpilot.i18n import M

GAME_CLASS_KEY = "game_class"  # MapRef.extra: the game type to load with the map
GAME_TYPES = {
    "cruzade.CRZBloodLust": "Bloodlust",
    "cruzade.CRZTeamGame": "Squad Assault",
    "cruzade.CRZSquadSurvival": "Squad Survival",
    "cruzade.CRZCellCapture": "Cell Capture",
    "cruzade.CRZAreaDomination": "Area Domination",
    "cruzade.CRZArchRivals": "Arch Rivals",
}
_NAMES = {game_class.lower(): name for game_class, name in GAME_TYPES.items()}
_CLASSES = {name.lower(): game_class for game_class, name in GAME_TYPES.items()}
# The difficulty (?Difficulty=, setting 0 of the beacon) and the names in the game's menu.
BOT_LEVELS = {
    "0": "Ridiculous",
    "1": "Novice",
    "2": "Average",
    "3": "Experienced",
    "4": "Adept",
    "5": "Masterful",
    "6": "Inhuman",
    "7": "Godlike",
}
BOT_SKILL_SETTING = 0
# The same options in all game types; the beacon tells the values.
URL_LIMITS = (UrlLimit(TIME_LIMIT, "TimeLimit"), UrlLimit(SCORE_LIMIT, "GoalScore"))
MOST_PLAYERS = 32  # the game's limit for NumPlay
BOTS_AT_ONCE = 9  # AddBots brings no more; the next one goes on
BOTS_SECONDS = 3.0
TEAMS = {0: "Red", 1: "Blue"}
SERVER_NAME_PROPERTY = 0x40000003  # of the beacon
IDLE_SECONDS = 20.0  # longer than the polling interval, so an open server page is one visit
# A map change is over once the beacon names the new map: four seconds of countdown, then
# loading. The action has to end within 15 seconds, so LANPilot does not wait for slow ones.
CHANGE_SECONDS = 11.0
COUNTDOWN_SECONDS = 4.5
LOADING_SECONDS = 60.0
POLL_SECONDS = 0.5
MAX_NAME_LENGTH = 100
MAX_COMMAND_LENGTH = 400
# Commands that end the server process (measured: exit, quit, disconnect, debug), load a map
# without the check of change_map(), or run another command (admin, exec). ``|`` chains
# commands, and the engine reads a command's name up to the first character that is no
# letter or digit.
COMMAND_NAME = re.compile(r"[^A-Za-z0-9]*([A-Za-z0-9]*)")
REFUSED_COMMANDS = frozenset(
    {
        "admin",
        "adminchangemap",
        "cancel",
        "changelevel",
        "connect",
        "crash",
        "debug",
        "demoplay",
        "disconnect",
        "exec",
        "exit",
        "localtravel",
        "open",
        "quit",
        "reconnect",
        "reconnectgame",
        "relaunch",
        "restartlevel",
        "seamlesstravel",
        "servertravel",
        "shutdown",
        "start",
        "streammap",
        "switchlevel",
        "travel",
    }
)


class ToxikkBeacon(Toxikk):  # type: ignore[misc]  # opengsq has no type hints
    """opengsq's beacon, but a server name outside UTF-8 does not make it unreadable."""

    def _read_string(self, br: Any) -> str:
        length = int.from_bytes(br.read_bytes(4), "big", signed=True)
        if length <= 0:
            return ""
        data = bytes(br.read_bytes(length))
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("latin-1")


class ToxikkConnection(ConnectionSettings):
    port: int = Field(
        default=7777,
        title=M("Game port"),
        description=M(
            "The server must run in LAN mode (?bIsLanMatch=true) in the same network as LANPilot."
        ),
        ge=1,
        le=65535,
    )
    password: SecretStr = Field(
        title=M("Admin password"),
        description=M("AdminPassword in [Engine.AccessControl] of UDKGame.ini."),
    )


class ToxikkAdapter(UrlLimits, GameAdapter):
    id = "toxikk"
    name = "TOXIKK"
    family = "toxikk"
    capabilities = frozenset(
        {
            Capability.STATUS,
            Capability.MAP_LIST,
            Capability.MAP_CHANGE,
            Capability.RESTART_HARD,
            Capability.PLAYERS,
            Capability.KICK,
            Capability.CONSOLE,
            Capability.COMMAND_LIST,
            Capability.DISCOVER,
            Capability.BOTS,
            Capability.LIMITS,
            Capability.CHAT,
        }
    )
    connection_schema = ToxikkConnection
    bot_options = BotOptions(
        modes=(BotMode.FILL,),
        levels=BOT_LEVELS,
        max_count=MOST_PLAYERS,
        hint=M(
            "The number changes at once. A new difficulty takes effect when LANPilot changes the "
            "map or reloads the level."
        ),
    )

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, ToxikkConnection)  # noqa: S101 - see base class
        self._settings = connection
        self._session: Session | None = None
        self._refused = False
        self._idle: asyncio.TimerHandle | None = None
        self._leaving: asyncio.Task[None] | None = None
        self._spelling: dict[str, str] = {}  # map in lower case -> as the server lists it
        self._loading_until = 0.0
        self._running: tuple[str, str] | None = None  # map and game type, in lower case
        self._bots: BotSettings | None = None  # as LANPilot set them
        self._bots_hold = False  # since then the server has not loaded another level

    # --- status ------------------------------------------------------------------------

    async def query(self) -> ServerStatus:
        try:
            raw = await self._beacon()
        except ServerUnreachableError as exc:
            self._bots_hold = False
            if time.monotonic() < self._loading_until:
                raise ServerUnreachableError(
                    M("The server is loading a map and does not answer meanwhile.")
                ) from exc
            raise
        self._loading_until = 0.0
        self._saw(raw)
        level = str(raw["map"])
        return ServerStatus(
            name=_server_name(raw) or "",
            players=max(0, int(raw["num_players"])),
            max_players=max(0, int(raw["max_players"])),
            map=(
                MapRef(self._spelling.get(level.lower(), level))
                if MAP_NAME.fullmatch(level)
                else None
            ),
            game_type=_game_name(str(raw["game_type"])),
            password_protected=bool(raw["password_protected"]),
            details=_details(raw["raw"]),
        )

    def _saw(self, raw: Mapping[str, Any]) -> None:
        if _running(raw) != self._running:
            self._running = _running(raw)
            self._bots_hold = False

    async def _beacon(self) -> dict[str, Any]:
        beacon = ToxikkBeacon(self._settings.host)
        return await query_beacon(beacon, self._settings.host, self._settings.port)

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        return [
            DiscoveredServer(
                cls.id,
                host,
                port=parsed["raw"]["hostport"],
                name=_server_name(parsed),
                game_type=_game_name(str(parsed["game_type"])),
            )
            for host, parsed in await find_beacons(ToxikkBeacon("255.255.255.255"), networks, wait)
            if 0 < parsed["raw"]["hostport"] < 65536
        ]

    # --- visits ------------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def _visit(self, *, admin: bool) -> AsyncIterator[Session]:
        """The session with the server, new or still open, and logged in if ``admin``."""
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if admin and self._refused:
            # Do not try again: the players would see nothing but a visitor coming and going.
            raise AuthenticationError(
                M("The server refused the admin password. Edit the server to enter another one.")
            )
        # A refused password is not sent again, not even in place of a game password.
        password = "" if self._refused else self._settings.password.get_secret_value()
        try:
            if self._session is None or not self._session.alive:
                await self._leave()
                self._session = await visit(self._settings.host, self._settings.port, password)
            if admin:
                await self._session.log_in(password)
            yield self._session
        except AuthenticationError:
            self._refused = True
            await self._leave()
            raise
        finally:
            if self._session is not None:
                self._idle = asyncio.get_running_loop().call_later(IDLE_SECONDS, self._go)

    def _go(self) -> None:
        self._idle = None
        session, self._session = self._session, None
        if session is not None:
            self._leaving = asyncio.get_running_loop().create_task(session.close())

    async def _leave(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    async def close(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if self._leaving is not None:
            await self._leaving
            self._leaving = None
        await self._leave()

    # --- maps --------------------------------------------------------------------------

    async def list_maps(self) -> Sequence[MapRef]:
        # Logging in is not needed for the list; it shows at once whether the password works.
        async with self._visit(admin=True) as session:
            maps = _maps(await session.map_list())
        if not maps:
            raise ProtocolError(M("The server did not send its map list."))
        self._spelling = {item.key.lower(): item.key for item in maps}
        return maps

    async def change_map(self, target: MapRef) -> None:
        wanted = target.extra.get(GAME_CLASS_KEY, "")
        if not MAP_NAME.fullmatch(target.key) or not GAME_CLASS.fullmatch(wanted):
            raise CommandRejectedError(M("This map or game type cannot be sent to the server."))
        started = time.monotonic()
        await self._look()
        async with self._visit(admin=True) as session:
            found = (await _offered(session)).get((target.key.lower(), wanted.lower()))
            if found is None:
                raise CommandRejectedError(
                    M(
                        "The server's map list does not have this map any more. A TOXIKK server "
                        "crashes when it is told to load a map it does not have, so LANPilot "
                        "does not try. Refresh the map list."
                    )
                )
            game_class = found.extra[GAME_CLASS_KEY]
            travel = await session.change_map(self._url(found))
        # LANPilot stays until the server ends the visit. If nobody was there during the
        # countdown, the game would load the map the server was started with instead.
        if not travel.map_exists:
            raise CommandRejectedError(
                M(
                    "The server's map list names a map it does not have. A TOXIKK server crashes "
                    "because of that."
                )
            )
        await self._await_map(started, (found.key.lower(), game_class.lower()))
        self._bots_hold = bool(self._bots and self._bots.count)  # the options carry them

    def _url(self, target: MapRef) -> str:
        """What to load, with the bots LANPilot was told to set. The server keeps options it
        is not given, so these stay for the maps after this one."""
        url = f"{target.key}?Game={target.extra[GAME_CLASS_KEY]}"
        if self._bots is not None:
            url += f"?NumPlay={max(1, self._bots.count)}?Difficulty={self._bots.level}"
        game_type = _game_name(target.extra[GAME_CLASS_KEY]) or ""
        return url + as_url(self._limit_options(game_type, URL_LIMITS))

    async def restart(self, mode: RestartMode) -> None:
        if mode is RestartMode.SOFT:
            raise UnsupportedError(M("{game} cannot restart only the round", game=self.name))
        started = time.monotonic()
        options = self._bots is not None or bool(self._kept_limits) or self._limits_sent
        if options:
            await self._look()
        async with self._visit(admin=True) as session:
            found = None
            if options and self._running is not None:
                found = (await _offered(session)).get(self._running)
            # A plain restart keeps difficulty and limits; only a change to the same map sets
            # them. In both cases LANPilot stays, as in change_map().
            if found is not None:
                await session.change_map(self._url(found))
            else:
                await session.restart()
        await self._await_map(started, None)
        self._bots_hold = found is not None and bool(self._bots and self._bots.count)

    async def _await_map(self, started: float, wanted: tuple[str, str] | None) -> None:
        """Wait until the server is back with the ``wanted`` map and game type (``None``: the
        same again), as long as the time for an action allows. Until the countdown is over the
        beacon still names the old map; while the server loads it does not answer."""
        announced = time.monotonic()
        self._loading_until = announced + LOADING_SECONDS
        before = self._running
        again = wanted is None or wanted == before
        was_away = old_map = False
        while time.monotonic() - started < CHANGE_SECONDS:
            try:
                raw = await self._beacon()
            except ServerUnreachableError:
                # A single lost answer during the countdown is not the server loading.
                was_away = was_away or time.monotonic() - announced > COUNTDOWN_SECONDS
                old_map = False
            else:
                now = _running(raw)
                if was_away if again else now == wanted:
                    self._loading_until = 0.0
                    self._running = now
                    return
                if wanted is not None and before is not None and now not in (before, wanted):
                    self._loading_until = 0.0
                    raise CommandRejectedError(
                        M("The server loaded {map} instead.", map=str(raw["map"])[:64])
                    )
                old_map = True
            await asyncio.sleep(POLL_SECONDS)
        if old_map and not again:
            self._loading_until = 0.0
            raise CommandRejectedError(M("The server announced the change but did not make it."))
        # Still loading: the next status tells.

    async def _look(self) -> None:
        """Learn what runs before a change, to recognise the change afterwards."""
        with contextlib.suppress(ServerUnreachableError):
            self._saw(await self._beacon())

    # --- players -----------------------------------------------------------------------

    async def list_players(self) -> Sequence[Player]:
        async with self._visit(admin=False) as session:
            return [_player(entry, session.team_of(entry)) for entry in await session.entries()]

    async def kick(self, player: Player, reason: str = "") -> None:
        async with self._visit(admin=True) as session:
            entries = await session.entries()
            entry = next((item for item in entries if str(item.id) == player.id), None)
            if entry is None or _shown_name(entry) != player.name:
                raise CommandRejectedError(M("The player has left the server."))
            if entry.admin:
                raise CommandRejectedError(M("TOXIKK does not kick administrators."))
            if not await session.kick(_kick_target(entry, entries), entry):
                raise CommandRejectedError(M("The server did not remove the player."))

    # --- bots --------------------------------------------------------------------------

    async def read_bots(self) -> BotSettings:
        """The beacon tells the bots on the server and their difficulty, not up to how many
        players it fills. After a map was loaded it may tell none or too few, because an empty
        server brings them in bit by bit."""
        raw = await self._beacon()
        people, playing, level = _bots(raw)
        count = people + playing
        if self._bots is None:
            return BotSettings(count, BotMode.FILL, level)
        if self._in_place(self._bots.count, people, playing):
            count = self._bots.count
        elif not self._bots.count:
            count = max(1, count)  # every map starts with one at least
        return BotSettings(count, BotMode.FILL, self._bots.level, pending=level != self._bots.level)

    def _in_place(self, count: int, people: int, playing: int) -> bool:
        if self._bots_hold and self._bots is not None and self._bots.count == count:
            return True
        if people >= count > 0:
            return playing <= 1  # one can even out the teams
        return people + playing == count > 0

    async def set_bots(self, settings: BotSettings) -> None:
        count = settings.count
        if settings.level not in BOT_LEVELS or not 0 <= count <= MOST_PLAYERS:
            raise CommandRejectedError(M("These bot settings cannot be sent to the server."))
        people, playing, _ = _bots(await self._beacon())
        if not self._in_place(count, people, playing):
            async with self._visit(admin=True) as session:
                # KillBots also makes the server fill up only to the people who are there now;
                # AddBots raises that number, or lowers it, and brings the bots.
                await session.command("KillBots")
                if count != people:
                    await session.command(f"AddBots {count - people:d}")
                for _ in range(BOTS_AT_ONCE, count - people, BOTS_AT_ONCE):
                    await session.command("AddBots 0")
                await self._await_bots(count)
        self._bots = settings
        self._bots_hold = True

    async def _await_bots(self, count: int) -> None:
        """Wait until the beacon tells that the bots have come or gone."""
        deadline = time.monotonic() + BOTS_SECONDS
        while True:
            people, playing, _ = _bots(await self._beacon())
            if people + playing >= count if count > people else playing <= 1:
                return
            if time.monotonic() > deadline:
                raise CommandRejectedError(M("The server did not add or remove the bots."))
            await asyncio.sleep(POLL_SECONDS)

    def forget_bots(self) -> None:
        self._bots = None
        self._bots_hold = False

    # --- limits and chat ---------------------------------------------------------------

    async def _url_limits(self) -> tuple[str, Sequence[UrlLimit], Mapping[str, int | None]]:
        raw = await self._beacon()
        values = {TIME_LIMIT.key: "time_limit", SCORE_LIMIT.key: "frag_limit"}
        running = {
            key: value if isinstance(value := raw["raw"].get(name), int) and value >= 0 else None
            for key, name in values.items()
        }
        return _game_name(str(raw["game_type"])) or "", URL_LIMITS, running

    async def say(self, message: str) -> None:
        async with self._visit(admin=True) as session:
            await session.command(f"say {one_command(message)}")

    # --- console -----------------------------------------------------------------------

    async def list_commands(self) -> CommandList:
        return TOXIKK_COMMANDS

    async def console(self, command: str) -> str:
        if (
            not command.strip()
            or len(command) > MAX_COMMAND_LENGTH
            or not all(ch.isprintable() for ch in command)
        ):
            raise CommandRejectedError(
                M("The command is empty, too long or contains a line break.")
            )
        for part in command.split("|"):
            match = COMMAND_NAME.match(part)
            name = match.group(1).lower() if match else ""
            if name in REFUSED_COMMANDS:
                raise CommandRejectedError(
                    M(
                        "LANPilot does not send {command}: it can end the server. Change the map "
                        "on the server page.",
                        command=name,
                    )
                )
        async with self._visit(admin=True) as session:
            messages = await session.command(command)
        if messages:
            return "\n".join(messages)
        return M(
            "The command was sent. TOXIKK writes the output only to its own log "
            "(UDKGame/Logs/Launch.log)."
        )


def _server_name(raw: Mapping[str, Any]) -> str | None:
    """The beacon has the name twice; after a map change only the property still has it."""
    for item in raw["raw"]["settings_properties"]:
        if item["id"] == SERVER_NAME_PROPERTY and isinstance(item["data"], str) and item["data"]:
            return discovery.clean_text(item["data"], MAX_NAME_LENGTH)
    return discovery.clean_text(raw["name"], MAX_NAME_LENGTH)


def _running(raw: Mapping[str, Any]) -> tuple[str, str]:
    return str(raw["map"]).lower(), str(raw["game_type"]).lower()


def _game_name(game_class: str) -> str | None:
    known = _NAMES.get(game_class.lower())
    return known or discovery.clean_text(game_class.rpartition(".")[2], MAX_NAME_LENGTH)


def _bots(raw: Mapping[str, Any]) -> tuple[int, int, str | None]:
    """People and bots on the server, and the bots' difficulty."""
    playing = raw["raw"].get("numbots")
    level = next(
        (
            str(item["value_index"])
            for item in raw["raw"]["localized_settings"]
            if item["id"] == BOT_SKILL_SETTING
        ),
        None,
    )
    return (
        max(0, int(raw["num_players"])),
        playing if isinstance(playing, int) and 0 < playing < 1000 else 0,
        level if level in BOT_LEVELS else None,
    )


async def _offered(session: Session) -> dict[tuple[str, str], MapRef]:
    """What the server can load now, by map and game type in lower case."""
    return {
        (item.key.lower(), item.extra[GAME_CLASS_KEY].lower()): item
        for item in _maps(await session.map_list())
    }


def _maps(votes: Sequence[tuple[str, str]]) -> list[MapRef]:
    """The entries of the map vote LANPilot can load. An entry with a name of its own hides
    its game type (the server sends the name instead), unless it is a game type's name."""
    maps: dict[tuple[str, str], MapRef] = {}
    for level, game in votes:
        game_class = _CLASSES.get(game.strip().lower(), game)
        if not MAP_NAME.fullmatch(level) or not GAME_CLASS.fullmatch(game_class):
            continue
        maps.setdefault(
            (level.lower(), game_class.lower()),
            MapRef(level, None, _game_name(game_class), {GAME_CLASS_KEY: game_class}),
        )
    return list(maps.values())


def _shown_name(entry: Entry) -> str:
    return discovery.clean_text(entry.name) or "(no name)"


def _player(entry: Entry, team: int | None) -> Player:
    side = TEAMS.get(team) if team is not None else None
    if entry.spectator:
        side = "Spectator"
    return Player(
        id=str(entry.id),
        name=_shown_name(entry),
        score=int(entry.score) if abs(entry.score) < 1e9 else None,
        # Sent in steps of 4 ms, and never while it is 0, as it is for most people on a LAN.
        ping=None if entry.bot else entry.ping or 0,
        team=side,
        bot=entry.bot,
        can_kick=not entry.admin,
        can_ban=False,
    )


def _kick_target(entry: Entry, entries: Sequence[Entry]) -> str:
    """What to call a player so that the server finds this one and no other: it compares
    with all names first, and only then with the numbers."""
    names = [item.name.casefold() for item in entries]
    number = str(entry.id)
    if number not in names or entry.name.casefold() == number:
        return number
    if names.count(entry.name.casefold()) == 1:
        return entry.name
    raise CommandRejectedError(
        M(
            "Another player uses this player's number as a name, and the server would remove "
            "that one instead."
        )
    )


def _details(raw: Mapping[str, Any]) -> dict[str, str]:
    details: dict[str, str] = {}
    bots = raw.get("numbots")
    if isinstance(bots, int) and 0 < bots < 100_000:
        details[M("Bots")] = str(bots)
    mutators = [discovery.clean_text(item) for item in raw.get("mutators") or []]
    if listed := [item for item in mutators if item]:
        details[M("Mutators")] = "\n".join(listed[:16])
    return details
