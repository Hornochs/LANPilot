"""The adapter interface: what LANPilot needs to know about and do with a game server.

One adapter class per game. An adapter declares its capabilities and a connection schema,
and implements the methods that belong to the capabilities it declared. LANPilot creates one
instance per configured server and keeps it for as long as the server is configured, so an
adapter may hold a connection open.

Everything a game server sends back is untrusted input. Adapters must parse defensively,
bound what they read, and never put text that came from a user or a server into a command
without validating it.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from ipaddress import IPv4Network
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from lanpilot.i18n import M

ADAPTER_ID_PATTERN = re.compile(r"[a-z][a-z0-9_]{1,31}")
BOT_LEVEL_KEY = re.compile(r"[a-z0-9_]{1,32}")
LIMIT_KEY = BOT_LEVEL_KEY
HOST_PATTERN = re.compile(r"[A-Za-z0-9._:-]+")


class Capability(StrEnum):
    STATUS = "status"  # query()
    MAP_LIST = "map_list"  # list_maps()
    MAP_CHANGE = "map_change"  # change_map()
    RESTART_SOFT = "restart_soft"  # restart(RestartMode.SOFT)
    RESTART_HARD = "restart_hard"  # restart(RestartMode.HARD)
    PLAYERS = "players"  # list_players()
    KICK = "kick"  # kick()
    BAN = "ban"  # ban()
    CONSOLE = "console"  # console()
    COMMAND_LIST = "command_list"  # list_commands(): what can be typed into the console
    MANUAL_MAPS = "manual_maps"  # look_up_map(): maps the server has but does not list
    LOAD_STATS = "load_stats"  # query() fills ServerStatus.load
    DISCOVER = "discover"  # discover()
    BOTS = "bots"  # read_bots() and set_bots(); needs bot_options
    LIMITS = "limits"  # read_limits() and set_limits(): when a match ends
    CHAT = "chat"  # say()
    ROTATION = "rotation"  # read_rotation() and rotation_file(); set_rotation()


class RestartMode(StrEnum):
    SOFT = "soft"  # restart the round or match; players stay connected
    HARD = "hard"  # reload the level completely


class BotMode(StrEnum):
    FILL = "fill"  # bots fill the server up to a number of players and leave as people join
    FIXED = "fixed"  # a fixed number of bots, however many people play


class RotationStorage(StrEnum):
    """Where the order of the maps lives, and so what LANPilot does when it differs."""

    FILE = "file"  # the server saves it itself: it stays without LANPilot
    MEMORY = "memory"  # the running server has it: a restart brings back the configured one
    STEERED = "steered"  # LANPilot names the next map after every map change
    BY_HAND = "by_hand"  # LANPilot can only read it; people put the file in place


class RotationScope(StrEnum):
    """What the maps of a rotation have to do with game types."""

    PLAIN = "plain"  # one list of maps, without game types
    MIXED = "mixed"  # one list, and every entry names its game type
    PER_GAME_TYPE = "per_game_type"  # every game type has a list of its own


class AdapterError(Exception):
    """Base class. The message is shown to operators, so it must not contain secrets."""


class ServerUnreachableError(AdapterError):
    """No answer: the server is down, the address is wrong, or a firewall is in the way."""


class AuthenticationError(AdapterError):
    """The server refused the remote-control password."""


class CommandRejectedError(AdapterError):
    """The server understood the request and refused it, for example an unknown map."""


class ProtocolError(AdapterError):
    """The server answered with something the adapter could not make sense of."""


class UnsupportedError(AdapterError):
    """The adapter does not have the capability that was asked for."""


@dataclass(frozen=True)
class MapRef:
    """A map as the server knows it.

    ``key`` is what is sent back to the server to select the map. ``game_type`` is the name of
    the game type the map is loaded with; a map that goes with every type of
    ``GameAdapter.common_game_types`` has none in the map list, and gets the chosen one when it
    is passed to ``change_map()``. ``extra`` carries identifiers that help finding a preview
    image, such as a Trackmania ``uid`` or a Steam ``workshop_id``.
    """

    key: str
    name: str | None = None
    game_type: str | None = None
    extra: Mapping[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return self.name or self.key


@dataclass(frozen=True)
class Player:
    id: str  # what kick() and ban() need; unique on the server
    name: str
    score: int | None = None
    ping: int | None = None
    team: str | None = None
    bot: bool = False
    # False where the protocol offers no way for this entry (e.g. bots on UT99's WebAdmin).
    can_kick: bool = True
    can_ban: bool = True


@dataclass(frozen=True)
class BotOptions:
    """What a game lets LANPilot set about its bots."""

    #: How the number can be meant, in the order shown.
    modes: tuple[BotMode, ...]
    #: Difficulty: key (what BotSettings carries) -> name shown to users, easiest first.
    levels: Mapping[str, str]
    #: The largest number the game takes; the server's player limit applies on top.
    max_count: int
    #: What operators should know, e.g. that bots wait for the first player.
    hint: str = ""


@dataclass(frozen=True)
class BotSettings:
    """Number and difficulty of the bots.

    ``mode`` and ``level`` are ``None`` only in what ``read_bots()`` returns, for a value the
    server has but LANPilot does not offer. ``set_bots()`` never gets such settings.
    """

    count: int  # FILL: players including bots; FIXED: bots
    mode: BotMode | None
    level: str | None  # a key of BotOptions.levels
    #: In an answer of ``read_bots()``: part of it takes effect only with the next map.
    pending: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class LimitField:
    """One limit that ends a match, a whole number. 0 means that there is no such limit;
    ``least`` is 1 where the game does not know that."""

    key: str
    label: str  # shown to users, made with M(), e.g. "Time limit"
    unit: str = ""  # made with M(), e.g. "minutes"
    least: int = 0
    most: int = 999


@dataclass(frozen=True)
class Limits:
    """The limits of the game type that runs, as ``read_limits()`` returns them."""

    #: As in ``ServerStatus.game_type``; "" for a game without game types.
    game_type: str
    #: What can be set for this game type, in the order shown; empty: nothing.
    fields: tuple[LimitField, ...]
    #: Field key -> value; ``None``: the server has something LANPilot does not offer.
    values: Mapping[str, int | None]
    #: The values were taken over, but at least one takes effect only with the next map.
    pending: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class Rotation:
    """The order of the maps the server has now, as ``read_rotation()`` returns it."""

    #: The game type the list belongs to, as in ``ServerStatus.game_type``; "" unless the
    #: adapter keeps one list per game type.
    game_type: str
    #: The maps in the order they are played, ``game_type`` set only with
    #: ``RotationScope.MIXED``. Where it starts does not matter. ``STEERED``: empty.
    maps: tuple[MapRef, ...]
    #: The map the server will load next; ``None`` if it does not tell. ``STEERED``: ``None``
    #: means that no map has been named.
    next: MapRef | None = None
    #: The text the list was read from, if it says more than the maps (comments in a file).
    #: ``set_rotation()`` gets it back when the server is to have its own list again.
    source: str = ""
    #: The server mixes its own list when it starts, so the order does not tell whose it is.
    shuffled: bool = False


@dataclass(frozen=True)
class RotationFile:
    """A rotation in the form the game's own configuration has it."""

    name: str
    text: str
    #: Where it belongs and what else is needed, made with M().
    hint: str


