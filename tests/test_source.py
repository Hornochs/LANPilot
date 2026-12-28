"""Source RCON transport and the CS:Source, CS:GO and CS2 adapters, against the simulator."""

import asyncio
import struct
import threading
from collections.abc import AsyncIterator, Iterator
from typing import Literal

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from lanpilot.auth.roles import Role
from lanpilot.core.adapters import (
    AuthenticationError,
    Capability,
    CommandRejectedError,
    MapRef,
    ProtocolError,
    RestartMode,
    ServerUnreachableError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.core.adapters.schema import describe_fields
from lanpilot.core.transports import source_rcon
from lanpilot.core.transports.source_rcon import SourceRcon
from lanpilot.games.counterstrike.source import (
    CounterStrike2Adapter,
    CounterStrikeGlobalOffensiveAdapter,
    CounterStrikeSourceAdapter,
    SourceConnection,
    parse_cs2_status,
    parse_maps,
    parse_status,
    parse_workshop_maps,
)
from lanpilot.games.valve.source import (
    SourceAdapter,
    parse_rates,
    parse_standings,
    parse_users,
    scoreboard_ping,
)
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.source import CS2_RESOURCES, SPLIT_SIZE, SourceSimulator
from tests.conftest import ClientFactory, Query, UserFactory, csrf_token, sign_in

PASSWORD = "rcon-s3cret"

# How LANPilot asks for the game mode that runs.
MODE_QUERY = ["game_type", "game_mode"]


@pytest.fixture(params=["cs2", "csgo", "css"])
async def server(request: pytest.FixtureRequest) -> AsyncIterator[SourceSimulator]:
    async with SourceSimulator(password=PASSWORD, game=request.param) as simulator:
        yield simulator


@pytest.fixture
async def cs2() -> AsyncIterator[SourceSimulator]:
    async with SourceSimulator(password=PASSWORD, workshop_maps=("bhop_water",)) as simulator:
        yield simulator


@pytest.fixture
async def css() -> AsyncIterator[SourceSimulator]:
    async with SourceSimulator(password=PASSWORD, game="css") as simulator:
        yield simulator


def rcon(server: SourceSimulator, password: str = PASSWORD) -> SourceRcon:
    return SourceRcon("127.0.0.1", server.port, password, timeout_seconds=0.5, quiet_seconds=0.05)


def connection(server: SourceSimulator, password: str = PASSWORD) -> SourceConnection:
    return SourceConnection(host="127.0.0.1", port=server.port, rcon_password=SecretStr(password))


# --- transport -----------------------------------------------------------------------------


async def test_execute_returns_the_output(server: SourceSimulator) -> None:
    client = rcon(server)

    space = "" if server.cs2 else " "  # CS:Source's echo adds a space
    assert await client.execute("echo hello") == f"hello{space}\n"
    assert await client.execute("mp_restartgame 1") == ""  # prints nothing
    assert "nosuchcommand" in await client.execute("nosuchcommand")
    assert await client.execute("echo again") == f"again{space}\n"
    await client.close()

    assert server.commands == ["echo hello", "mp_restartgame 1", "nosuchcommand", "echo again"]
    assert server.connections == 1  # one login for all commands


async def test_long_output_arrives_complete(server: SourceSimulator) -> None:
    server.maps = [f"de_map_{index:04d}" for index in range(800)]
    client = rcon(server)

    listing = await client.execute("maps *")
    await client.close()

    assert len(listing) > 2 * SPLIT_SIZE  # Source 1 sends this in several packets
    assert parse_maps(listing, cs2=server.cs2) == server.maps


async def test_wrong_password_is_sent_only_once(server: SourceSimulator) -> None:
    client = rcon(server, "wrong-password")

    for _ in range(5):
        with pytest.raises(AuthenticationError) as refused:
            await client.execute("status")
        assert "wrong-password" not in str(refused.value)

    assert server.bad_passwords == 1
    assert server.commands == []


@pytest.mark.parametrize("password", ["", "null\x00byte"])
def test_passwords_the_protocol_cannot_carry_are_refused_locally(password: str) -> None:
    with pytest.raises(AuthenticationError):
        SourceRcon("127.0.0.1", 27015, password)


@pytest.mark.parametrize(
    "command", ["", "   ", "status\nquit", "status\rquit", "a\x00b", "x" * 1001]
)
async def test_commands_that_would_break_the_packet_are_rejected(
    server: SourceSimulator, command: str
) -> None:
    with pytest.raises(CommandRejectedError):
        await rcon(server).execute(command)

    assert server.connections == 0


async def test_silent_server_is_unreachable(server: SourceSimulator) -> None:
    server.silent = True

    with pytest.raises(ServerUnreachableError):
        await rcon(server).execute("status")


async def test_closed_port_is_unreachable(server: SourceSimulator) -> None:
    client = rcon(server)
    server.stop()

    with pytest.raises(ServerUnreachableError):
        await client.execute("status")


async def test_dropped_connection_is_reported_and_reopened(server: SourceSimulator) -> None:
    client = rcon(server)
    server.drop_after_login = True

    with pytest.raises(ServerUnreachableError):
        await client.execute("echo one")

    server.drop_after_login = False
    assert (await client.execute("echo two")).strip() == "two"
    await client.close()
    assert server.connections == 2


async def test_idle_connection_is_replaced(
    server: SourceSimulator, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = rcon(server)
    await client.execute("echo one")
    monkeypatch.setattr(source_rcon, "IDLE_RECONNECT_SECONDS", 0.0)

    await client.execute("echo two")
    await client.close()

    assert server.connections == 2


async def test_command_after_a_csgo_map_change_uses_a_new_connection() -> None:
    async with SourceSimulator(password=PASSWORD, game="csgo") as server:
        client = rcon(server)
        assert await client.execute("changelevel cs_office") == ""  # log line removed
        assert await client.execute("echo after") == "after \n"
        await client.close()

    assert server.commands == ["changelevel cs_office", "echo after"]  # each sent once
    assert server.connections == 2


async def test_connection_lost_during_an_answer_is_not_retried() -> None:
    """Once the server has started answering, it ran the command: never send it twice."""
    commands: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        def reply(packet_id: int, packet_type: int, body: bytes) -> bytes:
            payload = struct.pack("<ii", packet_id, packet_type) + body + b"\x00\x00"
            return struct.pack("<i", len(payload)) + payload

        await reader.read(1024)
        writer.write(reply(1, 2, b""))
        commands.append(await reader.read(1024))
        writer.write(reply(2, 0, b"first\n") + reply(3, 0, b""))  # a complete answer
        commands.append(await reader.read(1024))
        writer.write(reply(4, 0, b"partial"))  # half an answer, then the line drops
        await writer.drain()
        writer.close()

    listener = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    try:
        client = SourceRcon("127.0.0.1", port, "pw", timeout_seconds=0.5)
        assert await client.execute("echo first") == "first\n"
        with pytest.raises(ServerUnreachableError):
            await client.execute("changelevel de_dust2")  # on the kept connection
    finally:
        listener.close()

    assert len(commands) == 2  # the second command was not sent again


async def test_malformed_packet_is_a_protocol_error() -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(1024)
        writer.write(struct.pack("<i", 10_000_000) + b"x" * 64)  # absurd size field
        await writer.drain()
        await reader.read(1024)
        writer.close()

    listener = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    try:
        with pytest.raises(ProtocolError):
            await SourceRcon("127.0.0.1", port, "pw", timeout_seconds=0.5).execute("status")
    finally:
        listener.close()


async def test_answers_of_an_abandoned_command_are_skipped() -> None:
    """Packets with ids the client is not waiting for are ignored."""

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        def reply(packet_id: int, packet_type: int, body: bytes) -> bytes:
            payload = struct.pack("<ii", packet_id, packet_type) + body + b"\x00\x00"
            return struct.pack("<i", len(payload)) + payload

        await reader.read(1024)
        writer.write(reply(1, 2, b""))  # login accepted (the client's first id is 1)
        await reader.read(1024)
        writer.write(reply(999, 0, b"stale output\n") + reply(2, 0, b"fresh\n") + reply(3, 0, b""))
        await writer.drain()
        await reader.read(1024)
        writer.close()

    listener = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = listener.sockets[0].getsockname()[1]
    try:
        client = SourceRcon("127.0.0.1", port, "pw", timeout_seconds=0.5)
        assert await client.execute("echo fresh") == "fresh\n"
        await client.close()
    finally:
        listener.close()


# --- parsing -------------------------------------------------------------------------------


def test_cs2_map_listing_leaves_out_other_resources() -> None:
    listing = "".join(f"\t{name}\n" for name in ("de_dust2", *CS2_RESOURCES, "cs_office"))
    listing += "\tevil;quit\n\ttwo words\n\tde_dust2\n"

    assert parse_maps(listing, cs2=True) == ["de_dust2", "cs_office"]


def test_source1_map_listing() -> None:
    # As measured on CS:Source, plus a ".bsp" variant and lines that must not count.
    listing = (
        "-------------\n"
        "PENDING:   (fs) de_dust2\n"
        "PENDING:   (fs) cs_office\n"
        "PENDING:   (fs) de_nuke.bsp\n"
        "PENDING:   (fs) de_dust2\n"
        "readme.txt\nPENDING:   (fs) evil;quit\nPENDING:   (fs) two words\nMaps listed\n"
    )

    assert parse_maps(listing, cs2=False) == ["de_dust2", "cs_office", "de_nuke"]


def test_workshop_listing() -> None:
    assert parse_workshop_maps("bhop_water\n\nsurf_x\nbad name\nbhop_water\n") == [
        "bhop_water",
        "surf_x",
    ]


# --- adapters ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("adapter_class", "game"),
    [
        (CounterStrike2Adapter, "cs2"),
        (CounterStrikeGlobalOffensiveAdapter, "csgo"),
        (CounterStrikeSourceAdapter, "css"),
    ],
)
async def test_adapters_fulfil_the_contract(
    adapter_class: type[SourceAdapter], game: Literal["cs2", "csgo", "css"]
) -> None:
    async with SourceSimulator(password=PASSWORD, game=game) as simulator:
        await check_adapter(adapter_class(connection(simulator)))


def test_adapters_are_registered_and_describe_their_form() -> None:
    registry = load_registry()
    assert registry.get("cs2") is CounterStrike2Adapter
    assert registry.get("csgo") is CounterStrikeGlobalOffensiveAdapter
    assert registry.get("css") is CounterStrikeSourceAdapter
    assert Capability.LOAD_STATS not in CounterStrike2Adapter.capabilities
    assert Capability.LOAD_STATS in CounterStrikeSourceAdapter.capabilities

    fields = {field.name: field for field in describe_fields(SourceConnection)}
    assert list(fields) == ["host", "port", "rcon_password"]
    assert fields["port"].default == 27015
    assert fields["rcon_password"].kind == "password"


async def test_cs2_status_maps_and_restarts(cs2: SourceSimulator) -> None:
    game = CounterStrike2Adapter(connection(cs2))

    status = await game.query()
    assert (status.name, status.players, status.max_players) == ("Simulated srcds", 2, 16)
    assert status.map == MapRef("de_dust2")
    assert status.load == {}

    maps = await game.list_maps()
    assert {item.key for item in maps} == {*cs2.maps, "bhop_water"}
    assert maps[-1].extra == {"workshop": "1"}

    await game.change_map(MapRef("cs_office"))
    assert (await game.query()).map == MapRef("cs_office")
    await game.restart(RestartMode.SOFT)
    await game.restart(RestartMode.HARD)
    await game.close()

    assert cs2.restarts == ["soft", "hard"]
    assert [command for command in cs2.commands if command not in MODE_QUERY] == [
        "maps *",
        "ds_workshop_listmaps",
        "changelevel cs_office",
        "mp_restartgame 1",
        "ds_workshop_listmaps",
        "changelevel cs_office",
    ]


async def test_cs2_workshop_maps(cs2: SourceSimulator) -> None:
    game = CounterStrike2Adapter(connection(cs2))
    [workshop] = [item for item in await game.list_maps() if item.extra]

    await game.change_map(workshop)
    assert (await game.query()).map == MapRef("bhop_water")
    await game.restart(RestartMode.HARD)  # the level is reloaded the workshop way, too
    await game.close()

    assert [command for command in cs2.commands if command not in MODE_QUERY][-3:] == [
        "ds_workshop_changelevel bhop_water",
        "ds_workshop_listmaps",
        "ds_workshop_changelevel bhop_water",
    ]
    assert cs2.restarts == ["hard"]


async def test_unknown_map_is_reported(server: SourceSimulator) -> None:
    game = CounterStrikeSourceAdapter(connection(server))

    with pytest.raises(CommandRejectedError, match="does not have the map de_train"):
        await game.change_map(MapRef("de_train"))
    await game.close()


async def test_change_during_loading_is_reported(cs2: SourceSimulator) -> None:
    game = CounterStrike2Adapter(connection(cs2))
    cs2.loading = True

    with pytest.raises(CommandRejectedError, match="still loading"):
        await game.change_map(MapRef("cs_office"))
    with pytest.raises(CommandRejectedError, match="still loading"):
        await game.restart(RestartMode.HARD)
    await game.close()

    assert cs2.current_map == "de_dust2"


@pytest.mark.parametrize("name", ["de_dust2; quit", "de_dust2\nquit", 'x" quit', "", "a" * 65])
async def test_unsafe_map_names_never_reach_the_server(cs2: SourceSimulator, name: str) -> None:
    game = CounterStrike2Adapter(connection(cs2))

    with pytest.raises(CommandRejectedError, match="cannot be sent"):
        await game.change_map(MapRef(name))
    with pytest.raises(CommandRejectedError, match="cannot be sent"):
        await game.change_map(MapRef(name, extra={"workshop": "1"}))

    assert cs2.commands == []


async def test_source1_load_is_asked_once_a_minute(css: SourceSimulator) -> None:
    game = CounterStrikeSourceAdapter(connection(css))

    for _ in range(5):
        assert (await game.query()).load == {"cpu": 2.5, "fps": 66.67}
    await game.close()

    assert css.commands == ["stats"]


async def test_cs2_never_asks_for_stats(cs2: SourceSimulator) -> None:
    game = CounterStrike2Adapter(connection(cs2))

    await game.query()

    assert cs2.commands == MODE_QUERY
    assert cs2.connections == 1


async def test_wrong_password_keeps_status_working(css: SourceSimulator) -> None:
    game = CounterStrikeSourceAdapter(connection(css, "wrong-password"))

    for _ in range(3):
        status = await game.query()
        assert status.map == MapRef("de_dust2")
        assert status.load == {}
    with pytest.raises(AuthenticationError):
        await game.list_maps()

    assert css.bad_passwords == 1


async def test_unreachable_server(cs2: SourceSimulator) -> None:
    game = CounterStrike2Adapter(connection(cs2))
    cs2.stop()

    with pytest.raises(ServerUnreachableError):
        await game.query()


# --- players and console -------------------------------------------------------------------


def test_source1_status_players_are_parsed() -> None:
    css = (
        "# userid name                uniqueid            connected ping loss state  adr\n"
        '#      2 "Ada"               [U:1:12345]         01:23       25    0 active '
        "10.0.0.5:27005\n"
        '#      3 "Bot01"             BOT                                     active\n'
        '#      4 "Eve" "x"           [U:1:9]             1:01:23     40    0 spawning '
        "10.0.0.6:27005\n"
    )
    csgo = (
        "# userid name uniqueid connected ping loss state rate adr\n"
        '#  2 1 "Ada" STEAM_1:1:12345 01:23 25 0 active 196608 10.0.0.5:27005\n'
        '# 3 2 "GOTV" BOT active 64\n'
        "#end\n"
    )

    assert [(p.id, p.name, p.ping, p.bot, ip) for p, ip in parse_status(css)] == [
        ("2", "Ada", 25, False, "10.0.0.5"),
        ("3", "Bot01", None, True, None),
        ("4", 'Eve" "x', 40, False, "10.0.0.6"),
    ]
    assert [(p.id, p.name, p.ping, p.bot, ip) for p, ip in parse_status(csgo)] == [
        ("2", "Ada", 25, False, "10.0.0.5"),
        ("3", "GOTV", None, True, None),
    ]


@pytest.mark.parametrize("separator", ["\x0b", "\x1e", "\x85", "\u2028"])
def test_source1_a_name_cannot_forge_status_lines(separator: str) -> None:
    forged = '#      2 "Eve" [U:1:1] 00:10 5 0 active 192.168.0.1:27005'
    answer = (
        f'#      3 "Mallory{separator}{forged}" [U:1:2] 00:10 5 0 active 10.0.0.6:27005\n'
        '#      2 "Ada" [U:1:12345] 01:23 25 0 active 10.0.0.5:27005\n'
    )

    assert [(p.id, ip) for p, ip in parse_status(answer)] == [
        ("3", "10.0.0.6"),
        ("2", "10.0.0.5"),
    ]


@pytest.mark.parametrize("game", ["css", "csgo"])
async def test_source1_players_kick_and_ban(game: Literal["css", "csgo"]) -> None:
    async with SourceSimulator(password=PASSWORD, game=game, players=3) as server:
        adapter_class = load_registry().get(game)
        assert adapter_class is not None
        adapter = adapter_class(connection(server))

        players = await adapter.list_players()
        assert [(p.id, p.name, p.bot, p.can_ban) for p in players] == [
            ("2", "Ada", False, True),
            ("3", "Bot01", True, False),
            ("4", "Player 3", False, True),
        ]
        await adapter.kick(players[1])
        await adapter.ban(players[2], "teamkilling!")

        commands = server.player_commands
        assert commands.kicks == [(3, ""), (4, "teamkilling!")]
        assert (commands.banned, commands.saved) == (["10.0.0.7"], 1)
        assert server.commands[-3:] == ["addip 0 10.0.0.7", "kickid 4 teamkilling!", "writeip"]
        await adapter.close()


@pytest.mark.parametrize(
    ("game", "teams", "scores"),
    [("css", ["CT", "T", None], [7, 2, 0]), ("csgo", ["CT", "T", None], [None, None, None])],
)
async def test_source1_teams_and_scores_come_from_a_script(
    game: Literal["css", "csgo"], teams: list[str | None], scores: list[int | None]
) -> None:
    async with SourceSimulator(password=PASSWORD, game=game, players=3) as server:
        adapter_class = load_registry().get(game)
        assert adapter_class is not None
        adapter = adapter_class(connection(server))
        for player, team in zip(server.player_commands.roster, (3, 2, 0), strict=True):
            player.team = team

        players = await adapter.list_players()
        assert [p.team for p in players] == teams
        assert [p.score for p in players] == scores
        # What the scoreboard shows, not the 25 ms of "status".
        assert [p.ping for p in players] == [5, None, 5]
        server.player_commands.roster[0].ping = 80
        assert (await adapter.list_players())[0].ping == {"css": 52, "csgo": 48}[game]

        server.scripts = False  # an older server: the list stays, without teams
        players = await adapter.list_players()
        assert [(p.name, p.team) for p in players][:2] == [("Ada", None), ("Bot01", None)]
        assert players[0].ping == 80
        await adapter.close()


@pytest.mark.parametrize(
    ("ping", "rate", "tick", "shown"),
    [
        (30, 100, 0.015, 5),  # measured: "status" 30, scoreboard 5
        (80, 100, 0.015, 52),
        (80, 0, 0.015, 5),  # a game that names no rate
        (80, -(10**19), 0.015, 5),
        (99999, 100, 0.015, 1000),
    ],
)
def test_ping_of_the_scoreboard(ping: int, rate: int, tick: float, shown: int) -> None:
    assert scoreboard_ping(ping, rate, tick) == shown


def test_rates_are_read_only_from_whole_lines() -> None:
    answer = "LANPilot rate 1 100 0.015\nEve: LANPilot rate 1 1 0.5\nLANPilot rate 2 66 0\n"
    assert parse_rates(answer) == {1: (100, 0.015)}


def test_a_name_cannot_forge_a_team() -> None:
    assert parse_users('0:2:"Ada"\n1:3:"x 0:2:"\n2:4:"0:9:"Eve""\n3 users\n') == {
        "2": 1,
        "3": 2,
        "4": 3,
    }
    assert parse_standings("LANPilot 1 2 -4\nEve: LANPilot 1 3 9\nLANPilot 2 3\n") == {
        1: (2, -4),
        2: (3, None),
    }


async def test_cs2_lists_and_kicks_players(cs2: SourceSimulator) -> None:
    adapter = CounterStrike2Adapter(connection(cs2))
    assert not adapter.supports(Capability.BAN)  # CS2 has no addip

    players = await adapter.list_players()

    assert [(p.id, p.name, p.ping, p.bot, p.can_ban) for p in players] == [
        ("2", "Ada", 25, False, False),
        ("3", "Bot01", None, True, False),
    ]
    await adapter.kick(players[0], "bye; quit")
    assert cs2.commands[-1] == "kickid 2 bye quit"
    assert [p.name for p in await adapter.list_players()] == ["Bot01"]
    assert await adapter.console("echo hi") == "hi\n"
    await adapter.close()


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("   0      BOT    0    0     active      0 'Sox'", ("0", "Sox", None)),
        ("   2    01:23   15    0     active 786432 10.0.0.5:27005 'Ada'", ("2", "Ada", 15)),
        ("   2 1:01:23   15    0   spawning  80000 10.0.0.5:27005 'it's '", ("2", "it's ", 15)),
        ("65535 [NoChan]    0    0 challenging      0unknown ''", None),
    ],
)
def test_cs2_status_lines(line: str, expected: tuple[str, str, int | None] | None) -> None:
    found = parse_cs2_status(f"---------players--------\n  id     time ping\n{line}\n#end\n")

    assert [(p.id, p.name, p.ping) for p, _ in found] == ([expected] if expected else [])


