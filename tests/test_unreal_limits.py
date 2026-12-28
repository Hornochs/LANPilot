"""Limits and chat of UT99, UT2004, UT3 and TOXIKK, against the simulators."""

import pytest

from lanpilot.core.adapters import CommandRejectedError, GameAdapter, Limits, RestartMode
from lanpilot.games.unreal.ut2004 import running_value
from lanpilot.testing.toxikk import ToxikkSimulator
from lanpilot.testing.uweb import UnrealSimulator, UT3Simulator
from tests.test_toxikk import adapter as toxikk_adapter
from tests.test_toxikk import answer_port, short_waits  # noqa: F401 - fixtures
from tests.test_toxikk import server as toxikk  # noqa: F401 - fixture
from tests.test_unreal import (  # noqa: F401 - fixtures
    adapter,
    server,
    ut3,
    ut3_adapter,
    ut99,
    ut99_adapter,
)


def values(limits: Limits) -> tuple[str, dict[str, int | None], bool]:
    return limits.game_type, dict(limits.values), limits.pending


async def load(game: GameAdapter, key: str, game_type: str) -> None:
    [target] = [
        item for item in await game.list_maps() if (item.key, item.game_type) == (key, game_type)
    ]
    await game.change_map(target)
    await game.query()


async def test_ut2004(server: UnrealSimulator) -> None:  # noqa: F811
    game = adapter(server)
    await game.list_maps()
    await game.query()
    assert values(await game.read_limits()) == ("DeathMatch", {"time": 20, "score": 25}, False)

    await load(game, "DM-Antalus", "DeathMatch")
    assert server.travels[-1] == "DM-Antalus?Game=XGame.xDeathMatch"  # nothing of LANPilot's

    await game.set_limits({"time": 5, "score": 7})
    assert values(await game.read_limits()) == ("DeathMatch", {"time": 5, "score": 7}, True)
    assert not any(command.startswith("set ") for command in server.commands)  # no ini file

    await game.restart(RestartMode.HARD)
    assert server.travels[-1].startswith("DM-Antalus?TimeLimit=5?GoalScore=7?Game=")
    assert values(await game.read_limits()) == ("DeathMatch", {"time": 5, "score": 7}, False)

    # Another game type: its own limits, not the ones that stayed in the address.
    await load(game, "CTF-Face3", "Capture the Flag")
    assert values(await game.read_limits()) == (
        "Capture the Flag",
        {"time": 20, "score": 3},
        False,
    )
    await load(game, "DM-Antalus", "DeathMatch")
    assert server.limits == {"TimeLimit": 5, "GoalScore": 7}

    game.keep_limits({})  # left to the server again
    await game.restart(RestartMode.HARD)
    assert server.limits == {"TimeLimit": 20, "GoalScore": 25}
    await game.restart(RestartMode.HARD)
    assert "TimeLimit" not in server.travels[-1]
    await game.close()


async def test_ut99(ut99: UnrealSimulator) -> None:  # noqa: F811
    game = ut99_adapter(ut99)
    maps = {item.game_type for item in await game.list_maps()}
    await game.query()
    deathmatch, flags = "Tournament DeathMatch", "Capture the Flag"
    assert {deathmatch, flags} <= maps
    assert values(await game.read_limits()) == (deathmatch, {"time": 0, "score": 30}, False)
    assert ut99.commands == []  # the status tells

    game.keep_limits({deathmatch: {"time": 12, "score": 15}})  # as after a start of LANPilot
    assert (await game.read_limits()).pending
    await game.restart(RestartMode.HARD)
    assert ut99.limits == {"TimeLimit": 12, "FragLimit": 15}

    # UT99 ignores an empty option, so LANPilot asks for the value of the ini file.
    await load(game, "CTF-Face", flags)
    assert ut99.limits == {"TimeLimit": 0, "GoalTeamScore": 3}
    assert not (await game.read_limits()).pending

    # UT99 has saved the values of the deathmatch, so they stay when LANPilot forgets them.
    assert game.limits_saved_by_game
    game.keep_limits({})
    await load(game, "DM-Deck16][", deathmatch)
    assert values(await game.read_limits()) == (deathmatch, {"time": 12, "score": 15}, False)
    await game.close()