@dataclass(frozen=True)
class ServerStatus:
    name: str
    players: int
    max_players: int  # 0: the server has no limit; only the players are shown
    map: MapRef | None = None
    game_type: str | None = None
    password_protected: bool | None = None
    # Whatever the protocol itself reports, e.g. {"cpu": 12.5, "fps": 512.0}.
    load: Mapping[str, float] = field(default_factory=dict)
    # Further facts as text, shown on the server page, e.g. {"Version": "2.1.24"}; line
    # breaks are kept, one list item per line. Labels and values made with M() are shown
    # translated. Values come from the server: keep them short
    # and printable.
    details: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ConsoleCommand:
    """Something that can be typed into the server's console.

    ``variable`` marks a setting that shows its value when it is typed alone and takes a new
    one behind its name; ``cheat`` one the game takes only while cheats are allowed. There is
    deliberately no field for the current value: the lists of many games contain passwords.
    ``description`` is the server's own text, or one made with M().
    """

    name: str
    arguments: str = ""
    description: str = ""
    variable: bool = False
    cheat: bool = False


@dataclass(frozen=True)
class CommandList:
    """What ``list_commands()`` found. ``complete`` is false if the game cannot name all its
    commands, e.g. because the list comes with the adapter; the user interface says so."""

    commands: Sequence[ConsoleCommand]
    complete: bool = True


