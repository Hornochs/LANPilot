"""The order of the maps: comparing and storing, keeping it in place, actions, page."""

import dataclasses
import html
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from lanpilot.auth.roles import Role
from lanpilot.config import Settings
from lanpilot.core import rotation, secrets, servers
from lanpilot.core.adapters import (
    Capability,
    ConnectionSettings,
    GameAdapter,
    MapRef,
    Rotation,
    RotationFile,
    RotationScope,
    RotationStorage,
    ServerStatus,
    UnsupportedError,
    validate_adapter_class,
)
from lanpilot.core.adapters.registry import AdapterRegistry
from lanpilot.core.events import EventBus
from lanpilot.core.rotation import KeptRotation, Standing
from lanpilot.core.runtime import ServerManager, ServerState
from lanpilot.db.engine import create_engine, create_sessionmaker
from lanpilot.db.models import ServerMap
from lanpilot.games.demo import DemoAdapter
from tests.conftest import (
    SECRET_KEY,
    ClientFactory,
    Prepare,
    Query,
    UserFactory,
    csrf_token,
    sign_in,
)
from tests.test_bots import add_demo, audited, post


def refs(text: str) -> tuple[MapRef, ...]:
    """``a b:DM`` -> the maps a, and b in the game type DM."""
    return tuple(
        MapRef(key, None, game_type or None)
        for key, _, game_type in (word.partition(":") for word in text.split())
    )


# --- comparing and storing -------------------------------------------------------------


@pytest.mark.parametrize(
    ("one", "two", "same"),
    [
        ("a b c", "a b c", True),
        ("a b c", "c a b", True),  # a circle: only the start differs
        ("a b c", "A b C", True),
        ("a b c", "a c b", False),
        ("a b c", "a b", False),
        ("a b", "a d", False),
        ("a:DM b:DM", "a:DM b:TDM", False),
        ("", "", True),
        ("", "a", False),
    ],
)
def test_rotations_are_compared_as_circles(one: str, two: str, same: bool) -> None:
    assert rotation.same_order(refs(one), refs(two)) is same


@pytest.mark.parametrize(
    ("storage", "on_server", "standing"),
    [
        (RotationStorage.MEMORY, "b c a", Standing.IN_PLACE),
        (RotationStorage.MEMORY, "x y", Standing.RETURNED),
        (RotationStorage.MEMORY, "x z", Standing.DIFFERENT),
        (RotationStorage.FILE, "x y", Standing.DIFFERENT),  # no restart brings that back
        (RotationStorage.STEERED, "", Standing.IN_PLACE),
    ],
)
def test_a_restart_is_told_from_somebody_elses_change(
    storage: RotationStorage, on_server: str, standing: Standing
) -> None:
    kept = KeptRotation(refs("a b c"), refs("x y"))

    assert rotation.standing(kept, Rotation("", refs(on_server)), storage) is standing


def test_a_server_that_shuffles_its_list_is_recognised_by_its_maps() -> None:
    kept = KeptRotation(refs("a b"), refs("w x y z"))
    memory = RotationStorage.MEMORY

    for maps, standing in (("y w z x", Standing.RETURNED), ("y w z", Standing.DIFFERENT)):
        current = Rotation("", refs(maps), shuffled=True)
        assert rotation.standing(kept, current, memory) is standing


def test_a_list_that_names_a_map_twice_counts_it_once() -> None:
    kept = KeptRotation(refs("a b"))

    current = Rotation("", refs("a b a"))
    assert rotation.standing(kept, current, RotationStorage.FILE) is Standing.IN_PLACE


def test_the_rotation_goes_on_behind_the_map_that_runs() -> None:
    kept = KeptRotation(refs("a b c"))
    assert kept.next.key == "a"

    kept = kept.arrived(MapRef("a"))
    assert (kept.next.key, kept.adrift) == ("b", False)
    kept = kept.arrived(MapRef("C"))  # an operator changed to it: the server expects b
    assert (kept.next.key, kept.adrift) == ("a", True)
    kept = kept.arrived(MapRef("other"))  # not in the list
    assert kept.next.key == "a"
    chosen = kept.with_next(1)
    assert (chosen.next.key, chosen.adrift) == ("b", False)
    assert chosen.arrived(MapRef("other")).next.key == "b"  # still the same level


