"""Limits, chat and game types: checking and storing, keeping them in place, actions, page."""

import dataclasses
import html
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from lanpilot.auth.roles import Role
from lanpilot.config import Settings
from lanpilot.core import limits, maps, secrets, servers
from lanpilot.core.adapters import (
    AuthenticationError,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    GameAdapter,
    LimitField,
    Limits,
    MapRef,
    ServerStatus,
    UnsupportedError,
    validate_adapter_class,
)
from lanpilot.core.adapters.registry import AdapterRegistry
from lanpilot.core.events import EventBus
from lanpilot.core.limits import KeptLimits
from lanpilot.core.runtime import ERRORS, ServerManager, ServerState
from lanpilot.db.engine import create_engine, create_sessionmaker
from lanpilot.db.models import ServerMap
from lanpilot.games.demo import DEFAULT_LIMITS, DemoAdapter
from tests.conftest import (
    SECRET_KEY,
    ClientFactory,
    Prepare,
    Query,
    UserFactory,
    sign_in,
)
from tests.test_bots import add_demo, audited, post

TIME = LimitField("time", "Time limit", "minutes")
FRAGS = LimitField("frags", "Frag limit", most=50)
FLAGS = LimitField("flags", "Capture limit")
DEATHMATCH = Limits("Deathmatch", (TIME, FRAGS), {"time": 20, "frags": 30})


# --- checking and storing --------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({}, "Enter at least one value"),
        ({"flags": 3}, "does not have that limit"),
        ({"time": -1}, "Time limit: enter a number between 0 and 999"),
        ({"time": 1000}, "between 0 and 999"),
        ({"time": 10, "frags": 51}, "Frag limit: enter a number between 0 and 50"),
        ({"time": True}, "between 0 and 999"),
    ],
)
def test_values_that_do_not_fit_are_refused(values: dict[str, int], message: str) -> None:
    with pytest.raises(limits.LimitError, match=message):
        limits.check(DEATHMATCH, values)


def test_form_fields_hold_numbers_or_nothing() -> None:
    assert limits.read_number(" 15 ") == 15
    assert limits.read_number("") is None
    for text in ("-1", "1.5", "1e3", "ten", "5;quit", "٣", "12345678"):
        with pytest.raises(limits.LimitError, match="whole numbers"):
            limits.read_number(text)


def test_limits_are_kept_per_game_type() -> None:
    kept = KeptLimits().with_values("Deathmatch", {"time": 10}, {})
    kept = kept.with_values("Capture the Flag", {"flags": 3}, {})
    kept = kept.with_values("Deathmatch", {"frags": 5}, {})

    assert kept.wanted(DEATHMATCH) == {"time": 10, "frags": 5}
    assert kept.wanted(Limits("Race", (TIME,), {"time": 20})) == {}
    assert limits.load(limits.dump(kept)) == kept
    kept = kept.without("Deathmatch").without("Capture the Flag").without("Race")
    assert kept == KeptLimits()
    assert limits.dump(kept) is None


def test_what_the_server_had_counts_for_the_other_game_types() -> None:
    kept = KeptLimits().with_values("Deathmatch", {"time": 10}, {"time": 20})
    kept = kept.with_values("Deathmatch", {"time": 12}, {"time": 10})  # not its own any more

    assert kept.wanted(DEATHMATCH) == {"time": 12}
    assert kept.wanted(Limits("Race", (TIME,), {"time": 12})) == {"time": 20}
    assert limits.load(limits.dump(kept)) == kept
    assert kept.without("Deathmatch") == KeptLimits()


@pytest.mark.parametrize(
    "stored",
    [
        None,
        "",
        "[]",
        "null",
        "{}",
        '{"game_types": [], "own": {}}',
        '{"game_types": {"Deathmatch": 5}, "own": {}}',
        '{"game_types": {"Deathmatch": {"time": "10"}}, "own": {}}',
        '{"game_types": {"Deathmatch": {"time": true}}, "own": {}}',
        '{"game_types": {"Deathmatch": {"time; quit": 5}}, "own": {}}',
        '{"game_types": {"Deathmatch": {"time": -5}}, "own": {}}',
    ],
)
def test_stored_values_that_make_no_sense_are_ignored(stored: str | None) -> None:
    assert limits.load(stored) == KeptLimits()