@dataclass(frozen=True)
class DiscoveredServer:
    """A server found by a LAN scan.

    ``host`` and ``port`` are the values for the connection form; ``port`` is ``None`` when
    the scan cannot learn the remote-control port, so the form keeps its default. ``values``
    pre-fills further public connection fields, such as a query port.
    """

    adapter_id: str
    host: str
    port: int | None = None
    name: str | None = None
    game_type: str | None = None
    values: Mapping[str, str] = field(default_factory=dict)


class ConnectionSettings(BaseModel):
    """Base class for an adapter's connection schema.

    Subclasses add the fields their protocol needs. Supported field types are ``str``,
    ``int``, ``bool``, ``Literal[...]`` of strings and ``SecretStr``; a ``title`` and a
    ``description`` become the label and help text of the generated form. ``SecretStr``
    fields are stored encrypted and are never sent back to the browser.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str = Field(
        title=M("Host"),
        description=M("IP address or host name of the game server."),
        min_length=1,
        max_length=253,
    )
    port: int = Field(title=M("Port"), ge=1, le=65535)

    @field_validator("host")
    @classmethod
    def _check_host(cls, value: str) -> str:
        host = value.strip()
        if not HOST_PATTERN.fullmatch(host):
            raise ValueError(M("must be a host name or an IP address, without scheme or path"))
        return host


# Capability -> methods that must be implemented when the capability is declared.
# LOAD_STATS has no method of its own: it promises that query() fills ServerStatus.load.
_CAPABILITY_METHODS: dict[Capability, tuple[str, ...]] = {
    Capability.STATUS: ("query",),
    Capability.MAP_LIST: ("list_maps",),
    Capability.MAP_CHANGE: ("change_map",),
    Capability.RESTART_SOFT: ("restart",),
    Capability.RESTART_HARD: ("restart",),
    Capability.PLAYERS: ("list_players",),
    Capability.KICK: ("kick",),
    Capability.BAN: ("ban",),
    Capability.CONSOLE: ("console",),
    Capability.COMMAND_LIST: ("list_commands",),
    Capability.MANUAL_MAPS: ("look_up_map",),
    Capability.DISCOVER: ("discover",),
    Capability.BOTS: ("read_bots", "set_bots"),
    Capability.LIMITS: ("read_limits", "set_limits"),
    Capability.CHAT: ("say",),
    Capability.ROTATION: ("read_rotation", "rotation_file"),
}
MAX_BOTS = 256
MAX_CHAT_LENGTH = 200


class GameAdapter(ABC):
    """Base class for game adapters. See the module docstring and docs/architecture.md."""

    #: Stable identifier, stored with every server. Lower-case letters, digits, underscore.
    id: ClassVar[str]
    #: Name shown to users, e.g. "Counter-Strike 1.6".
    name: ClassVar[str]
    #: Group of related games, e.g. "counterstrike"; names the catalogue file. Map images
    #: are not shared within a family: they belong to one game (``id``).
    family: ClassVar[str]
    capabilities: ClassVar[frozenset[Capability]]
    connection_schema: ClassVar[type[ConnectionSettings]]
    #: Identifiers online image sources need for this game, by source: e.g.
    #: ``{"gametracker": "css", "gamebanana": "2", "steam_app": "730"}``. Optional.
    image_lookup: ClassVar[Mapping[str, str]] = {}
    #: What can be set about bots; required with ``Capability.BOTS``.
    bot_options: ClassVar[BotOptions | None] = None
    #: Names of the game types that every listed map without a ``game_type`` can be loaded with,
    #: in the order shown. Further game types are the ones that listed maps name themselves.
    common_game_types: ClassVar[tuple[str, ...]] = ()
    #: Maps the server lists although nobody plays them there, such as single-player chapters:
    #: matched against the whole key. LANPilot does not offer them for a map change.
    unplayable_maps: ClassVar[re.Pattern[str] | None] = None
    #: Whether all game types share the variables behind the limits. LANPilot then puts the
    #: server's own values back when it leaves a game type whose limits an operator set.
    limits_shared: ClassVar[bool] = False
    #: Whether the game itself saves the limits it runs with in its configuration file, so they
    #: also count without LANPilot. The user interface says so.
    limits_saved_by_game: ClassVar[bool] = False
    #: How the order of the maps is kept; required with ``Capability.ROTATION``.
    rotation_storage: ClassVar[RotationStorage | None] = None
    rotation_scope: ClassVar[RotationScope] = RotationScope.PLAIN
    #: Whether ``set_rotation()`` can say which map comes next. If not, the game itself goes on
    #: behind the map that runs.
    rotation_takes_next: ClassVar[bool] = True
    #: What operators should know about it, e.g. that players vote on the next map.
    rotation_hint: ClassVar[str] = ""
    #: The longest chat message ``say()`` takes.
    chat_max_length: ClassVar[int] = 120

    def __init__(self, connection: ConnectionSettings) -> None:
        if not isinstance(connection, self.connection_schema):
            raise TypeError(
                f"{type(self).__name__} needs {self.connection_schema.__name__}, "
                f"got {type(connection).__name__}"
            )
        self.connection = connection

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities

    async def close(self) -> None:  # noqa: B027 - optional hook, not abstract
        """Release connections. Called when the server is removed or LANPilot shuts down."""

    def forget_bots(self) -> None:  # noqa: B027 - optional hook, not abstract
        """An operator leaves the bots to the server again: drop settings that were kept for
        the next map. Nothing is sent."""

    def keep_limits(self, kept: Mapping[str, Mapping[str, int]]) -> None:  # noqa: B027
        """The limits operators set, by game type, whenever they change and once at the start.
        For games that take limits only together with a map: ``change_map()`` and ``restart()``
        add those of the game type they load. Nothing is sent."""

    def remember_maps(self, maps: Sequence[MapRef]) -> None:  # noqa: B027
        """The maps of the rotations LANPilot keeps and of the ones they replaced, whenever they
        change and once at the start. For games whose map list is, or depends on, the rotation:
        ``list_maps()`` must go on listing them. Nothing is sent."""

    @classmethod
    def playable(cls, key: str) -> bool:
        """Whether a map from the server's list is one people play."""
        return cls.unplayable_maps is None or cls.unplayable_maps.fullmatch(key) is None

    @abstractmethod
    async def query(self) -> ServerStatus:
        """Return the current status. Called frequently; keep it cheap."""

    async def list_maps(self) -> Sequence[MapRef]:
        """Return the maps the server can switch to."""
        raise UnsupportedError(M("{game} cannot list maps", game=self.name))

    async def change_map(self, target: MapRef) -> None:
        """Switch to ``target``, which LANPilot has checked to be in the server's map list."""
        raise UnsupportedError(M("{game} cannot change the map", game=self.name))

    async def restart(self, mode: RestartMode) -> None:
        raise UnsupportedError(M("{game} cannot restart", game=self.name))

    async def list_players(self) -> Sequence[Player]:
        raise UnsupportedError(M("{game} cannot list players", game=self.name))

    async def kick(self, player: Player, reason: str = "") -> None:
        raise UnsupportedError(M("{game} cannot kick players", game=self.name))

    async def ban(self, player: Player, reason: str = "") -> None:
        raise UnsupportedError(M("{game} cannot ban players", game=self.name))

    async def look_up_map(self, key: str) -> MapRef:
        """Check that the server has a map it does not list (a track outside the playlist)
        and return it. Raise ``CommandRejectedError`` if it has none of that name.
        ``change_map()`` must be able to switch to every map returned here."""
        raise UnsupportedError(M("{game} cannot add maps by hand", game=self.name))

    async def console(self, command: str) -> str:
        """Run a raw console command and return the server's answer. Administrators only."""
        raise UnsupportedError(M("{game} has no console", game=self.name))

    async def list_commands(self) -> CommandList:
        """Return what can be typed into the console, for suggestions and an overview.

        Asked when an administrator opens the console; LANPilot keeps the answer for a while.
        Ask the server if it can tell, and leave out what ``console()`` refuses. Never return
        values of settings: they may be passwords."""
        raise UnsupportedError(M("{game} cannot list its console commands", game=self.name))

    async def read_bots(self) -> BotSettings:
        """Return the bot settings the server has now.

        LANPilot compares the answer with what an operator set, so after ``set_bots()`` it
        must equal those settings for as long as they hold, also where the server stores
        them rounded or a part of them waits for the next map (``pending``). LANPilot asks
        after a map change, a restart and the first contact, not with every status.
        """
        raise UnsupportedError(M("{game} has no bots LANPilot can control", game=self.name))

    async def set_bots(self, settings: BotSettings) -> None:
        """Set number and difficulty of the bots.

        LANPilot has checked ``settings`` against ``bot_options`` and reads them back
        afterwards. Bots that are already playing should be replaced if the game gives a new
        difficulty only to new ones. Never load the level again for it.
        """
        raise UnsupportedError(M("{game} has no bots LANPilot can control", game=self.name))

    async def read_limits(self) -> Limits:
        """Return the limits of the game type that runs now, and which of them can be set.

        LANPilot compares the values with what an operator set, on the same occasions as the
        bots. After ``set_limits()`` they must equal those values for as long as they hold, also
        where they wait for the next map (``pending``).
        """
        raise UnsupportedError(M("{game} has no limits LANPilot can control", game=self.name))

    async def set_limits(self, values: Mapping[str, int]) -> None:
        """Set limits of the game type that runs now, without loading the level again.

        LANPilot has checked keys and numbers against the fields ``read_limits()`` returned and
        reads them back afterwards. The server's configuration files must stay as they are.
        """
        raise UnsupportedError(M("{game} has no limits LANPilot can control", game=self.name))

    async def say(self, message: str) -> None:
        """Show ``message`` to everybody on the server, as a message of the server.

        LANPilot passes one line of printable text, at most ``chat_max_length`` characters. The
        adapter replaces what would end the command or start another one on this engine.
        """
        raise UnsupportedError(M("{game} has no chat LANPilot can write to", game=self.name))

    async def read_rotation(self) -> Rotation:
        """Return the order of the maps the server has now.

        LANPilot compares it with the one an operator set: after a map change, when the server
        comes back, and when somebody opens the page.
        """
        raise UnsupportedError(M("{game} has no map rotation LANPilot can read", game=self.name))

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        """Give the server this order; ``maps[first]`` is the one to be played next.

        LANPilot reads it back afterwards. The map that runs goes on. ``source`` is
        ``Rotation.source`` as read before, when the server gets its own list back; the adapter
        may ignore it. ``maps`` is empty only then. ``STEERED``: only the next map is sent, and
        an empty list gives the choice back to the server. Implemented by every adapter that
        declares ``Capability.ROTATION``, except with ``RotationStorage.BY_HAND``.
        """
        raise UnsupportedError(M("{game} has no map rotation LANPilot can set", game=self.name))

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        """The rotation as a file for the server's configuration. Needs no connection where
        that is possible; ``game_type`` is the list's, see ``Rotation.game_type``."""
        raise UnsupportedError(M("{game} has no map rotation LANPilot can read", game=self.name))

    @classmethod
    def in_rotation(cls, item: MapRef) -> bool:
        """Whether a map of the server's list can be part of a rotation."""
        return True

    @classmethod
    async def discover(
        cls, networks: Sequence[IPv4Network], wait: float
    ) -> Sequence[DiscoveredServer]:
        """Find servers of this game in ``networks``, on request only, without passwords.

        ``wait`` is how long to wait for answers to a broadcast. Return soon after it plus
        the time follow-up queries need, report only servers whose address lies inside
        ``networks``, and never raise for a host that answers oddly: skip it.
        ``lanpilot.core.discovery`` has the helpers.
        """
        raise UnsupportedError(M("{game} cannot be discovered", game=cls.name))