def test_a_map_is_found_by_its_game_type_first() -> None:
    kept = KeptRotation(refs("a:DM a:TDM b:DM"))

    assert kept.index_of(MapRef("a", None, "TDM")) == 1
    assert kept.index_of(MapRef("b", None, "Something else")) == 2
    assert kept.index_of(MapRef("c", None, "DM")) is None


def test_another_list_goes_on_where_the_old_one_was() -> None:
    kept = KeptRotation(refs("a b c"), position=1)

    assert kept.with_maps(refs("c a b"), MapRef("a")).next.key == "b"
    assert kept.with_maps(refs("c b a"), MapRef("other")).next.key == "a"  # behind b
    assert kept.with_maps(refs("x y"), MapRef("other")).next.key == "x"


def test_stored_rotations_survive() -> None:
    kept = {
        "DM": KeptRotation(
            (MapRef("a", "Map A"), MapRef("b", None, "TDM")), refs("x"), "x // note", 1, ("b", "DM")
        )
    }

    assert rotation.load(rotation.dump(kept)) == kept
    assert rotation.dump({}) is None


@pytest.mark.parametrize(
    "stored",
    [
        None,
        "",
        "[]",
        "null",
        "{}",
        '{"": 5}',
        '{"": {"maps": []}}',
        '{"": {"maps": [["a"]], "own": [], "own_source": "", "position": 0, "seen": null}}',
        '{"": {"maps": [[1, "", ""]], "own": [], "own_source": "", "position": 0, "seen": null}}',
    ],
)
def test_stored_rotations_that_make_no_sense_are_ignored(stored: str | None) -> None:
    assert rotation.load(stored) == {}


@pytest.mark.parametrize(
    ("wanted", "message"),
    [
        ([], "at least one map"),
        ([("a", "DM")] * (rotation.MAX_MAPS + 1), "at most 300 maps"),
        ([("a; quit", "DM")], "not in this server's map list"),
        ([("a", "CTF")], "not in this server's map list"),
        ([("a", "DM"), ("a", "DM")], "only once"),
    ],
)
def test_lists_that_do_not_fit_are_refused(wanted: list[tuple[str, str]], message: str) -> None:
    with pytest.raises(rotation.RotationError, match=message):
        rotation.check(wanted, refs("a:DM a:TDM"), RotationScope.MIXED)


def test_only_maps_of_the_game_type_are_offered() -> None:
    rows = [
        ServerMap(key=key, game_type=game_type)
        for key, game_type in (("a", "DM"), ("b", "TDM"), ("c", ""), ("hidden", "DM"))
    ]

    def offered(scope: RotationScope, *common: str) -> list[str]:
        found = rotation.offered(rows, scope, "DM", common, lambda row: row.key != "hidden")
        return [f"{item.key}:{item.game_type or ''}" for item in found]

    assert offered(RotationScope.PER_GAME_TYPE) == ["a:"]
    assert offered(RotationScope.PER_GAME_TYPE, "DM") == ["a:", "c:"]
    assert offered(RotationScope.PLAIN) == ["a:", "b:", "c:"]
    assert offered(RotationScope.MIXED) == ["c:", "a:DM", "b:TDM"]


# --- keeping the rotation in place -----------------------------------------------------


class TurnConnection(ConnectionSettings):
    port: int = 1


