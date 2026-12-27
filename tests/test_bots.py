"""Bots: checking and storing the settings, keeping them in place, the action and the page."""

import dataclasses
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from lanpilot.auth.roles import Role
from lanpilot.config import Settings
from lanpilot.core import bots, secrets, servers
from lanpilot.core.adapters import (
    AuthenticationError,
    BotMode,
    BotOptions,
    BotSettings,
    Capability,
    CommandRejectedError,
    ConnectionSettings,
    GameAdapter,
    MapRef,
    ServerStatus,
    ServerUnreachableError,
    UnsupportedError,
)
from lanpilot.core.adapters.registry import AdapterRegistry
from lanpilot.core.events import EventBus
from lanpilot.core.runtime import BOT_ERRORS, ServerManager, ServerState
from lanpilot.db.engine import create_engine, create_sessionmaker
from lanpilot.games.demo import DEFAULT_BOTS, DemoAdapter
from tests.conftest import (
    SECRET_KEY,
    ClientFactory,
    Prepare,
    Query,
    UserFactory,
    csrf_token,
    sign_in,
)

OPTIONS = BotOptions(
    modes=(BotMode.FILL, BotMode.FIXED), levels={"easy": "Easy", "hard": "Hard"}, max_count=8
)
WANTED = BotSettings(5, BotMode.FILL, "hard")
OF_THE_MAP = BotSettings(2, BotMode.FIXED, "easy")


# --- checking and storing --------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "max_players", "message"),
    [
        (BotSettings(3, None, "easy"), 0, "way of counting"),
        (BotSettings(3, BotMode.FILL, "nightmare"), 0, "Pick a difficulty"),
        (BotSettings(3, BotMode.FILL, None), 0, "Pick a difficulty"),
        (BotSettings(-1, BotMode.FILL, "easy"), 0, "between 0 and 8"),
        (BotSettings(9, BotMode.FILL, "easy"), 0, "between 0 and 8"),
        (BotSettings(9, BotMode.FILL, "easy"), 32, "between 0 and 8"),
        (BotSettings(7, BotMode.FILL, "easy"), 6, "between 0 and 6"),
    ],
)
def test_settings_that_do_not_fit_are_refused(
    settings: BotSettings, max_players: int, message: str
) -> None:
    with pytest.raises(bots.BotSettingsError, match=message):
        bots.check(OPTIONS, settings, max_players)


def test_settings_are_stored_and_read_back() -> None:
    assert bots.load(bots.dump(WANTED), OPTIONS) == WANTED
    assert bots.load(None, OPTIONS) is None
    assert bots.load(bots.dump(WANTED), None) is None  # the adapter has no bots any more


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "[]",
        "null",
        "{}",
        '{"count": "5", "mode": "fill", "level": "hard"}',
        '{"count": true, "mode": "fill", "level": "hard"}',
        '{"count": 99, "mode": "fill", "level": "hard"}',
        '{"count": 5, "mode": "swarm", "level": "hard"}',
        '{"count": 5, "mode": "fill", "level": ["hard"]}',
        '{"count": 5, "mode": "fill", "level": "removed"}',
    ],
)
def test_stored_settings_the_game_no_longer_offers_are_ignored(stored: str) -> None:
    assert bots.load(stored, OPTIONS) is None


# --- keeping the settings in place -----------------------------------------------------


class BotConnection(ConnectionSettings):
    port: int = 1


class BotGame(GameAdapter):
    """A server whose maps set their own bots, as CS:GO's do. The class is the server."""

    id = "botgame"
    name = "Bot Game"
    family = "test"
    capabilities = frozenset({Capability.STATUS, Capability.BOTS})
    connection_schema = BotConnection
    bot_options = OPTIONS

    level: ClassVar[str] = "one"
    online: ClassVar[bool] = True
    bots: ClassVar[BotSettings] = OF_THE_MAP
    keeps: ClassVar[bool] = True  # whether it takes new settings
    error: ClassVar[Exception | None] = None
    calls: ClassVar[list[str]] = []

    @classmethod
    def load(cls, level: str) -> None:
        cls.level = level
        cls.bots = OF_THE_MAP

    async def query(self) -> ServerStatus:
        if not self.online:
            raise ServerUnreachableError("no answer")
        return ServerStatus(name="x", players=0, max_players=8, map=MapRef(self.level))

    async def read_bots(self) -> BotSettings:
        self.calls.append("read")
        if self.error is not None:
            raise self.error
        return self.bots

    async def set_bots(self, settings: BotSettings) -> None:
        self.calls.append("set")
        if self.keeps:
            type(self).bots = settings


