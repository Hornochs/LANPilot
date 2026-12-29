# Writing a game adapter

Support for a game is one class: an *adapter*. It says what the game can do and how to
reach a server, and implements the calls for it. LANPilot generates the "add server" form,
polls the status, stores the map list, checks permissions and writes the audit log; none of
that is the adapter's business.

The reference for the interface is [architecture.md](architecture.md#adapter-interface).
This page walks through a complete adapter: first the minimum, then
[bots, limits, map rotation, chat and the rest](#what-else-a-game-can-do). Its code is executed
by the project's tests, so it stays correct.

## The example game

"Lineworld" is an imaginary game whose dedicated server has a text protocol on a TCP port.
A client sends one line and gets one line back:

| Request | Answer |
|---|---|
| `STATUS` | `OK <server name>\|<map>\|<players>\|<max players>` |
| `MAPS <password>` | `OK <map>,<map>,…` |
| `MAP <password> <map>` | `OK` |
| anything with a wrong password | `ERR auth` |
| an unknown map | `ERR nomap` |

## The adapter

<!-- example: adapter -->
```python
import asyncio
import re
from collections.abc import Sequence

from pydantic import Field, SecretStr

from lanpilot.core.adapters import (
    AuthenticationError,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    GameAdapter,
    MapRef,
    ProtocolError,
    ServerStatus,
    ServerUnreachableError,
)

# What a map name may look like. Checked before a name is put into a command.
MAP_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_LINE = 64 * 1024


class LineworldConnection(ConnectionSettings):
    """How to reach a server. The "add server" form is generated from these fields."""

    port: int = Field(default=4000, title="Port", ge=1, le=65535)
    password: SecretStr = Field(
        title="Admin password",
        description="The value of admin_password in the server's lineworld.cfg.",
    )


class LineworldAdapter(GameAdapter):
    id = "lineworld"
    name = "Lineworld"
    family = "lineworld"
    capabilities = frozenset({Capability.STATUS, Capability.MAP_LIST, Capability.MAP_CHANGE})
    connection_schema = LineworldConnection

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        assert isinstance(connection, LineworldConnection)
        self._settings = connection

    async def _ask(self, line: str) -> str:
        """Send one line and return the payload of the answer."""
        try:
            reader, writer = await asyncio.open_connection(
                self._settings.host, self._settings.port, limit=MAX_LINE
            )
        except OSError as exc:
            raise ServerUnreachableError("The server did not accept the connection.") from exc
        try:
            writer.write(line.encode() + b"\n")
            await writer.drain()
            answer = (await reader.readline()).decode(errors="replace").strip()
        except (OSError, ValueError) as exc:
            raise ProtocolError("The server sent an answer LANPilot cannot read.") from exc
        finally:
            writer.close()

        status, _, payload = answer.partition(" ")
        if status == "OK":
            return payload
        if answer == "ERR auth":
            raise AuthenticationError("The server refused the admin password.")
        if answer == "ERR nomap":
            raise CommandRejectedError("The server does not have this map.")
        raise ProtocolError("The server sent an answer LANPilot does not understand.")

    async def query(self) -> ServerStatus:
        fields = (await self._ask("STATUS")).split("|")
        try:
            name, current, players, max_players = fields
            return ServerStatus(
                name=name[:100],
                players=int(players),
                max_players=int(max_players),
                map=MapRef(current) if MAP_NAME.fullmatch(current) else None,
            )
        except ValueError as exc:
            raise ProtocolError("The status answer has an unexpected format.") from exc

    async def list_maps(self) -> Sequence[MapRef]:
        password = self._settings.password.get_secret_value()
        names = (await self._ask(f"MAPS {password}")).split(",")
        return [MapRef(name) for name in names if MAP_NAME.fullmatch(name)]

    async def change_map(self, target: MapRef) -> None:
        if not MAP_NAME.fullmatch(target.key):
            raise CommandRejectedError("This map name cannot be sent to the server.")
        password = self._settings.password.get_secret_value()
        await self._ask(f"MAP {password} {target.key}")
```

The rules behind it:

- **`capabilities` and the methods must agree.** LANPilot refuses an adapter that declares
  a capability without implementing its method, or the other way round.
- **Secrets are `SecretStr` fields.** They are stored encrypted, never shown again, and kept
  out of the log. Never put a password into an exception message.
- **Raise the adapter errors.** Their messages are shown to operators:
  `ServerUnreachableError`, `AuthenticationError`, `CommandRejectedError`, `ProtocolError`.
- **Distrust the server.** Bound what you read (`limit=`), tolerate garbage, and drop
  entries that do not look like what you expect, as `list_maps()` does. Split answers
  that contain player names with `answer_lines()` from `lanpilot.core.adapters`, not
  `str.splitlines()`: that also splits at characters such as `\x0b` or U+2028 that a
  player can put into a name to forge a line. Refuse to kick or ban when an id appears
  more than once.
- **Validate before you send.** LANPilot only passes maps from the stored list to
  `change_map()`, but that list came from the server. Check every value that goes into a
  command against a strict pattern, so a crafted map name cannot smuggle in a second
  command.
- **Do not add timeouts around whole calls.** LANPilot limits every call; an adapter only
  needs timeouts where its protocol has no end marker.
- LANPilot keeps one adapter instance per server and calls it from one task at a time. An
  adapter may therefore keep a connection open; release it in `close()`.
- **Texts users see.** An adapter that ships with LANPilot wraps its form titles,
  descriptions and error messages in `M("…")` (`from lanpilot.i18n import M`; values as
  `M("No map named {name}.", name=key)`) and comes with the German translation (see
  "Texts and translations" in [CONTRIBUTING.md](../CONTRIBUTING.md)). A third-party adapter
  may use plain English strings; they are shown as they are.

## What else a game can do

The example shows the minimum for a useful adapter. Declare whatever else the game's protocol
offers; the server page then shows the controls for it, and nothing for what is missing.

| Capability | You implement | LANPilot adds |
|---|---|---|
| `STATUS` (required) | `query()` | dashboard card, live updates |
| `LOAD_STATS` | `ServerStatus.load`, filled by `query()` | load values on the server page |
| `MAP_LIST` | `list_maps()` | stored map list with images |
| `MAP_CHANGE` | `change_map()`; optional `common_game_types`, `unplayable_maps` | "Change map" with search, "Change game type" if there are game types |
| `MANUAL_MAPS` | `look_up_map()` | adding maps the server does not list |
| `RESTART_SOFT`, `RESTART_HARD` | `restart()` | "Restart the match", "Reload the level" |
| `PLAYERS`, `KICK`, `BAN` | `list_players()`, `kick()`, `ban()` | player table with buttons |
| `BOTS` | `read_bots()`, `set_bots()`, `bot_options`; optional `forget_bots()` | number and difficulty, kept and set again |
| `LIMITS` | `read_limits()`, `set_limits()`; optional `keep_limits()`, `limits_shared`, `limits_saved_by_game` | time and score limits, kept per game type and set again |
| `ROTATION` | `read_rotation()`, `rotation_file()`, `rotation_storage`, and `set_rotation()` unless it is `BY_HAND`; optional `rotation_scope`, `rotation_takes_next`, `rotation_hint`, `in_rotation()`, `remember_maps()` | the "Map rotation" page: order, "Play next", comparison with the server, download as a file |
| `CHAT` | `say()`; optional `chat_max_length` | "Message to everyone" |
| `CONSOLE` | `console()` | raw console for administrators |
| `COMMAND_LIST` | `list_commands()` | suggestions in the console and an overview of all commands |
| `DISCOVER` | `discover()` | LAN scan |

Bots, limits and the rotation work alike: your adapter **reads** what the server has now and
**sets** what it is told. LANPilot stores what operators chose, checks it, reads it back after
setting it, compares it again after map changes and restarts, and writes the audit log. Do none of
that in the adapter.

### The example with bots, limits, rotation and chat

A newer version of the Lineworld server has four more commands. Without the last part, the first
three return the current value:

| Request | Answer |
|---|---|
| `LIMIT <password> [<minutes>]` | `OK <minutes>` |
| `BOTS <password> [<number> <difficulty>]` | `OK <number> <difficulty>` |
| `ORDER <password> [<map>,<map>,… <next map>]` | `OK <map>,<map>,… <next map>`; a restart brings back the order in `lineworld.cfg` |
| `SAY <password> <text>` | `OK` |

The additions are shown as a subclass to keep them apart; in a real adapter they go into the class
itself.

<!-- example: match -->
```python
from collections.abc import Mapping

from lanpilot.core.adapters import (
    BotMode,
    BotOptions,
    BotSettings,
    LimitField,
    Limits,
    Rotation,
    RotationFile,
    RotationStorage,
)


class LineworldMatchAdapter(LineworldAdapter):
    capabilities = LineworldAdapter.capabilities | {
        Capability.BOTS,
        Capability.LIMITS,
        Capability.ROTATION,
        Capability.CHAT,
    }
    bot_options = BotOptions(
        modes=(BotMode.FIXED,),
        levels={"easy": "Easy", "normal": "Normal", "hard": "Hard"},
        max_count=8,
    )
    rotation_storage = RotationStorage.MEMORY  # a restart of the server forgets it

    async def _value(self, name: str, new: str = "") -> str:
        """Read one of the server's values, or set it."""
        password = self._settings.password.get_secret_value()
        return await self._ask(f"{name} {password} {new}".rstrip())

    async def read_limits(self) -> Limits:
        field = LimitField("time", "Time limit", "minutes", most=120)
        try:
            minutes = int(await self._value("LIMIT"))
        except ValueError as exc:
            raise ProtocolError("The time limit is not a number.") from exc
        return Limits("", (field,), {"time": minutes})  # "": Lineworld has no game types

    async def set_limits(self, values: Mapping[str, int]) -> None:
        if "time" in values:
            await self._value("LIMIT", str(values["time"]))

    async def read_bots(self) -> BotSettings:
        count, _, level = (await self._value("BOTS")).partition(" ")
        if not count.isdecimal():
            raise ProtocolError("The number of bots is not a number.")
        # A difficulty LANPilot does not offer is None, not an error.
        known = level if level in self.bot_options.levels else None
        return BotSettings(int(count), BotMode.FIXED, known)

    async def set_bots(self, settings: BotSettings) -> None:
        await self._value("BOTS", f"{settings.count} {settings.level}")

    async def read_rotation(self) -> Rotation:
        order, _, coming = (await self._value("ORDER")).partition(" ")
        maps = tuple(MapRef(name) for name in order.split(",") if MAP_NAME.fullmatch(name))
        return Rotation("", maps, MapRef(coming) if MAP_NAME.fullmatch(coming) else None)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        names = [item.key for item in maps]
        if not names or not all(MAP_NAME.fullmatch(name) for name in names):
            raise CommandRejectedError("This rotation cannot be sent to the server.")
        await self._value("ORDER", f"{','.join(names)} {names[first]}")

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        order = ",".join(item.key for item in maps)
        hint = "Replace the line in lineworld.cfg on the server."
        return RotationFile("lineworld.cfg", f"rotation = {order}\n", hint)

    async def say(self, message: str) -> None:
        # LANPilot passes one printable line, and in this protocol nothing but the end of the
        # line has a meaning. Most consoles need more care: quotation marks, ";", "//".
        await self._value("SAY", message)
```

`src/lanpilot/games/demo.py` implements all of it, with several game types. Set
`LANPILOT_ENABLE_DEMO_ADAPTER=true` to see in the browser what LANPilot makes of it.

### Bots

`Capability.BOTS` is for games with bots of their own.

- `bot_options = BotOptions(modes, levels, max_count, hint)` says whether the number means "fill up to
  this many players" (`BotMode.FILL`), "always this many bots" (`BotMode.FIXED`) or either, the
  difficulties as key → name, the largest number, and what operators should know (that bots wait for
  the first person, for example).
- `set_bots(settings)` gets checked values only. Replace the bots that play if the game gives a new
  difficulty only to new ones, but never load the level for it.
- `read_bots()` returns what the server has **now**. LANPilot calls `set_bots()` again if it differs
  from what an operator set, so the two must agree: return the number that was set where the server
  stores it rounded, and set `pending=True` when a part waits for the next map. Use `None` for a mode
  or level you do not offer.
- If you keep settings for the next map, drop them in `forget_bots()`.

### Limits

`Capability.LIMITS` is about when a match ends.

- `read_limits()` returns `Limits(game_type, fields, values, pending)` for the game type that runs now:
  its name as in `ServerStatus.game_type` ("" without game types), what can be set
  (`LimitField(key, label, unit, least, most)`) and the values, `None` for one that is no whole number.
  Offer a field only if you have seen the server act on it.
- `set_limits(values)` gets checked numbers for those fields. Use console variables or the like, and
  **do not change a configuration file**. If the game itself saves the limits it runs with (UT99, UT3),
  set `limits_saved_by_game = True`; the user interface then tells operators.
- If the game takes limits only with a map, implement `keep_limits(kept)`: you get everything operators
  have set, by game type, and add it when you load a map.
- Set `limits_shared = True` if all game types use the same variables.

### Map rotation

`Capability.ROTATION` is about which maps come, and in which order. `rotation_storage` says where the
server keeps the list, and so what LANPilot does when it differs:

| `RotationStorage` | The list | LANPilot |
|---|---|---|
| `FILE` | is saved by the server and survives a restart | sets it once; asks if it was changed |
| `MEMORY` | is gone after a restart, the server's own is back | sets it again after a restart; asks if it is a new one |
| `STEERED` | cannot be set, only the next map can | names the next map after every map change |
| `BY_HAND` | can only be read | offers the file for download |

- `read_rotation()` returns `Rotation(game_type, maps, next, source, shuffled)`. `source` is the text the
  list was read from, if it says more than the maps; it comes back in `set_rotation()` when the server
  is to have its own list again. `shuffled=True` says that the server mixes its own list when it
  starts, so that another order is not taken for somebody's change.
- `set_rotation(maps, first, source)` makes `maps[first]` the next map and must not end the match that
  runs. With an empty list a `STEERED` server decides again. Check every name before it goes into a
  command, and check everything before you take the old list apart.
- `rotation_file(maps, game_type)` returns the list in the form of the game's own configuration, with a
  hint where it belongs.
- `rotation_scope`: `MIXED` if entries name game types, `PER_GAME_TYPE` if every type has its own list.
- `rotation_takes_next = False` if the game itself goes on behind the running map; "Play next" is then
  not offered.
- `rotation_hint` is a sentence for operators, for example that players vote on the next map.
- `in_rotation(item)` leaves out maps that cannot be part of a rotation. `remember_maps(maps)` is for
  games whose map list depends on the rotation: `list_maps()` must go on listing the maps you get there.

### Chat

`Capability.CHAT`: `say(message)` gets one line of printable text of at most `chat_max_length`
characters, typed by an operator. Replace what your engine takes for the end of the command, a comment
or another command; test it with a simulator that behaves the same.

### Players

- **Players** (`Capability.PLAYERS`, `KICK`, `BAN`): `list_players()` returns `Player`
  entries whose `id` is what `kick()` and `ban()` need, unique on the server. Mark bots with
  `bot=True` and set `can_kick`/`can_ban` to `False` for entries the protocol cannot remove;
  the interface then shows no button for them. LANPilot lists the players again right before
  a kick or ban and passes the fresh entry. The `reason` is free text from an operator:
  leave it out or reduce it to harmless characters before it goes into a command.

### Maps and game types

- **Map images** are looked up online with the identifiers the adapter declares in the
  optional class attribute `image_lookup`, e.g. `{"gametracker": "css", "gamebanana": "2",
  "steam_app": "730"}` (GameTracker's game slug, GameBanana's game id, Steam app id) or
  `{"tmx": "tmnf.exchange"}` (TrackMania Exchange sites). A map whose `MapRef.extra` carries
  a `workshop_id` is looked up in the Steam Workshop, one with a `uid` on TMX.
- **Stock map names** for the map picker can be added to the catalogue in
  `src/lanpilot/catalog/<family>.toml`: a table named after the adapter id with
  `map_key = "Display name"` lines.
- **Maps the server does not list** (e.g. Trackmania tracks outside the playlist): declare
  `Capability.MANUAL_MAPS` and implement `look_up_map(key)`, which asks the server whether
  it has that map and returns it as a `MapRef`. Administrators can then add such maps on
  the server's "Maps" page; `change_map()` must cope with them.
- **Game types.** If maps belong to game types, return one `MapRef` per map and game type. If any
  map goes with any type, leave `game_type` empty and list the types in `common_game_types`; the
  chosen one is in `target.game_type` when `change_map()` is called.
- **Maps nobody plays** (single-player chapters, test maps) that the server lists nevertheless go
  into the pattern `unplayable_maps`; LANPilot then does not offer them.

### Status, console and LAN scan

- **Load** (`Capability.LOAD_STATS`): declare it when `query()` fills `ServerStatus.load`
  (for example `{"cpu": 12.5, "fps": 128.0}`); the contract checks that it does.
- **Details**: facts that are text, not measurements (a version, a list of mods), go into
  `ServerStatus.details` (`{"Version": "2.1.24"}`). They need no capability and appear on
  the server page below the load values, line breaks kept (one list item per line). Keep
  them short and printable: they come from the server.
- **No player limit:** report `max_players=0`; LANPilot then shows only the players.
- **LAN scan** (`Capability.DISCOVER`): the classmethod `discover(networks, wait)` finds
  servers of the game without a password, on request only. `wait` is how long to wait for
  answers to a broadcast. Return `DiscoveredServer(adapter_id, host, port, name, game_type,
  values)` for servers inside `networks` only (`port` is `None` when the scan cannot learn
  the remote-control port; `values` pre-fills further public connection fields, such as a
  query port), and skip hosts that answer oddly rather than raising. `lanpilot.core.discovery`
  has the helpers (`broadcast()`, `gather_found()`, `clean_text()`), `lanpilot.testing.lan`
  examples of simulators.
- **Console** (`Capability.CONSOLE`): `console(command)` sends one line as it is and returns
  the server's answer. Only administrators can use it, and only when the console is switched
  on in the configuration.
- **Commands of the console** (`Capability.COMMAND_LIST`): `list_commands()` returns a
  `CommandList` of `ConsoleCommand(name, arguments, description, variable, cheat)`. LANPilot
  suggests them while an administrator types and shows them all in an overview. Ask the server if
  it can tell (`cvarlist`, `help`); if it cannot, return a list of your own with
  `complete=False`, and LANPilot says that there may be more. `variable` marks settings, `cheat`
  what works only with cheats. **Never put the value of a setting into the description**: such
  lists contain passwords. Leave out what `console()` refuses. LANPilot removes duplicates and
  unprintable text, sorts the list and keeps it for ten minutes.

## Testing it

Tests must not need a real game server. Write a small simulator of the protocol and run the
contract check against it. `check_adapter()` exercises every capability the adapter declares
and verifies that everything else is refused.

<!-- example: test -->
```python
import asyncio

from pydantic import SecretStr

from lanpilot.testing.contract import check_adapter

MAPS = ["meadow", "canyon", "harbor"]


class LineworldSimulator:
    def __init__(self, password: str) -> None:
        self.password = password
        self.current = MAPS[0]

    def answer(self, line: str) -> str:
        words = line.split()
        if words == ["STATUS"]:
            return f"OK Test server|{self.current}|2|8"
        if len(words) >= 2 and words[1] != self.password:
            return "ERR auth"
        if words[0] == "MAPS":
            return "OK " + ",".join(MAPS)
        if words[0] == "MAP" and words[2] in MAPS:
            self.current = words[2]
            return "OK"
        return "ERR nomap"

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        line = (await reader.readline()).decode().rstrip("\n")
        writer.write(self.answer(line).encode() + b"\n")
        await writer.drain()
        writer.close()

    async def start(self) -> asyncio.Server:
        return await asyncio.start_server(self.handle, "127.0.0.1", 0)


async def check(adapter_class: type[LineworldAdapter], simulator: LineworldSimulator) -> None:
    server = await simulator.start()
    port = server.sockets[0].getsockname()[1]
    password = SecretStr(simulator.password)
    connection = LineworldConnection(host="127.0.0.1", port=port, password=password)
    try:
        await check_adapter(adapter_class(connection))
    finally:
        server.close()
        await server.wait_closed()


async def test_lineworld_fulfils_the_contract() -> None:
    await check(LineworldAdapter, LineworldSimulator("s3cret"))
```

For bots, limits and the rotation, `check_adapter()` sets several values and expects to read the same
ones back; for the chat it sends everything an operator can type. The simulator therefore has to
keep what it is told, like the real server:

<!-- example: match-test -->
```python
class LineworldMatchSimulator(LineworldSimulator):
    def __init__(self, password: str) -> None:
        super().__init__(password)
        self.values = {"LIMIT": "20", "BOTS": "0 normal", "ORDER": "meadow,canyon canyon"}
        self.messages: list[str] = []

    def answer(self, line: str) -> str:
        name, _, rest = line.partition(" ")
        password, _, new = rest.partition(" ")
        if name != "SAY" and name not in self.values:
            return super().answer(line)
        if password != self.password:
            return "ERR auth"
        if name == "SAY":
            self.messages.append(new)
            return "OK"
        if new:
            self.values[name] = new
        return f"OK {self.values[name]}"


async def test_lineworld_match_controls_fulfil_the_contract() -> None:
    simulator = LineworldMatchSimulator("s3cret")
    await check(LineworldMatchAdapter, simulator)
    assert simulator.messages[0] == "hello"
```

Add tests of your own for what the contract cannot know: wrong passwords, malformed
answers, and every quirk of the real server you ran into.

## Registering it

Adapters are found through the entry point group `lanpilot.adapters`.

For an adapter that ships with LANPilot, put the module under `src/lanpilot/games/` and add
a line to `pyproject.toml`:

```toml
[project.entry-points."lanpilot.adapters"]
lineworld = "lanpilot.games.lineworld:LineworldAdapter"
```

An adapter can also live in its own Python package with the same section in its
`pyproject.toml`. Installing that package into LANPilot's environment makes the game
appear under "Add a server"; LANPilot itself is not changed. A package that fails to load
is logged and skipped.

## Before you open a pull request

1. The adapter, and a transport module under `core/transports/` if other games share the
   protocol.
2. A simulator or recorded answers, a test calling `check_adapter()`, and tests for errors.
3. `docs/games/<game>.md` with what you verified against a **real** server: versions,
   ports, how to enable remote control, exact commands, quirks. For bots, limits and the
   rotation also: what survives a map change and what a restart, and that the server really
   ends the match at the limit and loads the maps in your order.
4. The German translation of the new texts, or a note in the pull request that you cannot
   provide it.
5. A line in `CHANGELOG.md`, and the game in the tables under "Game support" in the
   [README](../README.md#game-support).

Games without any remote control are welcome too: an adapter with only `STATUS` puts them
on the dashboard.