class TurnGame(GameAdapter):
    """A server that keeps its list in memory. The class is the server."""

    id = "turngame"
    name = "Turn Game"
    family = "test"
    capabilities = frozenset({Capability.STATUS, Capability.ROTATION})
    connection_schema = TurnConnection
    rotation_storage = RotationStorage.MEMORY

    running: ClassVar[str] = "a"
    maps: ClassVar[tuple[MapRef, ...]] = ()
    next: ClassVar[int] = 0
    tells_next: ClassVar[bool] = True
    stubborn: ClassVar[bool] = False
    calls: ClassVar[list[str]] = []

    @classmethod
    def end_match(cls) -> None:
        cls.running, cls.next = cls.maps[cls.next].key, (cls.next + 1) % len(cls.maps)

    async def query(self) -> ServerStatus:
        return ServerStatus("x", 0, 8, MapRef(self.running))

    async def read_rotation(self) -> Rotation:
        if self.rotation_storage is RotationStorage.STEERED:
            return Rotation("", (), self.maps[0] if self.maps else None)
        coming = self.maps[self.next] if self.tells_next and self.maps else None
        return Rotation("", self.maps, coming)

    async def set_rotation(self, maps: Sequence[MapRef], first: int = 0, source: str = "") -> None:
        names = [item.key for item in maps]
        self.calls.append(f"set {' '.join(names[first:] + names[:first])}")
        if not self.stubborn:
            steered = self.rotation_storage is RotationStorage.STEERED
            type(self).maps = tuple(maps[first : first + 1] if steered else maps)
            type(self).next = 0 if steered else first

    async def rotation_file(self, maps: Sequence[MapRef], game_type: str) -> RotationFile:
        return RotationFile("list.txt", "\n".join(item.key for item in maps), "There.")


@dataclasses.dataclass
class Rounds:
    manager: ServerManager
    server_id: int
    actions: Callable[[], Awaitable[list[str]]]
    position: Callable[[], Awaitable[int]]

    async def __call__(self, count: int = 1) -> list[str]:
        TurnGame.calls.clear()
        runtime = self.manager.get(self.server_id)
        assert runtime is not None
        for _ in range(count):
            await self.manager._poll_once(runtime)
            await self.manager._check_settings(runtime)
        return list(TurnGame.calls)

    @property
    def state(self) -> ServerState:
        state = self.manager.state(self.server_id)
        assert state is not None
        return state


@pytest.fixture
async def rounds(settings: Settings, prepare_database: Prepare) -> AsyncIterator[Rounds]:
    prepare_database(settings)
    TurnGame.rotation_storage = RotationStorage.MEMORY
    TurnGame.running, TurnGame.maps, TurnGame.next = "a", refs("a b c d"), 1
    TurnGame.tells_next, TurnGame.stubborn = True, False
    engine = create_engine(settings.database_path)
    sessionmaker = create_sessionmaker(engine)
    registry = AdapterRegistry()
    registry.register(TurnGame)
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
        server = await servers.create_server(db, box, TurnGame, entry)
        server.rotation = rotation.dump({"": KeptRotation(refs("a b c d"), refs("x y"))})
        await db.commit()
        server_id = server.id

    async def actions() -> list[str]:
        from sqlalchemy import text

        async with sessionmaker() as db:
            found = await db.execute(text("SELECT action FROM audit_log ORDER BY id"))
            return [name for (name,) in found if "rotation" in name]

    async def position() -> int:
        async with sessionmaker() as db:
            server = await servers.get_server(db, server_id)
            assert server is not None
            return rotation.load(server.rotation)[""].position

    await manager.start()
    try:
        yield Rounds(manager, server_id, actions, position)
    finally:
        await manager.stop()
        await engine.dispose()


async def test_a_rotation_in_place_is_left_alone(rounds: Rounds) -> None:
    assert await rounds(4) == []
    for expected in ("b", "c", "d", "a"):
        TurnGame.end_match()
        assert TurnGame.running == expected
        assert await rounds(3) == []
    assert await rounds.position() == 0
    assert rounds.state.next_map == MapRef("b")
    assert await rounds.actions() == []


async def test_after_a_restart_of_the_server_it_is_set_again(rounds: Rounds) -> None:
    TurnGame.running = "b"
    TurnGame.next = 2
    await rounds(3)

    TurnGame.running, TurnGame.maps, TurnGame.next = "x", refs("x y"), 1
    assert await rounds(3) == ["set c d a b"]  # goes on where it was
    assert await rounds.actions() == ["server.restore_rotation"]
    assert not rounds.state.rotation_conflict


