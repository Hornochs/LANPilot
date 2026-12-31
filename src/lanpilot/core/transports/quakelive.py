"""The remote console of Quake Live: ZeroMQ over TCP, on a port of its own.

As measured (docs/games/quake.md, docs/protocols/quakelive.md):

* The first message of a client only announces it; it does not matter what it says. Every further
  message is a console command, and ``;`` separates several.
* Everything the console prints goes to all clients, line by line and in pieces, also what has
  nothing to do with the command: chat, players who come and go. Every command is announced by
  ``zmq RCON command from <name of the client>: <command>``. There is no end marker, so LANPilot
  lets the server print a word of its own behind each command.
* LANPilot keeps one connection open. The server writes the password into its console with every new
  one, and it hung for good after about a hundred of them within a quarter of a minute.
* A password that stands only in the configuration file counts for nothing: the console is then open
  to everybody (transports/zmtp.py refuses such a server).
"""

from __future__ import annotations

import asyncio
import secrets

from lanpilot.core.adapters import ServerUnreachableError
from lanpilot.core.transports.quake3 import MAX_RESPONSE_BYTES, Quake3Rcon
from lanpilot.core.transports.zmtp import DealerSocket
from lanpilot.i18n import M

USERNAME = "rcon"  # the server does not look at it
ANNOUNCEMENT = "zmq RCON command from "


class QuakeLiveRcon(Quake3Rcon):
    _socket: DealerSocket | None = None

    async def close(self) -> None:
        socket, self._socket = self._socket, None
        if socket is not None:
            await socket.close()

    async def _transmit(self, command: str, first_answer_seconds: float) -> list[bytes]:
        if self._socket is not None:
            answer = await self._ask(self._socket, command, first_answer_seconds)
            if answer is not None:
                return [answer]
            # The connection is gone, e.g. because the server has been started again.
            await self.close()
        self._socket = await self._connect()
        answer = await self._ask(self._socket, command, first_answer_seconds)
        if answer is None:
            await self.close()
            raise ServerUnreachableError(M("The server did not answer."))
        return [answer]

    async def _connect(self) -> DealerSocket:
        socket = await DealerSocket.connect(self._host, self._port, USERNAME, self._password)
        try:
            await socket.send(b"register")
            if await self._ask(socket, "echo", self._first_answer_seconds) is not None:
                return socket
        except BaseException:
            await socket.close()
            raise
        await socket.close()
        raise ServerUnreachableError(M("The server did not answer."))

    async def _ask(self, socket: DealerSocket, command: str, seconds: float) -> bytes | None:
        """What the server printed for ``command``; ``None`` if it has not taken it. A command it
        has taken is never sent again."""
        marker = f"lanpilot-{secrets.token_hex(8)}"
        text = ""
        try:
            # With a line end: the server puts the command into the same buffer as the game, and
            # without one the game's next command would be glued to it.
            await socket.send(f"{command}\n".encode())
            await socket.send(f"echo {marker}\n".encode())
            async with asyncio.timeout(seconds):
                while f"\n{marker}" not in text and len(text) < MAX_RESPONSE_BYTES:
                    text += (await socket.receive()).decode("utf-8", errors="replace")
        except (TimeoutError, ServerUnreachableError):
            if f"{ANNOUNCEMENT}{socket.identity}: {command}" not in text:
                return None
            await self.close()  # what is still to come must not end up in the next answer
        return own_output(text, socket.identity, marker).encode()

    @staticmethod
    def _parts(datagrams: list[bytes]) -> list[bytes]:
        return datagrams


def own_output(text: str, identity: str, marker: str) -> str:
    """What the server printed between a client's command and its marker, without the lines
    that announce commands."""
    text = text.partition(f"{ANNOUNCEMENT}{identity}: ")[2].partition("\n")[2]
    text = text.removeprefix("\n")  # the command's own line end
    lines = text.partition(f"\n{marker}")[0].split("\n")
    return "\n".join(line for line in lines if not line.startswith(ANNOUNCEMENT))