@dataclasses.dataclass
class Rounds:
    """Runs the poll loop's rounds one by one: a status, then the look at the bots."""

    manager: ServerManager
    server_id: int
    restores: Callable[[], Awaitable[list[tuple[bool, dict[str, object]]]]]

    async def __call__(self, count: int = 1) -> list[str]:
        """Which calls about bots ``count`` rounds caused."""
        BotGame.calls.clear()
        runtime = self.manager.get(self.server_id)
        assert runtime is not None
        for _ in range(count):
            await self.manager._poll_once(runtime)
            await self.manager._check_bots(runtime)
        return list(BotGame.calls)

    @property
    def state(self) -> ServerState:
        state = self.manager.state(self.server_id)
        assert state is not None
        return state


@pytest.fixture
async def rounds(settings: Settings, prepare_database: Prepare) -> AsyncIterator[Rounds]:
    prepare_database(settings)
    BotGame.load("one")
    BotGame.online = BotGame.keeps = True
    BotGame.error = None
    registry = AdapterRegistry()
    registry.register(BotGame)
    box = secrets.SecretBox(secrets._decode_key(SECRET_KEY, "test"))
    engine = create_engine(settings.database_path)
    sessionmaker = create_sessionmaker(engine)
    manager = ServerManager(
        sessionmaker=sessionmaker,
        registry=registry,
        box=box,
        bus=EventBus(),
        interval=3600,
        timeout=1,
    )

    async def restores() -> list[tuple[bool, dict[str, object]]]:
        from sqlalchemy import select

        from lanpilot.db.models import AuditEntry

        async with sessionmaker() as db:
            entries = (await db.execute(select(AuditEntry).order_by(AuditEntry.id))).scalars()
            return [
                (entry.success, json.loads(entry.detail))
                for entry in entries
                if (entry.action, entry.actor_name) == ("server.restore_bots", "(LANPilot)")
            ]

    try:
        async with sessionmaker() as db:
            server = await servers.create_server(
                db,
                box,
                BotGame,
                # Disabled: no poll task of its own, the tests run the rounds.
                servers.ServerInput("Bots", {"host": "bots.lan"}, enabled=False),
            )
            server.bots = bots.dump(WANTED)
            await db.commit()
            server_id = server.id
        await manager.start()
        yield Rounds(manager, server_id, restores)
    finally:
        await manager.stop()
        await engine.dispose()


async def test_the_first_contact_brings_the_settings_back(rounds: Rounds) -> None:
    assert rounds.state.bots_wanted == WANTED

    assert await rounds() == ["read", "set"]
    assert BotGame.bots == WANTED

    # The next status confirms them, and then LANPilot no longer looks.
    assert await rounds(4) == ["read"]
    assert (rounds.state.bots, rounds.state.bots_error) == (WANTED, None)
    assert await rounds.restores() == [
        (True, {"server": "Bots", "count": 5, "mode": "fill", "level": "hard"})
    ]


async def test_a_map_change_brings_the_settings_back(rounds: Rounds) -> None:
    await rounds(4)
    BotGame.load("two")

    assert await rounds(4) == ["read", "set", "read"]
    assert BotGame.bots == WANTED


async def test_a_configuration_that_runs_late_is_noticed(rounds: Rounds) -> None:
    await rounds(4)
    BotGame.level = "two"
    assert await rounds() == ["read"]  # still the old settings: the map is loading
    BotGame.load("two")  # now the map's configuration ran

    assert await rounds(4) == ["read", "set", "read"]
    assert BotGame.bots == WANTED