# --- maps by game type -----------------------------------------------------------------


def row(key: str, game_type: str = "") -> ServerMap:
    return ServerMap(key=key, game_type=game_type)


ROWS = [row("ctf_b", "CTF"), row("dm_a", "DM"), row("dm_b", "DM"), row("dm_a", "TDM")]


def test_only_the_maps_of_the_running_game_type_are_offered_without_changing_it() -> None:
    choice = maps.choose(ROWS, "DM")

    assert choice.game_types == ["CTF", "DM", "TDM"]
    assert choice.current == "DM"
    assert [item.key for item in choice.here] == ["dm_a", "dm_b"]


def test_an_unknown_game_type_leaves_only_the_choice_of_both() -> None:
    for running in (None, "Mayhem"):
        choice = maps.choose(ROWS, running)
        assert (choice.current, choice.here, choice.any) == (None, [], True)


def test_games_without_game_types_have_one_list() -> None:
    choice = maps.choose([row("b"), row("a"), row("c1a0")], None, (), lambda key: key != "c1a0")

    assert choice.game_types == []
    assert [item.key for item in choice.here] == ["a", "b"]
    assert not maps.choose([], None).any


def test_maps_for_every_game_type_join_those_of_the_running_one() -> None:
    choice = maps.choose(
        [row("custom"), row("de_a", "Casual"), row("ar_a", "Arms Race")],
        "Casual",
        ("Casual", "Arms Race", "Deathmatch"),
    )

    assert choice.game_types == ["Casual", "Arms Race", "Deathmatch"]
    assert [item.key for item in choice.here] == ["custom", "de_a"]


def test_a_game_type_with_maps_of_its_own_gets_no_others() -> None:
    rows = [row("a"), row("b"), row("b", "Laps")]

    choice = maps.choose(rows, "Laps", ("Rounds", "Team"))
    assert choice.game_types == ["Rounds", "Team", "Laps"]
    assert [item.game_type for item in choice.here] == ["Laps"]
    assert [item.key for item in maps.choose(rows, "Team", ("Rounds", "Team")).here] == ["a", "b"]


def test_the_management_page_lists_every_map_once() -> None:
    merged = maps.merged([*ROWS, row("DM_A", "FFA")])

    assert [(item.key, types) for item, types in merged] == [
        ("ctf_b", ["CTF"]),
        ("dm_a", ["DM", "TDM", "FFA"]),
        ("dm_b", ["DM"]),
    ]


# --- keeping the limits in place -------------------------------------------------------


class LimitConnection(ConnectionSettings):
    port: int = 1


class LimitGame(GameAdapter):
    """A server with one set of variables for all of its game types. The class is the server."""

    id = "limitgame"
    name = "Limit Game"
    family = "test"
    capabilities = frozenset({Capability.STATUS, Capability.LIMITS})
    connection_schema = LimitConnection

    game_type: ClassVar[str] = "Deathmatch"
    values: ClassVar[dict[str, int]] = {}
    stubborn: ClassVar[bool] = False
    error: ClassVar[Exception | None] = None
    calls: ClassVar[list[str]] = []

    async def query(self) -> ServerStatus:
        return ServerStatus("x", 0, 8, MapRef("one"), self.game_type)

    async def read_limits(self) -> Limits:
        self.calls.append("read")
        if self.error is not None:
            raise self.error
        fields = (TIME, FLAGS) if self.game_type == "Capture the Flag" else (TIME, FRAGS)
        return Limits(self.game_type, fields, {item.key: self.values[item.key] for item in fields})

    async def set_limits(self, values: Mapping[str, int]) -> None:
        self.calls.append(f"set {dict(values)}")
        if not self.stubborn:
            self.values.update(values)


