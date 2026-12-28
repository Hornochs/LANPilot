"""Live side of the configured servers: adapter instances, status polling, serialised calls.

``ServerManager`` owns one ``ServerRuntime`` per configured server. A runtime holds the
adapter instance and a lock; the poll loop and every action go through that lock, so a
server never sees two conversations at once. State lives in memory only.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lanpilot import audit, i18n
from lanpilot.core import bots, catalog, limits, maps, secrets, servers
from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    BotOptions,
    BotSettings,
    Capability,
    GameAdapter,
    Limits,
    MapRef,
    ServerStatus,
)
from lanpilot.core.adapters.registry import AdapterRegistry
from lanpilot.core.events import SERVER_CHANGED, SERVERS_CHANGED, Event, EventBus
from lanpilot.core.limits import NOTHING_KEPT, KeptLimits
from lanpilot.core.secrets import SecretBox, SecretError
from lanpilot.db.base import utcnow
from lanpilot.db.models import Server
from lanpilot.i18n import M

logger = logging.getLogger(__name__)

T = TypeVar("T")

MAX_BACKOFF_FACTOR = 6
FIRST_POLL_WAIT_SECONDS = 2.0
# How long an action waits for the server's lock (held by the poll loop or other actions,
# each bounded by its own timeout) before it gives up.
LOCK_WAIT_SECONDS = 30.0
# Settings LANPilot keeps in place: bots and limits. A server may load its own with a map, so
# LANPilot looks at them after a map change or restart: with that status and with the next one,
# because some games (CS:GO) run their configuration while the map loads. It never looks at them
# with every status: game servers log remote commands, and on some games looking means joining.
CHECKS = 2
OWN_CHANGE_CHECKS = 3  # the first comes before the server has begun to load
ATTEMPTS = 2  # how often settings are set after one occasion before LANPilot gives up
ERRORS = 3
SETTINGS_TIMEOUT_SECONDS = 15.0
INTERNAL_ERROR = M("Internal error while talking to the server; see the LANPilot log.")


class ServerBusyError(TimeoutError):
    """The server's lock was not free within ``LOCK_WAIT_SECONDS``."""


@dataclass(frozen=True)
class ServerState:
    """Snapshot of what LANPilot knows about a server right now. Safe to show to any
    signed-in user: it never contains credentials."""

    server_id: int
    name: str
    adapter_id: str
    adapter_name: str
    host: str
    port: int
    enabled: bool
    capabilities: frozenset[Capability] = frozenset()
    # None until the first poll finished; then whether the last poll got an answer.
    online: bool | None = None
    status: ServerStatus | None = None
    # Why the server is offline or cannot be used, phrased for operators.
    error: str | None = None
    # Why remote control does not work although the status query does (e.g. wrong password).
    control_error: str | None = None
    bot_options: BotOptions | None = None
    # The bot settings the server had when LANPilot last looked.
    bots: BotSettings | None = None
    # The settings LANPilot keeps in place; None: the server decides.
    bots_wanted: BotSettings | None = None
    # Why the settings LANPilot keeps are not in place.
    bots_error: str | None = None
    # Whether the game writes the limits it runs with into its configuration file.
    limits_saved_by_game: bool = False
    # The limits the server had when LANPilot last looked, the ones LANPilot keeps in place, and
    # why those are not in place.
    limits: Limits | None = None
    limits_kept: KeptLimits = NOTHING_KEPT
    limits_error: str | None = None
    # See the attributes of the same name in GameAdapter.
    common_game_types: tuple[str, ...] = ()
    chat_max_length: int = 0
    checked_at: datetime | None = None
    last_seen_at: datetime | None = None

    @property
    def usable(self) -> bool:
        """Whether actions can be sent: configured correctly and enabled."""
        return self.enabled and bool(self.capabilities)

    def can(self, capability: Capability) -> bool:
        return capability in self.capabilities

    @property
    def keeps_limits(self) -> bool:
        """Whether an operator set the limits of the game type that runs."""
        return self.limits is not None and self.limits_kept.keeps(self.limits.game_type)


