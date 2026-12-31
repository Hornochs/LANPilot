"""The GoldSrc and Source games beyond Counter-Strike, against the simulators.

The engine code is tested with Counter-Strike (test_goldsrc.py, test_source.py); this file
checks what each further game sets: its id, its round restart, its images and its LAN scan.
"""

from ipaddress import IPv4Network
from typing import Literal

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    Capability,
    DiscoveredServer,
    MapRef,
    RestartMode,
    UnsupportedError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.games.valve import common
from lanpilot.games.valve.goldsrc import GoldSrcConnection, GoldSrcEngine
from lanpilot.games.valve.goldsrcmods import (
    ActionHalfLifeAdapter,
    BaseDefenseAdapter,
    BrainBreadAdapter,
    DeathmatchClassicAdapter,
    NaturalSelectionAdapter,
    RicochetAdapter,
    SvenCoopAdapter,
    TheSpecialistsAdapter,
    VampireSlayerAdapter,
)
from lanpilot.games.valve.halflife import (
    ConditionZeroAdapter,
    DayOfDefeatAdapter,
    HalfLifeDeathmatchAdapter,
    OpposingForceAdapter,
    TeamFortressClassicAdapter,
)
from lanpilot.games.valve.source import SourceAdapter, SourceConnection
from lanpilot.games.valve.sourcegames import (
    BlackMesaAdapter,
    DayOfDefeatSourceAdapter,
    HalfLife2DeathmatchAdapter,
    HalfLifeDeathmatchSourceAdapter,
    TeamFortress2Adapter,
)
from lanpilot.testing.contract import check_adapter
from lanpilot.testing.goldsrc import GoldSrcSimulator
from lanpilot.testing.source import SourceSimulator

PASSWORD = "rcon-s3cret"
LOCAL = [IPv4Network("127.0.0.1/32")]

# Adapter, game folder, game name, app id and round restart, as the real servers reported
# them (docs/games/valve.md).
GOLDSRC_GAMES = [
    (HalfLifeDeathmatchAdapter, "valve", "Half-Life", 70, None),
    (TeamFortressClassicAdapter, "tfc", "Team Fortress Classic", 20, None),
    (DayOfDefeatAdapter, "dod", "Day of Defeat", 30, "mp_clan_restartround 1"),
    (OpposingForceAdapter, "gearbox", "Opposing Force", 50, None),
    (ConditionZeroAdapter, "czero", "Condition Zero", 80, "sv_restart 1"),
    (RicochetAdapter, "ricochet", "Ricochet", 60, None),
    (DeathmatchClassicAdapter, "dmc", "DMC", 40, None),
    (SvenCoopAdapter, "svencoop", "Sven Co-op 5.26", 0, None),
    (NaturalSelectionAdapter, "ns", "NS v3.2.0", 70, None),
    (TheSpecialistsAdapter, "ts", "The Specialists (DM)", 70, None),
    (ActionHalfLifeAdapter, "action", "Action Teamplay w/o rounds", 70, None),
    (BrainBreadAdapter, "brainbread", "BrainBread", 70, None),
    (BaseDefenseAdapter, "bdef", "Base Defense", 0, None),
    (VampireSlayerAdapter, "vs", "Vampire Slayer", 70, None),
]


ENGINES: dict[str, Literal["rehlds", "svencoop"]] = {"action": "rehlds", "svencoop": "svencoop"}


def goldsrc_simulator(folder: str, game: str, app_id: int) -> GoldSrcSimulator:
    return GoldSrcSimulator(
        password=PASSWORD,
        folder=folder,
        game=game,
        app_id=app_id,
        hostname=f"{game} server",
        engine=ENGINES.get(folder, "hlds"),
    )


def goldsrc_adapter(cls: type[GoldSrcEngine], server: GoldSrcSimulator) -> GoldSrcEngine:
    return cls(
        GoldSrcConnection(host="127.0.0.1", port=server.port, rcon_password=SecretStr(PASSWORD))
    )


@pytest.mark.parametrize(("cls", "folder", "game", "app_id", "soft"), GOLDSRC_GAMES)
async def test_goldsrc_game_fulfils_the_contract(
    cls: type[GoldSrcEngine], folder: str, game: str, app_id: int, soft: str | None
) -> None:
    async with goldsrc_simulator(folder, game, app_id) as server:
        await check_adapter(goldsrc_adapter(cls, server))