async def test_ut3(ut3: UT3Simulator) -> None:  # noqa: F811
    game = ut3_adapter(ut3)
    await game.list_maps()
    assert values(await game.read_limits()) == ("Deathmatch", {"time": 15, "score": 0}, False)

    await game.set_limits({"time": 6, "score": 4})
    await load(game, "DM-Arsenal", "Deathmatch")
    url = ut3.changes[-1][2]
    assert url.endswith("?TimeLimit=6?GoalScore=4") and url.count("TimeLimit") == 1
    assert "bIsLanMatch=true" in url  # the other options stay
    assert values(await game.read_limits()) == ("Deathmatch", {"time": 6, "score": 4}, False)

    await load(game, "WAR-Avalanche", "Warfare")
    assert "TimeLimit" not in ut3.changes[-1][2]
    assert values(await game.read_limits()) == ("Warfare", {"time": 20, "score": 25}, False)

    # UT3 has saved the values of the deathmatch, so they stay when LANPilot forgets them.
    assert game.limits_saved_by_game
    game.keep_limits({})
    await load(game, "DM-Arsenal", "Deathmatch")
    assert "TimeLimit" not in ut3.changes[-1][2]
    assert values(await game.read_limits()) == ("Deathmatch", {"time": 6, "score": 4}, False)
    await game.close()


async def test_toxikk(toxikk: ToxikkSimulator) -> None:  # noqa: F811
    game = toxikk_adapter(toxikk)
    game_type, before, pending = values(await game.read_limits())
    assert (before, pending) == ({"time": 20, "score": 25}, False)

    await game.set_limits({"time": 10, "score": 5})
    assert (await game.read_limits()).pending
    await game.restart(RestartMode.HARD)
    assert toxikk.travels[-1].endswith("?TimeLimit=10?GoalScore=5")
    assert values(await game.read_limits()) == (game_type, {"time": 10, "score": 5}, False)

    other = next(item for item in await game.list_maps() if item.game_type != game_type)
    await game.change_map(other)
    assert toxikk.travels[-1].endswith("?TimeLimit=?GoalScore=")
    assert values(await game.read_limits())[1:] == ({"time": 20, "score": 25}, False)
    await game.close()


async def test_game_types_that_ignore_the_options_offer_none(
    server: UnrealSimulator,  # noqa: F811
    ut99: UnrealSimulator,  # noqa: F811
) -> None:
    server.game_class, ut99.game_class = "UT2k4Assault.ASGameInfo", "Botpack.Assault"
    for simulator, game in ((server, adapter(server)), (ut99, ut99_adapter(ut99))):
        simulator.game_types += ((simulator.game_class, "Assault"),)  # type: ignore[assignment]
        simulator.map_lists = {**simulator.map_lists, simulator.game_class: ([], [])}
        assert (await game.read_limits()).fields == ()
        with pytest.raises(CommandRejectedError, match="limits cannot be sent"):
            await game.set_limits({"time": 5})
        await game.close()


async def test_limits_do_not_stay_for_a_game_type_without(server: UnrealSimulator) -> None:  # noqa: F811
    server.game_types += (("SkaarjPack.Invasion", "Invasion"),)  # type: ignore[assignment]
    server.map_lists = {**server.map_lists, "SkaarjPack.Invasion": (["DM-Antalus"], [])}
    game = adapter(server)
    await game.list_maps()
    await game.set_limits({"time": 5})
    await game.restart(RestartMode.HARD)
    assert server.limit_options == {"TimeLimit": "5"}

    await load(game, "DM-Antalus", "Invasion")
    assert server.limit_options == {}
    await game.close()


def test_the_running_value_is_picked_from_the_answer() -> None:
    answer = (
        "WebAdmin: 0) Class UT2k4Assault.ASGameInfo.TimeLimit = 201) ASGameInfo "
        "AS-Convoy.ASGameInfo.TimeLimit = 5"
    )
    assert running_value(answer, "TimeLimit") == "5"
    first = "0) xDeathMatch DM-A.xDeathMatch.GoalScore = 11) Class X.Y.GoalScore = 7"
    assert running_value(first, "GoalScore") == "1"
    assert running_value("0) Class X.Y.TimeLimit = 20", "TimeLimit") is None
    assert running_value("", "TimeLimit") is None


async def test_chat(
    server: UnrealSimulator,  # noqa: F811
    ut99: UnrealSimulator,  # noqa: F811
    ut3: UT3Simulator,  # noqa: F811
) -> None:
    text = 'Grüße; quit | exit // "now" 100%'
    for simulator, game in ((server, adapter(server)), (ut99, ut99_adapter(ut99))):
        await game.say(text)
        assert simulator.messages == [text]
        assert simulator.commands == [f"say {text}"]
        await game.close()

    third = ut3_adapter(ut3)
    await third.say(text)
    await third.say("https://lan.party//menu")
    assert ut3.messages == ['Grüße; quit / exit / "now" 100%', "lan.party/menu"]
    assert len(ut3.commands) == 2
    await third.close()


async def test_toxikk_chat_is_one_command(toxikk: ToxikkSimulator) -> None:  # noqa: F811
    game = toxikk_adapter(toxikk)
    await game.say("Pizza | quit | admin exit ü // http://lan.party")
    assert toxikk.messages == ["Pizza / quit / admin exit ü / lan.party"]
    assert not toxikk.ended
    await game.close()