class _KeptSettings(ABC):
    """One kind of settings LANPilot sets again when the server has others. The state holds what
    the server has and what it should have."""

    capability: Capability
    audit_action: str
    not_kept: str

    @abstractmethod
    async def read(self, adapter: GameAdapter, state: ServerState) -> ServerState: ...

    @abstractmethod
    def wanted(self, state: ServerState) -> dict[str, object]:
        """What should be in place, for the audit log; empty: LANPilot leaves it alone."""

    @abstractmethod
    def in_place(self, state: ServerState) -> bool: ...

    @abstractmethod
    async def set_again(self, adapter: GameAdapter, state: ServerState) -> None: ...

    @abstractmethod
    def failed(self, reason: str) -> str: ...

    @abstractmethod
    def with_error(self, state: ServerState, error: str | None) -> ServerState: ...


class _KeptBots(_KeptSettings):
    capability = Capability.BOTS
    audit_action = "server.restore_bots"
    not_kept = M(
        "The server does not keep the bot settings. LANPilot tries again after the next map change."
    )

    async def read(self, adapter: GameAdapter, state: ServerState) -> ServerState:
        return replace(state, bots=await adapter.read_bots())

    def wanted(self, state: ServerState) -> dict[str, object]:
        return bots.describe(state.bots_wanted) if state.bots_wanted is not None else {}

    def in_place(self, state: ServerState) -> bool:
        return state.bots == state.bots_wanted

    async def set_again(self, adapter: GameAdapter, state: ServerState) -> None:
        if state.bots_wanted is not None:
            await adapter.set_bots(state.bots_wanted)

    def failed(self, reason: str) -> str:
        return M("LANPilot could not set the bots: {reason}", reason=reason)

    def with_error(self, state: ServerState, error: str | None) -> ServerState:
        return replace(state, bots_error=error)


class _KeptLimitValues(_KeptSettings):
    capability = Capability.LIMITS
    audit_action = "server.restore_limits"
    not_kept = M(
        "The server does not keep the limits. LANPilot tries again after the next map change."
    )

    async def read(self, adapter: GameAdapter, state: ServerState) -> ServerState:
        return replace(state, limits=await adapter.read_limits())

    @staticmethod
    def _values(state: ServerState) -> dict[str, int]:
        return state.limits_kept.wanted(state.limits) if state.limits is not None else {}

    def wanted(self, state: ServerState) -> dict[str, object]:
        values = self._values(state)
        if state.limits is None or not values:
            return {}
        return {"game_type": state.limits.game_type, **values}

    def in_place(self, state: ServerState) -> bool:
        return state.limits is not None and limits.in_place(state.limits, self._values(state))

    async def set_again(self, adapter: GameAdapter, state: ServerState) -> None:
        await adapter.set_limits(self._values(state))

    def failed(self, reason: str) -> str:
        return M("LANPilot could not set the limits: {reason}", reason=reason)

    def with_error(self, state: ServerState, error: str | None) -> ServerState:
        return replace(state, limits_error=error)


@dataclass
class Watch:
    """With how many more statuses to look at one kind of settings, and what happened since the
    occasion."""

    settings: _KeptSettings
    checks: int = 0
    attempts: int = 0
    errors: int = 0

    def start(self, checks: int) -> None:
        self.checks = checks
        self.attempts = 0
        self.errors = 0


@dataclass
class ServerRuntime:
    state: ServerState
    adapter: GameAdapter | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    first_poll_done: asyncio.Event = field(default_factory=asyncio.Event)
    polled: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    failures: int = 0
    maps_loaded: bool = False
    #: The current map that was last checked for an image lookup.
    announced_map: str | None = None
    bots: Watch = field(default_factory=lambda: Watch(_KeptBots()))
    limits: Watch = field(default_factory=lambda: Watch(_KeptLimitValues()))

    def look_at_settings(self, checks: int = CHECKS) -> None:
        """A map was loaded, or the server is back: its settings may have changed."""
        self.bots.start(checks)
        self.limits.start(checks)