@pytest.mark.parametrize(("cls", "folder", "game", "app_id", "soft"), GOLDSRC_GAMES)
def test_goldsrc_game_is_registered(
    cls: type[GoldSrcEngine], folder: str, game: str, app_id: int, soft: str | None
) -> None:
    assert load_registry().get(cls.id) is cls
    assert (Capability.RESTART_SOFT in cls.capabilities) == (soft is not None)
    assert cls.soft_restart_command == soft


@pytest.mark.parametrize(("cls", "folder", "game", "app_id", "soft"), GOLDSRC_GAMES)
async def test_goldsrc_restarts(
    cls: type[GoldSrcEngine], folder: str, game: str, app_id: int, soft: str | None
) -> None:
    async with goldsrc_simulator(folder, game, app_id) as server:
        adapter = goldsrc_adapter(cls, server)
        await adapter.restart(RestartMode.HARD)
        if soft is None:
            with pytest.raises(UnsupportedError):
                await adapter.restart(RestartMode.SOFT)
        else:
            await adapter.restart(RestartMode.SOFT)
    assert server.restarts == ["hard"] if soft is None else ["hard", "soft"]
    assert server.commands[-1] == ("restart" if soft is None else soft)


async def test_goldsrc_games_are_told_apart_by_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    servers = [
        goldsrc_simulator(folder, game, app_id) for _, folder, game, app_id, _ in GOLDSRC_GAMES
    ]
    for server in servers:
        await server.start()
    try:
        monkeypatch.setattr(common, "QUERY_PORTS", tuple(server.port for server in servers))
        found = {cls.id: await cls.discover(LOCAL, 0.2) for cls, *_ in GOLDSRC_GAMES}
    finally:
        for server in servers:
            server.stop()
    assert found == {
        cls.id: [DiscoveredServer(cls.id, "127.0.0.1", server.port, name=f"{game} server")]
        for (cls, _, game, _, _), server in zip(GOLDSRC_GAMES, servers, strict=True)
    }


def test_image_sources_name_each_game() -> None:
    lookups = {cls.id: dict(cls.image_lookup) for cls, *_ in GOLDSRC_GAMES}
    assert lookups == {
        "hldm": {"gametracker": "hl", "gamebanana": "34"},
        "tfc": {"gametracker": "tfc", "gamebanana": "284"},
        "dod": {"gametracker": "dod", "gamebanana": "11"},
        "opfor": {"gametracker": "hl", "gamebanana": "262"},
        "czero": {"gametracker": "czero", "gamebanana": "7"},
        "ricochet": {"gametracker": "hl", "gamebanana": "270"},
        "dmc": {"gametracker": "hl", "gamebanana": "558"},
        "svencoop": {"gametracker": "hl", "gamebanana": "54"},
        "ns": {"gametracker": "hl", "gamebanana": "152"},
        "ts": {"gametracker": "hl", "gamebanana": "62"},
        "ahl": {"gametracker": "hl", "gamebanana": "1218"},
        "brainbread": {"gametracker": "hl", "gamebanana": "39"},
        "bdef": {"gametracker": "hl", "gamebanana": "6368"},
        "vs": {"gametracker": "hl", "gamebanana": "5345"},
    }


async def test_a_new_order_on_sven_coop_counts_for_the_next_map() -> None:
    async with goldsrc_simulator("svencoop", "Sven Co-op 5.26", 0) as server:
        adapter = goldsrc_adapter(SvenCoopAdapter, server)
        maps = [MapRef(name) for name in ("cs_italy", "de_nuke", "cs_office")]

        await adapter.set_rotation(maps, 1)

        played = []
        for _ in range(4):
            server.end_match()
            played.append(server.current_map)
        assert played == ["de_nuke", "cs_office", "cs_italy", "de_nuke"]


async def test_a_new_order_on_brainbread_counts_one_map_later() -> None:
    async with goldsrc_simulator("brainbread", "BrainBread", 70) as server:
        picked = server.picked

        await goldsrc_adapter(BrainBreadAdapter, server).set_rotation([MapRef("cs_italy")])

        server.end_match()
        assert server.current_map == picked
        server.end_match()
        assert server.current_map == "cs_italy"