def validate_adapter_class(cls: type[GameAdapter]) -> None:
    """Raise ``TypeError`` if an adapter class is inconsistent.

    Called when an adapter is registered, so a broken adapter never reaches a running
    LANPilot and the user interface can rely on ``capabilities`` matching what the adapter
    really implements.
    """
    from lanpilot.core.adapters.schema import describe_fields

    where = f"{cls.__module__}.{cls.__qualname__}"
    for attribute in ("id", "name", "family", "capabilities", "connection_schema"):
        if not hasattr(cls, attribute):
            raise TypeError(f"{where} does not define '{attribute}'")
    if not ADAPTER_ID_PATTERN.fullmatch(cls.id):
        raise TypeError(f"{where}: id {cls.id!r} must match {ADAPTER_ID_PATTERN.pattern}")
    if not isinstance(cls.capabilities, frozenset) or not all(
        isinstance(item, Capability) for item in cls.capabilities
    ):
        raise TypeError(f"{where}: capabilities must be a frozenset of Capability")
    if Capability.STATUS not in cls.capabilities:
        raise TypeError(f"{where}: every adapter must have Capability.STATUS")
    if not issubclass(cls.connection_schema, ConnectionSettings):
        raise TypeError(f"{where}: connection_schema must derive from ConnectionSettings")
    describe_fields(cls.connection_schema)  # raises on unsupported field types

    overriding = [base for base in cls.__mro__ if base not in (GameAdapter, ABC, object)]
    for method in sorted({name for names in _CAPABILITY_METHODS.values() for name in names}):
        implemented = any(method in vars(base) for base in overriding)
        declared = any(
            capability in cls.capabilities
            for capability, names in _CAPABILITY_METHODS.items()
            if method in names
        )
        if declared and not implemented:
            raise TypeError(
                f"{where}: declares a capability for {method}() but does not implement it"
            )
        if implemented and not declared:
            raise TypeError(f"{where}: implements {method}() but declares no capability for it")
    _validate_bot_options(cls, where)
    _validate_rotation(cls, where, overriding)
    if not 1 <= cls.chat_max_length <= MAX_CHAT_LENGTH:
        raise TypeError(f"{where}: chat_max_length must be between 1 and {MAX_CHAT_LENGTH}")


