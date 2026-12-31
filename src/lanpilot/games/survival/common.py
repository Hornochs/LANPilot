"""What the servers of survival games have in common.

There is one world per server and no command to load another one, so the world is the only entry of
the map list, and asking for the map list asks for the players, which shows whether the remote
control works. The server cannot start itself again: a restart is ending it, and only offered where
something else brings it back.

The status needs no password where the game has a query for it. If that does not answer (switched
off, blocked, or the server runs without Steam), the remote console is asked instead.
"""

from __future__ import annotations

import contextlib
import re
import time
from abc import abstractmethod
from collections.abc import Sequence
from ipaddress import IPv4Network
from typing import ClassVar, Protocol

from pydantic import Field

from lanpilot.core import discovery
from lanpilot.core.adapters import (
    AdapterError,
    CommandRejectedError,
    ConnectionSettings,
    DiscoveredServer,
    GameAdapter,
    MapRef,
    RestartMode,
    ServerStatus,
    ServerUnreachableError,
)
from lanpilot.core.transports import a2s
from lanpilot.i18n import M

WORLD = MapRef("world", name="World")
MAX_NAME_LENGTH = 100
MAX_REASON_LENGTH = 100
QUERY_TIMEOUT_SECONDS = 2.0
# After a query without an answer the console alone is asked for a while.
QUERY_PAUSE_SECONDS = 60.0
A2S_ANSWERS = (b"\xff\xff\xff\xffA", b"\xff\xff\xff\xffI")


class WorldConnection(ConnectionSettings):
    restarts_itself: bool = Field(
        default=False,
        title=M("The server is started again automatically when it ends"),
        description=M(
            "For example by systemd with Restart=always or by a start script with a loop. "
            "Only then may LANPilot restart it."
        ),
    )


def clean_reason(text: str, dropped: str = "") -> str:
    """A reason as one short printable line without the characters in ``dropped``."""
    kept = "".join(ch if ch.isprintable() else " " for ch in text if ch not in dropped)
    return " ".join(kept.split())[:MAX_REASON_LENGTH].strip()


def shown(text: object, fallback: str = "") -> str:
    """A text of the server for the user interface: printable and short."""
    return discovery.clean_text(text, MAX_NAME_LENGTH) or fallback


def number(value: object) -> float:
    """A number from a server's JSON; 0 for anything that is none, negative or absurd."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < 1e9:
        return 0.0
    return float(value)


async def find_by_a2s(
    adapter_id: str,
    folder: str,
    networks: Sequence[IPv4Network],
    wait: float,
    ports: Sequence[int],
) -> list[DiscoveredServer]:
    """Servers that answer the Steam query with the given game folder."""
    replies = await discovery.broadcast(networks, [(a2s.QUERY, port) for port in ports], wait)
    senders = {(item.host, item.port) for item in replies if item.data.startswith(A2S_ANSWERS)}

    async def look(host: str, port: int) -> DiscoveredServer | None:
        info = await a2s.query_info(host, port, QUERY_TIMEOUT_SECONDS)
        if info.folder != folder:
            return None
        return DiscoveredServer(adapter_id, host, port, name=discovery.clean_text(info.name))

    return await discovery.gather_found(look(host, port) for host, port in sorted(senders))


class WorldAdapter(GameAdapter):
    """Map list and restart. Subclasses implement ``list_players()`` and ``_stop()``."""

    family = "survival"

    async def list_maps(self) -> Sequence[MapRef]:
        await self.list_players()
        return [WORLD]

    async def restart(self, mode: RestartMode) -> None:
        if mode is not RestartMode.HARD:
            await super().restart(mode)
        assert isinstance(self.connection, WorldConnection)  # noqa: S101 - see connection_schema
        if not self.connection.restarts_itself:
            raise CommandRejectedError(
                M(
                    "Restarting is switched off for this server. Enable it in the server's "
                    "settings if the server is started again automatically when it ends."
                )
            )
        await self.list_players()  # raises if the remote control does not work
        await self._stop()

    @abstractmethod
    async def _stop(self) -> None:
        """Save the world and end the server."""


class Console(Protocol):
    async def execute(self, command: str) -> str: ...
    async def close(self) -> None: ...


class ConsoleAdapter(WorldAdapter):
    """A game with a query for the status and a remote console for the rest."""

    stop_command: ClassVar[str]
    #: What the server would read as a command that ends it, at the beginning of a line.
    ends_server: ClassVar[re.Pattern[str]]

    def __init__(self, connection: ConnectionSettings) -> None:
        super().__init__(connection)
        self._console = self._new_console()
        self._query_from = 0.0  # when the query may be tried again

    @abstractmethod
    def _new_console(self) -> Console: ...

    @abstractmethod
    async def _status_by_query(self) -> ServerStatus: ...

    @abstractmethod
    async def _status_by_console(self) -> ServerStatus: ...

    async def close(self) -> None:
        await self._console.close()

    async def query(self) -> ServerStatus:
        unreachable: ServerUnreachableError | None = None
        if time.monotonic() >= self._query_from:
            try:
                return await self._status_by_query()
            except ServerUnreachableError as exc:
                unreachable = exc
        try:
            status = await self._status_by_console()
        except AdapterError as exc:
            self._query_from = 0.0
            if unreachable is not None and isinstance(exc, ServerUnreachableError):
                raise unreachable from exc
            raise
        if unreachable is not None:
            self._query_from = time.monotonic() + QUERY_PAUSE_SECONDS
        return status

    async def console(self, command: str) -> str:
        if self.ends_server.match(command.strip()):
            raise CommandRejectedError(
                M(
                    "LANPilot does not end this server from the console. Use Restart, "
                    "which is offered only for servers that are started again automatically."
                )
            )
        return await self._console.execute(command.strip())

    async def _stop(self) -> None:
        # A fresh connection is never tried again, so the command is sent exactly once.
        console = self._new_console()
        try:
            with contextlib.suppress(ServerUnreachableError):
                await console.execute(self.stop_command)  # may close the connection instead
        finally:
            await console.close()
            await self.close()