async def test_rehlds_shows_the_map_cycle_file() -> None:
    async with goldsrc_simulator("cstrike", "Counter-Strike", 10) as server:
        server.engine = "rehlds"
        server.files["mapcycle.txt"] = "// Friday\nde_nuke\nde_dust2\n"

        found = await goldsrc_adapter(RicochetAdapter, server).read_rotation()

        assert [item.key for item in found.maps] == ["de_nuke", "de_dust2"]
        assert found.source.startswith("// Friday\n")
        assert server.match.values["motdfile"] == "motd.txt"
        assert server.files["motd.txt"] == "Welcome!\n"


# --- Source --------------------------------------------------------------------------------

# Adapter and what its server answers to the status query (docs/games/valve.md).
SOURCE_GAMES = [
    (DayOfDefeatSourceAdapter, ("dod", "Day of Defeat", 300, "11003710")),
    (HalfLife2DeathmatchAdapter, ("hl2mp", "Half-Life 2 Deathmatch", 320, "10889068")),
    (TeamFortress2Adapter, ("tf", "Team Fortress", 440, "11138802")),
    (
        HalfLifeDeathmatchSourceAdapter,
        ("hl1mp", "Half-Life Deathmatch: Source", 360, "11345314"),
    ),
    (BlackMesaAdapter, ("bms", "Black Mesa", 0, "100002")),
]


def source_simulator(identity: tuple[str, str, int, str]) -> SourceSimulator:
    return SourceSimulator(
        password=PASSWORD, game="css", identity=identity, hostname=f"{identity[1]} server"
    )


def source_adapter(cls: type[SourceAdapter], server: SourceSimulator) -> SourceAdapter:
    connection = SourceConnection(
        host="127.0.0.1", port=server.port, rcon_password=SecretStr(PASSWORD)
    )
    return cls(connection)


@pytest.mark.parametrize(("cls", "identity"), SOURCE_GAMES)
async def test_source_game_fulfils_the_contract(
    cls: type[SourceAdapter], identity: tuple[str, str, int, str]
) -> None:
    async with source_simulator(identity) as server:
        adapter = source_adapter(cls, server)
        try:
            await check_adapter(adapter)
        finally:
            await adapter.close()


@pytest.mark.parametrize(("cls", "identity"), SOURCE_GAMES)
async def test_source_game_restarts_the_match_and_reloads_the_level(
    cls: type[SourceAdapter], identity: tuple[str, str, int, str]
) -> None:
    assert load_registry().get(cls.id) is cls
    async with source_simulator(identity) as server:
        adapter = source_adapter(cls, server)
        soft = cls.soft_restart_command is not None
        assert soft == (Capability.RESTART_SOFT in cls.capabilities)
        assert soft == (cls.id not in ("hldms", "blackmesa"))
        try:
            if soft:
                await adapter.restart(RestartMode.SOFT)
            await adapter.restart(RestartMode.HARD)
        finally:
            await adapter.close()
    expected = ["mp_restartgame 1"] if soft else []
    assert server.commands == [*expected, f"changelevel {server.maps[0]}"]


async def test_source_games_are_told_apart_by_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    servers = [source_simulator(identity) for _, identity in SOURCE_GAMES]
    for server in servers:
        await server.start()
    try:
        monkeypatch.setattr(common, "QUERY_PORTS", tuple(server.port for server in servers))
        found = {cls.id: await cls.discover(LOCAL, 0.2) for cls, _ in SOURCE_GAMES}
    finally:
        for server in servers:
            server.stop()
    assert found == {
        cls.id: [DiscoveredServer(cls.id, "127.0.0.1", server.port, name=f"{identity[1]} server")]
        for (cls, identity), server in zip(SOURCE_GAMES, servers, strict=True)
    }


def test_source_image_sources_name_each_game() -> None:
    lookups = {cls.id: dict(cls.image_lookup) for cls, _ in SOURCE_GAMES}
    assert lookups == {
        "dods": {"gametracker": "dods", "gamebanana": "10"},
        "hl2dm": {"gametracker": "hl2dm", "gamebanana": "5"},
        "tf2": {"gametracker": "tf2", "gamebanana": "297"},
        "hldms": {"gametracker": "hl", "gamebanana": "1378"},
        "blackmesa": {"gamebanana": "12"},
    }