async def test_somebody_elses_list_stays_until_an_operator_decides(rounds: Rounds) -> None:
    await rounds(3)

    TurnGame.running, TurnGame.maps, TurnGame.next = "x", refs("x y z"), 1
    assert await rounds(4) == []
    assert rounds.state.rotation_conflict
    assert rounds.state.next_map == MapRef("y")
    TurnGame.end_match()
    await rounds(3)
    assert await rounds.actions() == ["server.rotation_differs"]  # said once


async def test_a_changed_file_is_never_overwritten(rounds: Rounds) -> None:
    TurnGame.rotation_storage = RotationStorage.FILE
    await rounds.manager.reload(rounds.server_id)
    TurnGame.maps = refs("x y")

    assert await rounds(3) == []
    assert rounds.state.rotation_conflict


@pytest.mark.parametrize("tells_next", [True, False])
async def test_after_a_map_change_by_hand_it_goes_on_behind_that_map(
    rounds: Rounds, tells_next: bool
) -> None:
    TurnGame.tells_next = tells_next
    await rounds(3)

    TurnGame.running = "c"
    assert await rounds(3) == ["set d a b c"]
    assert await rounds.actions() == []  # nothing was wrong with the list
    TurnGame.running = "elsewhere"
    assert await rounds(3) == []
    TurnGame.end_match()
    assert TurnGame.running == "d"


async def test_the_order_lanpilots_own_map_change_mixed_up_is_set_right(rounds: Rounds) -> None:
    await rounds(3)
    TurnGame.running, TurnGame.maps, TurnGame.next = "d", refs("a d b c"), 2
    rounds.manager.map_loads(rounds.server_id)

    assert await rounds(4) == ["set a b c d"]
    assert not rounds.state.rotation_conflict
    TurnGame.maps = refs("a d b c")  # the same by somebody else
    TurnGame.running = "b"
    assert await rounds(3) == []
    assert rounds.state.rotation_conflict


async def test_a_steered_server_gets_every_next_map(rounds: Rounds) -> None:
    TurnGame.rotation_storage = RotationStorage.STEERED
    TurnGame.maps = ()
    await rounds.manager.reload(rounds.server_id)

    assert await rounds(3) == ["set b c d a"]
    TurnGame.running, TurnGame.maps = "b", ()  # the match ended; the server forgot its next map
    assert await rounds(3) == ["set c d a b"]
    TurnGame.maps = refs("z")  # players or a plugin chose something else: seen with the next map
    TurnGame.running = "c"
    assert await rounds(3) == ["set d a b c"]
    assert await rounds.actions() == []  # one entry per map would only fill the log


async def test_a_server_that_does_not_keep_it_is_reported(rounds: Rounds) -> None:
    TurnGame.stubborn = True
    TurnGame.maps = refs("x y")
    TurnGame.next = 0

    assert len(await rounds(6)) == 2
    assert "does not keep the map rotation" in str(rounds.state.rotation_error)


# --- adapters --------------------------------------------------------------------------


async def test_games_without_a_rotation_say_so() -> None:
    class Plain(GameAdapter):
        id = "plain"
        name = "Plain"
        family = "test"
        capabilities = frozenset({Capability.STATUS})
        connection_schema = TurnConnection

        async def query(self) -> ServerStatus:
            raise NotImplementedError

    adapter = Plain(TurnConnection(host="plain.lan"))
    for call in (
        adapter.read_rotation(),
        adapter.set_rotation(refs("a")),
        adapter.rotation_file(refs("a"), ""),
    ):
        with pytest.raises(UnsupportedError, match="Plain has no map rotation"):
            await call

    Plain.rotation_storage = RotationStorage.FILE
    with pytest.raises(TypeError, match="belong together"):
        validate_adapter_class(Plain)


def test_an_adapter_that_cannot_set_a_rotation_says_that_people_do_it() -> None:
    class ByHand(TurnGame):
        rotation_storage = RotationStorage.BY_HAND

    with pytest.raises(TypeError, match="does not fit"):
        validate_adapter_class(ByHand)


