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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lanpilot import audit, i18n
from lanpilot.core import bots, catalog, maps, secrets, servers
from lanpilot.core.adapters import (
    AdapterError,
    AuthenticationError,
    BotOptions,
    BotSettings,
    Capability,
    GameAdapter,
    MapRef,
    ServerStatus,
)
from lanpilot.core.adapters.registry import AdapterRegistry
from lanpilot.core.events import SERVER_CHANGED, SERVERS_CHANGED, Event, EventBus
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
# Bots. A server may load its own bot settings with a map, so LANPilot looks at them after a
# map change or restart: with that status and with the next one, because some games (CS:GO)
# run their configuration while the map loads. It never looks at them with every status:
# game servers log remote commands, and on some games looking means joining.
BOT_CHECKS = 2
OWN_CHANGE_BOT_CHECKS = 3  # the first comes before the server has begun to load
BOT_ATTEMPTS = 2  # how often settings are set after one occasion before LANPilot gives up
BOT_ERRORS = 3
BOTS_TIMEOUT_SECONDS = 15.0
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
    checked_at: datetime | None = None
    last_seen_at: datetime | None = None

    @property
    def usable(self) -> bool:
        """Whether actions can be sent: configured correctly and enabled."""
        return self.enabled and bool(self.capabilities)

    def can(self, capability: Capability) -> bool:
        return capability in self.capabilities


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
    #: With how many more statuses to look at the bots, and what happened since the occasion.
    bot_checks: int = 0
    bot_attempts: int = 0
    bot_errors: int = 0

    def look_at_bots(self, checks: int = BOT_CHECKS) -> None:
        """A map was loaded, or the server is back: the bot settings may have changed."""
        self.bot_checks = checks
        self.bot_attempts = 0
        self.bot_errors = 0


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
            bot_options=adapter_class.bot_options,
            bots_wanted=bots.load(server.bots, adapter_class.bot_options),
        )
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

    # --- bots --------------------------------------------------------------------------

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
            runtime.look_at_bots()  # a map may have been loading when they were set
        state = replace(runtime.state, bots_wanted=wanted, bots_error=None)
        runtime.state = replace(state, bots=current) if current is not None else state
        self._bus.publish(Event(SERVER_CHANGED, server_id))

    def map_loads(self, server_id: int) -> None:
        """LANPilot has made the server load a map, maybe the same one again."""
        runtime = self._runtimes.get(server_id)
        if runtime is not None:
            runtime.look_at_bots(OWN_CHANGE_BOT_CHECKS)

    async def _check_bots(self, runtime: ServerRuntime) -> None:
        """After an occasion: read the bot settings, and set the ones LANPilot keeps in place
        again if the server has others."""
        adapter = runtime.adapter
        if (
            not runtime.bot_checks
            or not runtime.state.online
            or adapter is None
            or not adapter.supports(Capability.BOTS)
        ):
            return
        before = runtime.state
        set_again = False
        error: str | None = None
        try:
            async with runtime.lock, asyncio.timeout(BOTS_TIMEOUT_SECONDS):
                wanted = runtime.state.bots_wanted  # an operator may just have changed it
                current = await adapter.read_bots()
                runtime.state = replace(runtime.state, bots=current)
                if wanted is None or current == wanted:
                    runtime.bot_checks -= 1
                    runtime.state = replace(runtime.state, bots_error=None)
                elif runtime.bot_attempts < BOT_ATTEMPTS:
                    runtime.bot_attempts += 1
                    runtime.bot_checks = max(1, runtime.bot_checks - 1)
                    await adapter.set_bots(wanted)
                    set_again = True
                else:
                    error = M(
                        "The server does not keep the bot settings. LANPilot tries again after "
                        "the next map change."
                    )
        except AuthenticationError as exc:
            # The transports do not send a refused password again, and this does not ask twice.
            runtime.bot_checks = 0
            runtime.state = replace(runtime.state, control_error=i18n.message_of(exc))
        except (AdapterError, TimeoutError) as exc:
            runtime.bot_errors += 1
            if runtime.bot_errors >= BOT_ERRORS:
                reason = (
                    M("The server did not answer in time.")
                    if isinstance(exc, TimeoutError)
                    else i18n.message_of(exc)
                )
                error = M("LANPilot could not set the bots: {reason}", reason=reason)
        except Exception:
            logger.exception("checking the bots of server %s failed", before.server_id)
            error = INTERNAL_ERROR
        wanted = runtime.state.bots_wanted
        if error is not None:
            runtime.bot_checks = 0  # until the next occasion
            # No word about it if LANPilot only looked.
            runtime.state = replace(runtime.state, bots_error=error if wanted else None)
        self._publish_if_changed(before, runtime.state)
        if wanted is not None and (set_again or error is not None):
            try:
                await self._record_bots(runtime, wanted, error)
            except Exception:  # e.g. a locked database; it must not end the polling
                logger.exception("the audit entry for server %s was not written", before.server_id)

    async def _record_bots(
        self, runtime: ServerRuntime, wanted: BotSettings, error: str | None
    ) -> None:
        detail: dict[str, object] = {"server": runtime.state.name, **bots.describe(wanted)}
        if error is not None:
            detail["error"] = str(error)
        async with self._sessionmaker() as db:
            audit.record(
                db,
                action="server.restore_bots",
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
            await self._check_bots(runtime)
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
                runtime.look_at_bots()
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
                if await maps.find_map(db, runtime.state.server_id, current.key) is None:
                    return
        self.on_map(adapter_id, current)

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