class ServerManager:
    def __init__(
        self,
        *,
        sessionmaker: async_sessionmaker[AsyncSession],
        registry: AdapterRegistry,
        box: SecretBox,
        bus: EventBus,
        interval: float,
        timeout: float,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._registry = registry
        self._box = box
        self._bus = bus
        self._interval = interval
        self._timeout = timeout
        self._runtimes: dict[int, ServerRuntime] = {}
        #: Called with (adapter id, map) for the current map after every successful poll.
        self.on_map: Callable[[str, MapRef], object] | None = None
        #: Called with (adapter id, maps) for every map list that was read from a server.
        self.on_maps: Callable[[str, Sequence[MapRef]], object] | None = None

    # --- lifecycle ---------------------------------------------------------------------

    async def start(self) -> None:
        async with self._sessionmaker() as db:
            for server in await servers.list_servers(db):
                self._add(server)

    async def stop(self) -> None:
        for server_id in list(self._runtimes):
            await self._remove(server_id)

    async def reload(self, server_id: int) -> None:
        """Pick up a server that was added, edited or deleted. Waits briefly for the first
        status, so the page shown right after saving already has it."""
        await self._remove(server_id)
        async with self._sessionmaker() as db:
            server = await servers.get_server(db, server_id)
            runtime = self._add(server) if server is not None else None
        if runtime is not None and runtime.task is not None:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(FIRST_POLL_WAIT_SECONDS):
                    await runtime.first_poll_done.wait()
        self._bus.publish(Event(SERVERS_CHANGED))

    def _add(self, server: Server) -> ServerRuntime:
        adapter_class = self._registry.get(server.adapter_id)
        state = ServerState(
            server_id=server.id,
            name=server.name,
            adapter_id=server.adapter_id,
            adapter_name=adapter_class.name if adapter_class else server.adapter_id,
            host=server.host,
            port=server.port,
            enabled=server.enabled,
        )
        runtime = ServerRuntime(state=state)
        self._runtimes[server.id] = runtime

        if adapter_class is None:
            runtime.state = replace(state, error=M("The adapter for this game is not installed."))
            return runtime
        try:
            connection = servers.load_connection(server, adapter_class, self._box)
        except SecretError as exc:
            runtime.state = replace(state, error=secrets.describe(exc, reenter=True))
            return runtime
        except servers.ServerError as exc:
            runtime.state = replace(state, error=i18n.message_of(exc))
            return runtime

        runtime.adapter = adapter_class(connection)
        runtime.state = replace(
            state,
            capabilities=adapter_class.capabilities,
            common_game_types=adapter_class.common_game_types,
            chat_max_length=adapter_class.chat_max_length,
            bot_options=adapter_class.bot_options,
            bots_wanted=bots.load(server.bots, adapter_class.bot_options),
            limits_saved_by_game=adapter_class.limits_saved_by_game,
            limits_kept=(
                limits.load(server.limits)
                if Capability.LIMITS in adapter_class.capabilities
                else NOTHING_KEPT
            ),
        )
        runtime.adapter.keep_limits(runtime.state.limits_kept.by_game_type)
        if server.enabled:
            runtime.task = asyncio.create_task(
                self._poll_loop(runtime), name=f"poll-server-{server.id}"
            )
        return runtime

    async def _remove(self, server_id: int) -> None:
        runtime = self._runtimes.pop(server_id, None)
        if runtime is None:
            return
        if runtime.task is not None:
            runtime.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runtime.task
        if runtime.adapter is not None:
            try:
                await runtime.adapter.close()
            except Exception:
                logger.exception("closing the adapter of server %s failed", server_id)

    # --- reading -----------------------------------------------------------------------

    def get(self, server_id: int) -> ServerRuntime | None:
        return self._runtimes.get(server_id)

    def state(self, server_id: int) -> ServerState | None:
        runtime = self._runtimes.get(server_id)
        return runtime.state if runtime else None

    def states(self) -> list[ServerState]:
        return sorted(
            (runtime.state for runtime in self._runtimes.values()),
            key=lambda state: state.name.lower(),
        )

    # --- calling the server ------------------------------------------------------------

    async def call(
        self,
        server_id: int,
        operation: Callable[[GameAdapter], Awaitable[T]],
        *,
        seconds: float | None = None,
    ) -> T:
        """Run ``operation`` against the server's adapter, serialised with the poll loop.

        ``seconds`` bounds the operation itself and starts once the lock is held, so time
        spent waiting behind the poll loop or other actions does not count against it; the
        wait for the lock is bounded by ``LOCK_WAIT_SECONDS`` (``ServerBusyError``).

        Raises ``LookupError`` if the server has no usable adapter, and whatever
        ``AdapterError`` the adapter raises.
        """
        runtime = self._runtimes.get(server_id)
        if runtime is None or runtime.adapter is None:
            raise LookupError(server_id)
        try:
            async with asyncio.timeout(LOCK_WAIT_SECONDS):
                await runtime.lock.acquire()
        except TimeoutError:
            raise ServerBusyError(server_id) from None
        try:
            adapter = runtime.adapter
            if adapter is None:  # removed while waiting
                raise LookupError(server_id)
            async with asyncio.timeout(seconds):
                return await operation(adapter)
        finally:
            runtime.lock.release()

    def poll_soon(self, server_id: int) -> None:
        """Ask for a fresh status right away, e.g. after an action changed something."""
        runtime = self._runtimes.get(server_id)
        if runtime is not None:
            runtime.wake.set()

    async def poll_now(self, server_id: int, *, wait_seconds: float = 1.5) -> None:
        """Trigger a poll and wait briefly for it, so the next page already shows the result."""
        runtime = self._runtimes.get(server_id)
        if runtime is None or runtime.task is None:
            return
        runtime.polled.clear()
        runtime.wake.set()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(wait_seconds):
                await runtime.polled.wait()

    def announce(self, server_id: int | None = None) -> None:
        """Tell open pages to refetch, although no server's state changed (e.g. a new map
        image). Without an id every page reloads all of its servers."""
        if server_id is None:
            self._bus.publish(Event(SERVERS_CHANGED))
        else:
            self._bus.publish(Event(SERVER_CHANGED, server_id))

    def set_control_error(self, server_id: int, message: str | None) -> None:
        runtime = self._runtimes.get(server_id)
        if runtime is not None and runtime.state.control_error != message:
            runtime.state = replace(runtime.state, control_error=message)
            self._bus.publish(Event(SERVER_CHANGED, server_id))

    # --- bots and limits ----------------------------------------------------------------

    def bots_set(self, server_id: int, wanted: BotSettings, current: BotSettings) -> None:
        """An operator set the bots, and the server took it. Called inside the operation, so
        the poll loop cannot bring the old settings back in between."""
        self._bots_decided(server_id, wanted, current)

    def bots_released(self, server_id: int) -> None:
        """LANPilot leaves the bots to the server from now on. Called inside the operation."""
        self._bots_decided(server_id, None, None)

    def _bots_decided(
        self, server_id: int, wanted: BotSettings | None, current: BotSettings | None
    ) -> None:
        runtime = self._runtimes.get(server_id)
        if runtime is None:
            return
        if wanted is not None:
            runtime.bots.start(CHECKS)  # a map may have been loading when they were set
        state = replace(runtime.state, bots_wanted=wanted, bots_error=None)
        runtime.state = replace(state, bots=current) if current is not None else state
        self._bus.publish(Event(SERVER_CHANGED, server_id))

    def limits_decided(self, server_id: int, kept: KeptLimits, current: Limits | None) -> None:
        """An operator set the limits of a game type, or left them to the server again. Called
        inside the operation, like :meth:`bots_set`."""
        runtime = self._runtimes.get(server_id)
        if runtime is None:
            return
        runtime.limits.start(CHECKS)
        if runtime.adapter is not None:
            runtime.adapter.keep_limits(kept.by_game_type)
        state = replace(runtime.state, limits_kept=kept, limits_error=None)
        runtime.state = replace(state, limits=current) if current is not None else state
        self._bus.publish(Event(SERVER_CHANGED, server_id))

    def map_loads(self, server_id: int) -> None:
        """LANPilot has made the server load a map, maybe the same one again."""
        runtime = self._runtimes.get(server_id)
        if runtime is not None:
            runtime.look_at_settings(OWN_CHANGE_CHECKS)

    async def _check_settings(self, runtime: ServerRuntime) -> None:
        for watch in (runtime.bots, runtime.limits):
            await self._check(runtime, watch)

    async def _check(self, runtime: ServerRuntime, watch: Watch) -> None:
        """After an occasion: read one kind of settings, and set the ones LANPilot keeps in
        place again if the server has others."""
        adapter, settings = runtime.adapter, watch.settings
        if (
            not watch.checks
            or not runtime.state.online
            or adapter is None
            or not adapter.supports(settings.capability)
        ):
            return
        before = runtime.state
        set_again = False
        error: str | None = None
        try:
            async with runtime.lock, asyncio.timeout(SETTINGS_TIMEOUT_SECONDS):
                # What is wanted comes from the state now: an operator may just have changed it.
                runtime.state = await settings.read(adapter, runtime.state)
                if not settings.wanted(runtime.state) or settings.in_place(runtime.state):
                    watch.checks -= 1
                    runtime.state = settings.with_error(runtime.state, None)
                elif watch.attempts < ATTEMPTS:
                    watch.attempts += 1
                    watch.checks = max(1, watch.checks - 1)
                    await settings.set_again(adapter, runtime.state)
                    set_again = True
                else:
                    error = settings.not_kept
        except AuthenticationError as exc:
            # The transports do not send a refused password again, and this does not ask twice.
            watch.checks = 0
            runtime.state = replace(runtime.state, control_error=i18n.message_of(exc))
        except (AdapterError, TimeoutError) as exc:
            watch.errors += 1
            if watch.errors >= ERRORS:
                error = settings.failed(
                    M("The server did not answer in time.")
                    if isinstance(exc, TimeoutError)
                    else i18n.message_of(exc)
                )
        except Exception:
            logger.exception(
                "checking the %s of server %s failed", settings.capability, before.server_id
            )
            error = INTERNAL_ERROR
        wanted = settings.wanted(runtime.state)
        if error is not None:
            watch.checks = 0  # until the next occasion
            # No word about it if LANPilot only looked.
            runtime.state = settings.with_error(runtime.state, error if wanted else None)
        self._publish_if_changed(before, runtime.state)
        if wanted and (set_again or error is not None):
            try:
                await self._record_check(runtime, settings.audit_action, wanted, error)
            except Exception:  # e.g. a locked database; it must not end the polling
                logger.exception("the audit entry for server %s was not written", before.server_id)

    async def _record_check(
        self, runtime: ServerRuntime, action: str, wanted: dict[str, object], error: str | None
    ) -> None:
        detail: dict[str, object] = {"server": runtime.state.name, **wanted}
        if error is not None:
            detail["error"] = str(error)
        async with self._sessionmaker() as db:
            audit.record(
                db,
                action=action,
                actor_name=audit.AUTOMATIC_ACTOR,
                target_type="server",
                target_id=runtime.state.server_id,
                detail=detail,
                success=error is None,
            )
            await db.commit()

    # --- polling -----------------------------------------------------------------------

    async def _poll_loop(self, runtime: ServerRuntime) -> None:
        while True:
            await self._poll_once(runtime)
            runtime.first_poll_done.set()
            runtime.polled.set()
            await self._check_settings(runtime)
            # Back off while a server is down, and spread the polls of many servers out.
            factor = min(2**runtime.failures, MAX_BACKOFF_FACTOR) if runtime.failures else 1
            delay = self._interval * factor * random.uniform(0.9, 1.1)  # noqa: S311 - jitter
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(delay):
                    await runtime.wake.wait()
            runtime.wake.clear()

    async def _poll_once(self, runtime: ServerRuntime) -> None:
        adapter = runtime.adapter
        if adapter is None:  # pragma: no cover - loops only run for runtimes with an adapter
            return
        previous = runtime.state
        now = utcnow()
        error: str
        try:
            async with runtime.lock, asyncio.timeout(self._timeout):
                status = await adapter.query()
        except TimeoutError:
            error = M("No answer within {seconds} seconds.", seconds=f"{self._timeout:.0f}")
        except AdapterError as exc:
            error = i18n.message_of(exc) or type(exc).__name__
        except asyncio.CancelledError:
            raise
        except Exception:
            # A bug in an adapter must not end the polling of its server.
            logger.exception("status query of server %s failed unexpectedly", previous.server_id)
            error = INTERNAL_ERROR
        else:
            runtime.failures = 0
            if status.map is not None:
                status = replace(status, map=catalog.load().named(previous.adapter_id, status.map))
            if not previous.online or _level(previous.status) != _level(status):
                runtime.look_at_settings()
            # Not based on ``previous``: an action may have changed the state meanwhile.
            runtime.state = replace(
                runtime.state,
                online=True,
                status=status,
                error=None,
                checked_at=now,
                last_seen_at=now,
            )
            if not runtime.maps_loaded:
                await self._load_maps(runtime)
            if status.map is not None:
                await self._announce_map(runtime, status.map)
            self._publish_if_changed(previous, runtime.state)
            return

        runtime.failures += 1
        runtime.state = replace(
            runtime.state, online=False, status=None, error=error, checked_at=now
        )
        self._publish_if_changed(previous, runtime.state)

    async def _announce_map(self, runtime: ServerRuntime, current: MapRef) -> None:
        """Report the current map for an image lookup, once per map change, and only a map
        the catalogue knows or the server lists: the name comes from the server's status,
        and a server that keeps reporting new names must not cause a lookup for each."""
        if self.on_map is None or current.key == runtime.announced_map:
            return
        runtime.announced_map = current.key
        adapter_id = runtime.state.adapter_id
        if catalog.load().name(adapter_id, current.key) is None:
            async with self._sessionmaker() as db:
                if (
                    await maps.find_map(db, runtime.state.server_id, current.key, any_case=True)
                    is None
                ):
                    return
        self.on_map(adapter_id, current)

    def maps_read(self, adapter_id: str, reported: Sequence[MapRef]) -> None:
        """A server's map list was read and stored: images for its maps are welcome."""
        if self.on_maps is not None:
            self.on_maps(adapter_id, reported)

    async def _load_maps(self, runtime: ServerRuntime) -> None:
        """Fetch the map list once after a server first answers. This also reveals whether
        the stored password works, which the status query cannot tell."""
        adapter = runtime.adapter
        runtime.maps_loaded = True
        if adapter is None or not adapter.supports(Capability.MAP_LIST):
            return
        server_id = runtime.state.server_id
        try:
            async with runtime.lock, asyncio.timeout(self._timeout):
                reported = await adapter.list_maps()
            async with self._sessionmaker() as db:
                await maps.replace_reported(db, server_id, reported, runtime.state.adapter_id)
                await db.commit()
        except AuthenticationError as exc:
            runtime.state = replace(runtime.state, control_error=i18n.message_of(exc))
        except TimeoutError:
            runtime.maps_loaded = False  # try again with the next successful poll
        except AdapterError as exc:
            runtime.state = replace(runtime.state, control_error=i18n.message_of(exc))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("loading the map list of server %s failed unexpectedly", server_id)
            runtime.state = replace(runtime.state, control_error=INTERNAL_ERROR)
        else:
            runtime.state = replace(runtime.state, control_error=None)
            runtime.announced_map = None  # the list changed: check the current map again
            self.maps_read(runtime.state.adapter_id, reported)
            # Adapters may learn from the map list (e.g. the names of game types); ask for
            # the status again right away, so pages do not wait a whole interval for that.
            runtime.wake.set()

    def _publish_if_changed(self, before: ServerState, after: ServerState) -> None:
        # checked_at changes with every poll; it alone is no news.
        if replace(before, checked_at=None, last_seen_at=None) != replace(
            after, checked_at=None, last_seen_at=None
        ):
            self._bus.publish(Event(SERVER_CHANGED, after.server_id))


def _level(status: ServerStatus | None) -> tuple[str, str] | None:
    """Map and game type, to notice that another level runs."""
    if status is None:
        return None
    return (status.map.key.lower() if status.map else "", status.game_type or "")