def _validate_rotation(cls: type[GameAdapter], where: str, overriding: Sequence[type]) -> None:
    storage = cls.rotation_storage
    if (Capability.ROTATION in cls.capabilities) != (storage is not None):
        raise TypeError(f"{where}: Capability.ROTATION and rotation_storage belong together")
    sets = any("set_rotation" in vars(base) for base in overriding)
    if sets != (storage not in (None, RotationStorage.BY_HAND)):
        raise TypeError(f"{where}: set_rotation() does not fit rotation_storage {storage}")


def _validate_bot_options(cls: type[GameAdapter], where: str) -> None:
    options = cls.bot_options
    if (Capability.BOTS in cls.capabilities) != (options is not None):
        raise TypeError(f"{where}: Capability.BOTS and bot_options belong together")
    if options is None:
        return
    if not options.modes or len(set(options.modes)) != len(options.modes):
        raise TypeError(f"{where}: bot_options needs at least one mode, and none twice")
    if not options.levels or not all(BOT_LEVEL_KEY.fullmatch(key) for key in options.levels):
        raise TypeError(f"{where}: bot_options.levels need keys matching {BOT_LEVEL_KEY.pattern}")
    if not 1 <= options.max_count <= MAX_BOTS:
        raise TypeError(f"{where}: bot_options.max_count must be between 1 and {MAX_BOTS}")


LINE_BREAK = re.compile(r"\r?\n")


def answer_lines(answer: str) -> list[str]:
    """The lines of an RCON answer, split at line feeds only.

    ``str.splitlines()`` also splits at ``\\x0b``, ``\\x0c``, ``\\x1c``-``\\x1e``, ``\\x85``,
    U+2028 and U+2029. A player can put those into a name and so turn one line of a player
    list into several, one of them a forged player line with an id and address of their
    choice. Adapters split answers that contain player names with this function.
    """
    return LINE_BREAK.split(answer)