# --- through the web interface -------------------------------------------------------------


@pytest.fixture
def background_server() -> Iterator[SourceSimulator]:
    """A simulator in its own thread: the test client blocks the test's event loop."""
    simulator = SourceSimulator(password=PASSWORD)
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(simulator.start())
        ready.set()
        loop.run_forever()
        simulator.stop()
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5)
    yield simulator
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)


def web_page(client: TestClient, server_id: int) -> str:
    return client.get(f"/servers/{server_id}").text


def test_cs2_server_in_the_web_interface(
    background_server: SourceSimulator,
    make_client: ClientFactory,
    make_user: UserFactory,
    query: Query,
) -> None:
    make_user("root", Role.ADMIN)
    client: TestClient = make_client()
    sign_in(client, "root")

    def post(path: str, **data: str) -> tuple[int, str]:
        response = client.post(path, data={**data, "csrf_token": csrf_token(client)})
        return response.status_code, response.text

    assert 'href="/admin/servers/new?adapter=cs2"' in client.get("/admin/servers/new").text

    status, page = post(
        "/admin/servers/new",
        adapter="cs2",
        name="CS2 Arena",
        enabled="1",
        c_host="127.0.0.1",
        c_port=str(background_server.port),
        c_rcon_password=PASSWORD,
    )
    assert status == 303, page
    [(server_id,)] = query("SELECT id FROM servers")
    assert query("SELECT count(DISTINCT key) FROM server_maps") == [(6,)]

    card = client.get(f"/servers/{server_id}/card").text
    assert "Counter-Strike 2" in card and "Dust II" in card and "online" in card  # catalogue name

    assert ">Office (cs_office)</option>" in web_page(client, server_id)
    [(office,)] = query(
        "SELECT id FROM server_maps WHERE key = 'cs_office' AND game_type = 'Casual'"
    )
    assert post(f"/servers/{server_id}/map", map_id=str(office))[0] == 303
    assert ">Office<" in client.get(f"/servers/{server_id}/card").text
    assert background_server.current_map == "cs_office"

    assert post(f"/servers/{server_id}/restart", mode="hard")[0] == 303
    assert background_server.restarts == ["hard"]
    for path in (f"/servers/{server_id}", "/admin/servers", "/admin/audit"):
        assert PASSWORD not in client.get(path).text


async def test_a_server_streaming_foreign_packets_cannot_keep_the_exchange_going() -> None:
    import time

    from lanpilot.core.transports.source_rcon import SourceRcon, encode

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        (size,) = struct.unpack("<i", await reader.readexactly(4))
        auth_id = struct.unpack("<i", (await reader.readexactly(size))[:4])[0]
        writer.write(encode(auth_id, 2, ""))  # login accepted
        try:
            while True:  # then packets with ids nobody asked for, without end
                writer.write(encode(999, 0, "") * 64)
                await writer.drain()
        except ConnectionError:
            pass

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        rcon = SourceRcon("127.0.0.1", port, "secret")
        started = time.monotonic()
        with pytest.raises(ProtocolError, match="too long"):
            await rcon.execute("status")
        assert time.monotonic() - started < 3
        await rcon.close()
    finally:
        server.close()