# --- the actions and the page ----------------------------------------------------------


@pytest.fixture
def site(make_client: ClientFactory, make_user: UserFactory) -> TestClient:
    make_user("root", Role.ADMIN)
    make_user("olga", Role.OPERATOR)
    make_user("vera", Role.VIEWER)
    client = make_client(LANPILOT_ENABLE_DEMO_ADAPTER="true")
    sign_in(client, "root")
    return client


REACTOR, FOUNDRY = "dm_reactor|Team Deathmatch", "dm_foundry|Deathmatch"
FORTS, CANYON = "ctf_twin_forts|Capture the Flag", "ctf_canyon|Capture the Flag"
OWN = ["dm_foundry", "dm_reactor", "ctf_twin_forts"]


def demo(client: TestClient, server_id: int) -> DemoAdapter:
    runtime = client.app.state.manager.get(server_id)  # type: ignore[attr-defined]
    adapter = runtime.adapter
    assert isinstance(adapter, DemoAdapter)
    return adapter


def send(client: TestClient, server_id: int, *entries: str) -> tuple[int, str]:
    response = client.post(
        f"/servers/{server_id}/rotation",
        data={"entry": list(entries), "csrf_token": csrf_token(client)},
    )
    return response.status_code, response.headers.get("location", html.unescape(response.text))


def stored(query: Query) -> list[str] | None:
    [(value,)] = query("SELECT rotation FROM servers")
    return [f"{e[0]}|{e[1]}" for e in json.loads(value)[""]["maps"]] if value else None


def entries(page: str) -> list[str]:
    """What the list to edit holds."""
    form = page[page.index("data-rotation") :]
    listed = form[: form.index("<template>")]
    return re.findall(r'name="entry" value="([^"]*)"', listed)


def on_server(client: TestClient, server_id: int) -> list[str]:
    return [item.key for item in demo(client, server_id).rotation]


def test_the_page_starts_with_the_servers_own_rotation(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)

    page = site.get(f"/servers/{server_id}/rotation").text

    assert "This is the server&#39;s own rotation" in page or "server's own rotation" in page
    assert [value.partition("|")[0] for value in entries(page)] == OWN
    assert "data-play" not in page  # only for a rotation LANPilot keeps
    assert "test_box" not in page  # nobody plays it
    assert "Edit the map rotation" in site.get(f"/servers/{server_id}").text