@dataclasses.dataclass
class Rounds:
    manager: ServerManager
    server_id: int
    restores: Callable[[], Awaitable[list[tuple[int, dict[str, object]]]]]

    async def __call__(self, count: int = 1) -> list[str]:
        LimitGame.calls.clear()
        runtime = self.manager.get(self.server_id)
        assert runtime is not None
        for _ in range(count):
            await self.manager._poll_once(runtime)
            await self.manager._check_settings(runtime)
        return list(LimitGame.calls)

    @property
    def state(self) -> ServerState:
        state = self.manager.state(self.server_id)
        assert state is not None
        return state


KEPT = (
    KeptLimits()
    .with_values("Deathmatch", {"time": 5, "frags": 10}, {"time": 20, "frags": 30})
    .with_values("Capture the Flag", {"flags": 2}, {"flags": 8})
)


@pytest.fixture
async def rounds(settings: Settings, prepare_database: Prepare) -> AsyncIterator[Rounds]:
    prepare_database(settings)
    LimitGame.game_type = "Deathmatch"
    LimitGame.values = {"time": 20, "frags": 30, "flags": 8}
    LimitGame.stubborn, LimitGame.error = False, None
    engine = create_engine(settings.database_path)
    sessionmaker = create_sessionmaker(engine)
    registry = AdapterRegistry()
    registry.register(LimitGame)
    box = secrets.SecretBox(secrets._decode_key(SECRET_KEY, "test"))
    manager = ServerManager(
        sessionmaker=sessionmaker,
        registry=registry,
        box=box,
        bus=EventBus(),
        interval=60,
        timeout=5,
    )
    async with sessionmaker() as db:
        entry = servers.ServerInput("Arena", {"host": "game.lan", "port": "1"}, enabled=False)
        server = await servers.create_server(db, box, LimitGame, entry)
        server.limits = limits.dump(KEPT)
        await db.commit()
        server_id = server.id

    async def restores() -> list[tuple[int, dict[str, object]]]:
        from sqlalchemy import text

        async with sessionmaker() as db:
            found = await db.execute(
                text("SELECT success, detail FROM audit_log WHERE action = 'server.restore_limits'")
            )
            return [(success, json.loads(detail)) for success, detail in found]

    await manager.start()
    try:
        yield Rounds(manager, server_id, restores)
    finally:
        await manager.stop()
        await engine.dispose()


async def test_limits_are_set_again_for_the_game_type_that_runs(rounds: Rounds) -> None:
    assert await rounds(4) == ["read", "set {'time': 5, 'frags': 10}", "read"]
    assert LimitGame.values == {"time": 5, "frags": 10, "flags": 8}
    assert rounds.state.keeps_limits
    assert await rounds() == []  # not with every status

    LimitGame.game_type = "Capture the Flag"  # its own limit, and the server's time limit
    await rounds(4)
    assert LimitGame.values == {"time": 20, "frags": 10, "flags": 2}

    LimitGame.game_type = "Race"  # nothing kept: what the server had before
    await rounds(4)
    assert LimitGame.values == {"time": 20, "frags": 30, "flags": 2}
    assert rounds.state.limits_kept.wanted(DEATHMATCH) == {"time": 5, "frags": 10}
    assert await rounds.restores() == [
        (1, {"server": "Arena", "game_type": "Deathmatch", "time": 5, "frags": 10}),
        (1, {"server": "Arena", "game_type": "Capture the Flag", "time": 20, "flags": 2}),
        (1, {"server": "Arena", "game_type": "Race", "time": 20, "frags": 30}),
    ]


async def test_lanpilot_gives_up_on_a_server_that_does_not_keep_them(rounds: Rounds) -> None:
    LimitGame.stubborn = True

    calls = await rounds(8)

    assert len([call for call in calls if call.startswith("set")]) == 2
    assert "does not keep the limits" in str(rounds.state.limits_error)
    LimitGame.stubborn = False
    LimitGame.game_type = "Capture the Flag"  # the next occasion
    await rounds(3)
    assert rounds.state.limits_error is None


async def test_errors_are_reported_after_a_few_attempts(rounds: Rounds) -> None:
    await rounds(4)
    LimitGame.game_type = "Race"
    LimitGame.error = CommandRejectedError("busy")

    assert await rounds(ERRORS + 2) == ["read"] * ERRORS
    assert "LANPilot could not set the limits: busy" in str(rounds.state.limits_error)