async def test_a_server_restart_brings_the_settings_back(rounds: Rounds) -> None:
    await rounds(4)
    BotGame.online = False
    assert await rounds(2) == []
    BotGame.load("one")
    BotGame.online = True

    assert await rounds(4) == ["read", "set", "read"]
    assert BotGame.bots == WANTED


async def test_loading_the_same_map_again_brings_the_settings_back(rounds: Rounds) -> None:
    await rounds(4)
    rounds.manager.map_loads(rounds.server_id)  # what the restart action calls
    assert await rounds() == ["read"]  # not loading yet
    BotGame.load("one")

    assert await rounds(4) == ["read", "set", "read"]


async def test_a_server_that_does_not_keep_the_settings_is_left_alone(rounds: Rounds) -> None:
    BotGame.keeps = False

    assert await rounds(6) == ["read", "set", "read", "set", "read"]
    assert rounds.state.bots == OF_THE_MAP
    assert rounds.state.bots_error is not None
    assert "does not keep the bot settings" in rounds.state.bots_error
    assert [success for success, _ in await rounds.restores()] == [True, True, False]

    # The next map is a new chance.
    BotGame.keeps = True
    BotGame.load("two")
    await rounds(3)
    assert BotGame.bots == WANTED
    assert rounds.manager.state(rounds.server_id) == dataclasses.replace(
        rounds.state, bots=WANTED, bots_error=None
    )


async def test_errors_end_the_attempts(rounds: Rounds) -> None:
    BotGame.error = CommandRejectedError("not now")

    assert await rounds(BOT_ERRORS + 3) == ["read"] * BOT_ERRORS
    assert rounds.state.bots_error == "LANPilot could not set the bots: not now"
    assert rounds.state.online  # the status is not affected


async def test_a_passing_error_does_no_harm(rounds: Rounds) -> None:
    BotGame.error = ServerUnreachableError("still loading")
    await rounds(BOT_ERRORS - 1)
    BotGame.error = None

    assert await rounds(3) == ["read", "set", "read"]
    assert (BotGame.bots, rounds.state.bots_error) == (WANTED, None)


async def test_a_refused_password_is_not_tried_again(rounds: Rounds) -> None:
    BotGame.error = AuthenticationError("wrong password")

    assert await rounds(5) == ["read"]
    assert rounds.state.control_error == "wrong password"


async def test_a_bug_in_an_adapter_is_contained(
    rounds: Rounds, caplog: pytest.LogCaptureFixture
) -> None:
    BotGame.error = RuntimeError("adapter bug")

    assert await rounds(4) == ["read"]
    assert "adapter bug" in caplog.text
    assert rounds.state.bots_error is not None and "Internal error" in rounds.state.bots_error


async def test_a_database_problem_does_not_end_the_polling(
    rounds: Rounds, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: object) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(rounds.manager, "_record_bots", fail)

    assert await rounds(3) == ["read", "set", "read"]
    assert BotGame.bots == WANTED
    assert "database is locked" in caplog.text


async def test_without_settings_of_its_own_lanpilot_only_looks(rounds: Rounds) -> None:
    rounds.manager.bots_released(rounds.server_id)

    assert await rounds(5) == ["read", "read"]
    assert BotGame.bots == OF_THE_MAP
    assert rounds.state.bots == OF_THE_MAP
    BotGame.error = CommandRejectedError("no")
    BotGame.load("two")
    await rounds(5)
    assert rounds.state.bots_error is None
    assert await rounds.restores() == []


async def test_a_decision_during_a_status_query_is_not_lost(rounds: Rounds) -> None:
    """The poll starts from the state of before; what an action changed meanwhile stays."""
    await rounds(4)
    runtime = rounds.manager.get(rounds.server_id)
    assert runtime is not None and runtime.adapter is not None
    original = runtime.adapter.query

    async def query() -> ServerStatus:
        rounds.manager.bots_released(rounds.server_id)
        return await original()

    runtime.adapter.query = query  # type: ignore[method-assign]
    await rounds()

    assert rounds.state.bots_wanted is None


# --- adapters --------------------------------------------------------------------------