def test_operator_sets_the_rotation(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    site.cookies.clear()
    sign_in(site, "olga")

    status, location = send(site, server_id, REACTOR, FOUNDRY, CANYON)

    assert (status, location) == (303, f"/servers/{server_id}/rotation?notice=rotation_set")
    assert stored(query) == [REACTOR, FOUNDRY, CANYON]
    assert on_server(site, server_id) == ["dm_reactor", "dm_foundry", "ctf_canyon"]
    [(actor, success, detail)] = audited(query, "server.set_rotation")
    assert (actor, success, detail["count"]) == ("olga", 1, 3)
    page = site.get(location).text
    assert entries(page) == [REACTOR, FOUNDRY, CANYON]
    # dm_foundry runs, so the one behind it comes next.
    live = site.get(f"/servers/{server_id}").text
    assert re.search(r"Next map</dt><dd>Canyon.*kept by LANPilot", live)
    demo(site, server_id).end_match()
    assert demo(site, server_id)._map.key == "ctf_canyon"


def test_play_next(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    send(site, server_id, FOUNDRY, REACTOR, FORTS, CANYON)

    status, location = post(site, f"/servers/{server_id}/rotation/next", play=CANYON)

    assert (status, location) == (303, f"/servers/{server_id}/rotation?notice=next_map_set")
    demo(site, server_id).end_match()
    assert demo(site, server_id)._map.key == "ctf_canyon"
    demo(site, server_id).end_match()
    assert demo(site, server_id)._map.key == "dm_foundry"
    status, page = post(site, f"/servers/{server_id}/rotation/next", play="race_a01|Race")
    assert status == 502 and "no longer in the rotation" in page


def test_the_server_gets_its_own_rotation_back(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    send(site, server_id, CANYON)
    send(site, server_id, CANYON, FORTS)

    status, location = post(site, f"/servers/{server_id}/rotation/release")

    assert (status, location) == (303, f"/servers/{server_id}/rotation?notice=rotation_released")
    assert stored(query) is None
    assert on_server(site, server_id) == OWN


def test_an_operator_decides_which_rotation_counts(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    send(site, server_id, FOUNDRY, CANYON)
    server = demo(site, server_id)
    playbook = (MapRef("race_a01", None, "Race"), MapRef("dm_foundry", None, "Deathmatch"))
    server.configured_rotation = playbook
    server.reboot()

    page = html.unescape(site.get(f"/servers/{server_id}/rotation").text)
    assert "The server has another rotation" in page
    assert "Somebody else changed" in html.unescape(site.get(f"/servers/{server_id}").text)
    assert server.rotation == playbook  # untouched
    status, page = post(site, f"/servers/{server_id}/rotation/next", play=CANYON)
    assert status == 502 and "Decide first" in page

    send(site, server_id, FOUNDRY, CANYON)  # LANPilot's counts
    assert on_server(site, server_id) == ["dm_foundry", "ctf_canyon"]
    server.reboot()  # the playbook's list is the server's own now: no question a second time
    page = site.get(f"/servers/{server_id}/rotation").text
    assert "The server has another rotation" not in page

    server.configured_rotation = playbook[:1]
    server.reboot()
    status, location = post(site, f"/servers/{server_id}/rotation/adopt")
    assert (status, location) == (303, f"/servers/{server_id}/rotation?notice=rotation_adopted")
    assert stored(query) == ["race_a01|Race"]
    assert "another rotation" not in site.get(location).text


def test_the_rotation_as_a_file(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    send(site, server_id, FOUNDRY, CANYON)

    response = site.get(f"/servers/{server_id}/rotation/file")

    assert response.text == "dm_foundry Deathmatch\nctf_canyon Capture the Flag\n"
    assert response.headers["content-disposition"] == 'attachment; filename="rotation.txt"'
    assert response.headers["content-type"].startswith("text/plain")
    assert "dm_foundry Deathmatch" in site.get(f"/servers/{server_id}/rotation").text
    assert site.get(f"/servers/{server_id}/rotation/file?original=1").status_code == 404
    assert site.get(f"/servers/{server_id}/rotation/file?game_type=Race").status_code == 404


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ([], "at least one map"),
        (["nosuchmap|Deathmatch"], "not in this server's map list"),
        (["dm_foundry; quit|Deathmatch"], "not in this server's map list"),
        (["dm_foundry"], "form is not complete"),
        ([FOUNDRY, FOUNDRY], "only once"),
    ],
)
def test_bad_lists_are_refused(
    site: TestClient, query: Query, values: list[str], message: str
) -> None:
    server_id = add_demo(site, query)

    status, page = send(site, server_id, *values)

    assert status == 400 and message in page
    assert stored(query) is None
    assert on_server(site, server_id) == OWN


def test_viewers_see_the_next_map_but_no_rotation(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query)
    send(site, server_id, FOUNDRY, CANYON)
    site.cookies.clear()
    sign_in(site, "vera")

    page = site.get(f"/servers/{server_id}").text
    assert "Next map" in page and "Edit the map rotation" not in page
    assert site.get(f"/servers/{server_id}/rotation").status_code == 403
    assert site.get(f"/servers/{server_id}/rotation/file").status_code == 403
    assert send(site, server_id, CANYON)[0] == 403
    for path in ("next", "adopt", "release"):
        assert post(site, f"/servers/{server_id}/rotation/{path}", play=CANYON)[0] == 403


def test_a_server_that_does_not_answer(site: TestClient, query: Query) -> None:
    server_id = add_demo(site, query, c_behaviour="offline")

    page = html.unescape(site.get(f"/servers/{server_id}/rotation").text)
    assert "could not read the rotation" in page
    status, page = send(site, server_id, FOUNDRY)
    assert status in (400, 502)
    assert stored(query) is None