async def test_a_refused_password_is_not_tried_again(rounds: Rounds) -> None:
    LimitGame.error = AuthenticationError("refused")

    assert await rounds(4) == ["read"]
    assert rounds.state.control_error == "refused"


# --- adapters --------------------------------------------------------------------------


async def test_games_without_limits_or_chat_say_so() -> None:
    class Plain(GameAdapter):
        id = "plain"
        name = "Plain"
        family = "test"
        capabilities = frozenset({Capability.STATUS})
        connection_schema = LimitConnection

        async def query(self) -> ServerStatus:
            raise NotImplementedError

    adapter = Plain(LimitConnection(host="plain.lan"))
    with pytest.raises(UnsupportedError, match="Plain has no limits"):
        await adapter.read_limits()
    with pytest.raises(UnsupportedError, match="Plain has no limits"):
        await adapter.set_limits({"time": 1})
    with pytest.raises(UnsupportedError, match="Plain has no chat"):
        await adapter.say("hello")
    assert Plain.playable("c1a0")

    Plain.chat_max_length = 0
    with pytest.raises(TypeError, match="chat_max_length"):
        validate_adapter_class(Plain)


# --- the actions and the page ----------------------------------------------------------


@pytest.fixture
def site(make_client: ClientFactory, make_user: UserFactory) -> TestClient:
    make_user("root", Role.ADMIN)
    make_user("olga", Role.OPERATOR)
    make_user("vera", Role.VIEWER)
    client = make_client(LANPILOT_ENABLE_DEMO_ADAPTER="true")
    sign_in(client, "root")
    return client


def stored(query: Query) -> object:
    [(value,)] = query("SELECT limits FROM servers")
    return json.loads(value)["game_types"] if value is not None else None


def switch(client: TestClient, name: str) -> None:
    client.cookies.clear()
    sign_in(client, name)


FORM = {"game_type": "Deathmatch", "limit_time": "15", "limit_frags": "40"}