async def test_the_demo_server_forgets_its_bots_with_the_map() -> None:
    adapter = DemoAdapter(DemoAdapter.connection_schema.model_validate({"password": "demo"}))
    await adapter.set_bots(BotSettings(4, BotMode.FILL, "expert"))

    await adapter.change_map(MapRef("ctf_canyon"))

    assert await adapter.read_bots() == DEFAULT_BOTS


async def test_games_without_bots_say_so() -> None:
    class Plain(GameAdapter):
        id = "plain"
        name = "Plain"
        family = "test"
        capabilities = frozenset({Capability.STATUS})
        connection_schema = BotConnection

        async def query(self) -> ServerStatus:
            raise NotImplementedError

    adapter = Plain(BotConnection(host="plain.lan"))
    with pytest.raises(UnsupportedError, match="Plain has no bots"):
        await adapter.read_bots()
    with pytest.raises(UnsupportedError, match="Plain has no bots"):
        await adapter.set_bots(WANTED)


# --- the action and the page -----------------------------------------------------------


@pytest.fixture
def site(make_client: ClientFactory, make_user: UserFactory) -> TestClient:
    make_user("root", Role.ADMIN)
    make_user("olga", Role.OPERATOR)
    make_user("vera", Role.VIEWER)
    client = make_client(LANPILOT_ENABLE_DEMO_ADAPTER="true")
    sign_in(client, "root")
    return client


def post(client: TestClient, path: str, **data: str) -> tuple[int, str]:
    response = client.post(path, data={**data, "csrf_token": csrf_token(client)})
    return response.status_code, response.headers.get("location", response.text)


def add_demo(client: TestClient, query: Query, **overrides: str) -> int:
    fields = {
        "adapter": "demo",
        "name": "Arena",
        "enabled": "1",
        "c_host": "demo.lan",
        "c_port": "27015",
        "c_password": "demo",
        "c_behaviour": "normal",
        "c_players": "3",
        **overrides,
    }
    status, page = post(client, "/admin/servers/new", **{k: v for k, v in fields.items() if v})
    assert status == 303, page
    [(server_id,)] = query("SELECT id FROM servers")
    return int(server_id)


def stored(query: Query) -> object:
    [(value,)] = query("SELECT bots FROM servers")
    return json.loads(value) if value is not None else None


def audited(query: Query, action: str) -> list[tuple[str, int, dict[str, object]]]:
    rows = query(
        "SELECT actor_name, success, detail FROM audit_log WHERE action = ? ORDER BY id", action
    )
    return [(actor, success, json.loads(detail)) for actor, success, detail in rows]


FORM = {"count": "4", "mode": "fill", "level": "hard"}


def test_operator_sets_the_bots(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    site.cookies.clear()
    sign_in(site, "olga")

    status, location = post(site, f"/servers/{server_id}/bots", **FORM)

    assert (status, location) == (303, f"/servers/{server_id}?notice=bots_set")
    assert stored(query) == {"count": 4, "mode": "fill", "level": "hard"}
    assert audited(query, "server.set_bots") == [
        ("olga", 1, {"count": 4, "mode": "fill", "level": "hard", "server": "Arena"})
    ]
    page = site.get(location).text
    assert "The bots were set." in page
    assert "fill up to 4 in total, Hard" in page
    assert "kept by LANPilot" in page
    assert '<option value="hard" selected>' in page
    assert '<option value="fill" selected>' in page
    assert 'max="6" value="4"' in page  # the server has six places
    assert "Let the server decide" in page


def test_the_settings_survive_a_map_change(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    post(site, f"/servers/{server_id}/bots", **FORM)
    [(map_id,)] = query("SELECT id FROM server_maps WHERE key = 'ctf_canyon'")

    post(site, f"/servers/{server_id}/map", map_id=str(map_id))
    page = ""
    for _ in range(50):
        page = site.get(f"/servers/{server_id}/live").text
        if audited(query, "server.restore_bots"):
            break
        time.sleep(0.02)

    assert "Canyon" in page
    assert audited(query, "server.restore_bots") == [
        ("(LANPilot)", 1, {"count": 4, "mode": "fill", "level": "hard", "server": "Arena"})
    ]


def test_operator_leaves_the_bots_to_the_server(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    post(site, f"/servers/{server_id}/bots", **FORM)

    status, location = post(site, f"/servers/{server_id}/bots/release")

    assert (status, location) == (303, f"/servers/{server_id}?notice=bots_released")
    assert stored(query) is None
    assert audited(query, "server.release_bots") == [("root", 1, {"server": "Arena"})]
    page = site.get(location).text
    assert "The server decides about its bots again." in page
    assert "fill up to 4 in total, Hard" in page  # the running values stay
    assert "kept by LANPilot" not in page
    assert "Let the server decide" not in page


def test_the_bots_can_be_released_while_the_server_is_down(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query, c_behaviour="offline")
    query("UPDATE servers SET bots = '{}'")

    assert post(site, f"/servers/{server_id}/bots/release")[0] == 303
    assert stored(query) is None
    assert post(site, f"/servers/{server_id}/bots", **FORM)[0] == 502
    assert stored(query) is None  # only what the server took is stored


def test_releasing_says_nothing_about_the_password(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query, c_password="not-the-password")

    post(site, f"/servers/{server_id}/bots/release")

    assert "remote control does not" in site.get(f"/servers/{server_id}").text


@pytest.mark.parametrize(
    ("form", "status", "message"),
    [
        ({**FORM, "count": "7"}, 400, "Enter a number between 0 and 6."),
        ({**FORM, "count": "-1"}, 400, "Enter a number between 0 and 6."),
        ({**FORM, "level": "hard; quit"}, 400, "Pick a difficulty from the list."),
        ({**FORM, "level": ""}, 400, "Pick a difficulty from the list."),
        ({**FORM, "count": "4; quit"}, 422, ""),
        ({**FORM, "mode": "match"}, 422, ""),
        ({"count": "4"}, 422, ""),
    ],
)
def test_invalid_values_reach_no_server(
    site: TestClient, query: Query, form: dict[str, str], status: int, message: str
) -> None:
    server_id = add_demo(site, query)

    response = post(site, f"/servers/{server_id}/bots", **form)

    assert response[0] == status
    assert message in response[1]
    assert stored(query) is None
    assert audited(query, "server.set_bots") == []


def test_a_server_that_ignores_the_settings_is_reported(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ignore(self: DemoAdapter, settings: BotSettings) -> None:
        return None

    monkeypatch.setattr(DemoAdapter, "set_bots", ignore)
    server_id = add_demo(site, query)

    status, page = post(site, f"/servers/{server_id}/bots", **FORM)

    assert status == 502
    assert "The server did not take the bot settings over." in page
    assert stored(query) is None
    [(_, success, _)] = audited(query, "server.set_bots")
    assert success == 0


def test_a_part_that_waits_for_the_next_map_is_announced(
    site: TestClient, query: Query, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = DemoAdapter.read_bots

    async def read(self: DemoAdapter) -> BotSettings:
        return dataclasses.replace(await original(self), pending=True)

    monkeypatch.setattr(DemoAdapter, "read_bots", read)
    server_id = add_demo(site, query)

    _, location = post(site, f"/servers/{server_id}/bots", **FORM)

    assert location.endswith("notice=bots_set_next_map")
    page = site.get(location).text
    assert "difficulty from the next map on" in page


def test_viewer_sees_the_bots_but_cannot_set_them(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    site.cookies.clear()
    sign_in(site, "vera")

    page = site.get(f"/servers/{server_id}").text
    assert "<dt>Bot setting</dt>" in page
    assert "Set the bots" not in page
    assert post(site, f"/servers/{server_id}/bots", **FORM)[0] == 403
    assert post(site, f"/servers/{server_id}/bots/release")[0] == 403
    assert stored(query) is None


def test_setting_bots_needs_the_csrf_token(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)

    assert site.post(f"/servers/{server_id}/bots", data=FORM).status_code == 403
    assert site.post(f"/servers/{server_id}/bots/release").status_code == 403
    assert stored(query) is None


def test_unknown_server(site: TestClient) -> None:
    assert post(site, "/servers/999/bots", **FORM)[0] == 404
    assert post(site, "/servers/999/bots/release")[0] == 404