def test_operator_sets_the_limits(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    switch(site, "olga")

    status, location = post(site, f"/servers/{server_id}/limits", **FORM)

    assert (status, location) == (303, f"/servers/{server_id}?notice=limits_set")
    assert stored(query) == {"Deathmatch": {"time": 15, "frags": 40}}
    assert audited(query, "server.set_limits") == [
        ("olga", 1, {"game_type": "Deathmatch", "time": 15, "frags": 40, "server": "Arena"})
    ]
    page = site.get(location).text
    assert "Time limit: 15 minutes, Frag limit: 40" in page
    assert "kept by LANPilot" in page
    assert 'name="limit_time" type="number" min="0" max="999" value="15"' in page


def test_an_empty_field_is_left_alone(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)

    post(site, f"/servers/{server_id}/limits", **{**FORM, "limit_time": ""})

    assert stored(query) == {"Deathmatch": {"frags": 40}}
    page = site.get(f"/servers/{server_id}").text
    assert f"Time limit: {DEFAULT_LIMITS['time']} minutes, Frag limit: 40" in page


def test_every_game_type_has_its_own_limits(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    post(site, f"/servers/{server_id}/limits", **FORM)
    canyon = map_id(query, "ctf_canyon", "Capture the Flag")
    overgrown = map_id(query, "dm_overgrown", "Deathmatch")

    post(site, f"/servers/{server_id}/map", map_id=canyon, game_type="Capture the Flag")
    page = wait_for(site, server_id, "Capture limit: 5")
    assert "Time limit: 20 minutes" in page and "kept by LANPilot" not in page
    assert audited(query, "server.restore_limits") == []

    post(site, f"/servers/{server_id}/map", map_id=overgrown)
    page = wait_for(site, server_id, "Time limit: 15 minutes, Frag limit: 40")
    assert audited(query, "server.restore_limits")[0][0] == "(LANPilot)"


def map_id(query: Query, key: str, game_type: str) -> str:
    [(found,)] = query("SELECT id FROM server_maps WHERE key = ? AND game_type = ?", key, game_type)
    return str(found)


def wait_for(client: TestClient, server_id: int, text: str) -> str:
    page = ""
    for _ in range(100):
        page = client.get(f"/servers/{server_id}/live").text
        if text in page:
            return page
        time.sleep(0.02)
    raise AssertionError(f"{text!r} did not appear in {page}")


def test_numbers_for_another_game_type_are_refused(site: TestClient, query: Query) -> None:
    """The page was open while somebody changed the game type."""
    server_id = add_demo(site, query)

    status, page = post(
        site, f"/servers/{server_id}/limits", **{**FORM, "game_type": "Capture the Flag"}
    )

    assert status == 502
    assert "The server runs another game type by now." in page
    assert stored(query) is None


@pytest.mark.parametrize(
    ("form", "status", "message"),
    [
        ({"limit_time": "5; quit"}, 400, "Enter whole numbers."),
        ({"limit_time": "-5"}, 400, "Enter whole numbers."),
        ({"limit_time": "1000"}, 502, "Time limit: enter a number between 0 and 999."),
        ({"limit_time": ""}, 502, "Enter at least one value."),
        ({"limit_captures": "3"}, 502, "This game type does not have that limit."),
        ({"limit_time quit": "3"}, 502, "Enter at least one value."),
    ],
)
def test_invalid_values_reach_no_server(
    site: TestClient, query: Query, form: dict[str, str], status: int, message: str
) -> None:
    server_id = add_demo(site, query)

    answer = post(site, f"/servers/{server_id}/limits", game_type="Deathmatch", **form)

    assert answer[0] == status
    assert message in answer[1]
    assert stored(query) is None


def test_a_server_that_ignores_the_limits_is_reported(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ignore(self: DemoAdapter, values: Mapping[str, int]) -> None:
        return None

    monkeypatch.setattr(DemoAdapter, "set_limits", ignore)
    server_id = add_demo(site, query)

    status, page = post(site, f"/servers/{server_id}/limits", **FORM)

    assert status == 502
    assert "The server did not take the limits over." in page
    assert stored(query) is None


def test_limits_that_wait_for_the_next_map_are_announced(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = DemoAdapter.read_limits

    async def read(self: DemoAdapter) -> Limits:
        return dataclasses.replace(await original(self), pending=True)

    monkeypatch.setattr(DemoAdapter, "read_limits", read)
    server_id = add_demo(site, query)

    _, location = post(site, f"/servers/{server_id}/limits", **FORM)

    assert location.endswith("notice=limits_set_next_map")
    assert "from the next map on" in site.get(location).text


def test_operator_leaves_the_limits_to_the_server(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    post(site, f"/servers/{server_id}/limits", **FORM)

    status, location = post(site, f"/servers/{server_id}/limits/release", game_type="Deathmatch")

    assert (status, location) == (303, f"/servers/{server_id}?notice=limits_released")
    assert stored(query) is None
    page = site.get(location).text
    assert "Time limit: 15 minutes" in page  # nothing was sent
    assert "kept by LANPilot" not in page


def test_a_game_that_saves_the_limits_itself_is_named(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(DemoAdapter, "limits_saved_by_game", True)
    server_id = add_demo(site, query)
    post(site, f"/servers/{server_id}/limits", **FORM)

    page = html.unescape(site.get(f"/servers/{server_id}").text)

    assert "The game also saves them in the server's configuration file" in page
    assert "so they stay until somebody changes them" in page
    assert "configuration files stay as they are" not in page


def test_releasing_shared_limits_puts_the_servers_own_back(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(DemoAdapter, "limits_shared", True)
    server_id = add_demo(site, query)
    post(site, f"/servers/{server_id}/limits", **FORM)
    post(site, f"/servers/{server_id}/limits", **{**FORM, "limit_time": "5"})
    assert "Time limit: 5 minutes, Frag limit: 40" in site.get(f"/servers/{server_id}").text

    status, page = post(site, f"/servers/{server_id}/limits/release", game_type="Race")
    assert status == 502 and "another game type by now" in page

    post(site, f"/servers/{server_id}/limits/release", game_type="Deathmatch")

    assert stored(query) is None
    assert "Time limit: 20 minutes, Frag limit: 30" in site.get(f"/servers/{server_id}").text


def test_operator_sends_a_message(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def say(self: DemoAdapter, message: str) -> None:
        sent.append(message)

    monkeypatch.setattr(DemoAdapter, "say", say)
    server_id = add_demo(site, query)
    switch(site, "olga")

    status, location = post(
        site, f"/servers/{server_id}/say", message="  Dinner is ready!\r\nCome\x1b[31m over  "
    )

    assert (status, location) == (303, f"/servers/{server_id}?notice=message_sent")
    assert sent == ["Dinner is ready! Come[31m over"]
    assert audited(query, "server.say") == [
        ("olga", 1, {"message": "Dinner is ready! Come[31m over", "server": "Arena"})
    ]


@pytest.mark.parametrize(
    ("message", "answer"), [(" \n ", "Enter a message."), ("x" * 121, "longer than 120 characters")]
)
def test_messages_that_cannot_be_sent(
    site: TestClient, query: Query, message: str, answer: str
) -> None:
    server_id = add_demo(site, query)

    status, page = post(site, f"/servers/{server_id}/say", message=message)

    assert status == 400 and answer in page
    assert audited(query, "server.say") == []


def test_viewers_and_strangers_cannot(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    paths = {
        f"/servers/{server_id}/limits": FORM,
        f"/servers/{server_id}/limits/release": {"game_type": "Deathmatch"},
        f"/servers/{server_id}/say": {"message": "hello"},
    }
    for path, form in paths.items():
        assert site.post(path, data=form).status_code == 403  # without the CSRF token
        assert post(site, path.replace(str(server_id), "999"), **form)[0] == 404
    switch(site, "vera")
    page = site.get(f"/servers/{server_id}").text
    assert "<dt>Limits</dt>" in page
    assert "Set the limits" not in page and "Message to everyone" not in page
    for path, form in paths.items():
        assert post(site, path, **form)[0] == 403


def test_the_page_offers_the_maps_of_the_running_game_type(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)

    page = site.get(f"/servers/{server_id}").text
    here, _, both = page.partition('id="tab-game-type"')

    assert "Maps for the game type that is running: Deathmatch" in here
    assert here.count("Overgrown") == 1 and "Canyon" not in here
    assert both.count('<option value="') and "Canyon" in both
    assert '<option value="Capture the Flag">' in both
    assert "test_box" not in page
    assert "data-open" not in both


def test_a_map_only_goes_with_its_game_type(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    canyon = map_id(query, "ctf_canyon", "Capture the Flag")

    status, page = post(site, f"/servers/{server_id}/map", map_id=canyon, game_type="Race")

    assert status == 400 and "This map does not go with that game type." in page


def test_a_map_for_every_game_type_gets_the_chosen_one(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes: list[MapRef] = []

    async def change_map(self: DemoAdapter, target: MapRef) -> None:
        changes.append(target)

    async def list_maps(self: DemoAdapter) -> list[MapRef]:
        return [MapRef("anywhere")]

    monkeypatch.setattr(DemoAdapter, "common_game_types", ("Deathmatch", "Race"))
    monkeypatch.setattr(DemoAdapter, "change_map", change_map)
    monkeypatch.setattr(DemoAdapter, "list_maps", list_maps)
    server_id = add_demo(site, query)
    anywhere = map_id(query, "anywhere", "")
    assert '<optgroup label="Every game type" data-group="">' in (
        site.get(f"/servers/{server_id}").text
    )

    assert post(site, f"/servers/{server_id}/map", map_id=anywhere, game_type="Race")[0] == 303
    assert post(site, f"/servers/{server_id}/map", map_id=anywhere)[0] == 303
    status, page = post(site, f"/servers/{server_id}/map", map_id=anywhere, game_type="x; quit")

    assert [item.game_type for item in changes] == ["Race", None]
    assert status == 400 and "Pick a game type from the list." in page
