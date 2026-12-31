"""Simulators of the servers of ARK, Avorion, Conan Exiles, Project Zomboid, Palworld and Rust.

They behave like the measured servers (docs/games/survival.md, docs/protocols/survival.md):

* ``ArkSimulator``: the Steam query (UDP) and RCON, which reads one packet at a time, says so if a
  command has no answer, and "kicks" people who are not there.
* ``AvorionSimulator``: the status query of the game's LAN browser (UDP) and RCON.
* ``ConanSimulator``: the Steam query without a folder, and RCON whose answers carry the id of the
  packet before. With ``tired`` it refuses commands and logins.
* ``ZomboidSimulator``: the Steam query (UDP, off with ``steam=False``) and RCON, which answers in
  packets of 4086 bytes and sends nothing for an empty answer.
* ``PalworldSimulator``: the REST API.
* ``RustSimulator``: the Steam query and WebRcon. It hangs up on a wrong password without an HTTP
  answer, does not answer unknown commands, and mixes its log into everything.

Avorion and Zomboid call an empty command unknown and send an empty RESPONSE_VALUE packet twice.
A server that was told to stop "comes back" at once, as under a service manager.

    async with AvorionSimulator(password="secret") as server:
        adapter = AvorionAdapter(
            AvorionConnection(
                host="127.0.0.1",
                port=server.port,
                rcon_port=server.rcon_port,
                rcon_password=SecretStr("secret"),
            )
        )
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shlex
import struct
from abc import ABC, abstractmethod
from types import TracebackType
from typing import Self, cast

from aiohttp import BasicAuth, WSMsgType, web

AUTH, AUTH_RESPONSE, EXECCOMMAND, RESPONSE_VALUE = 3, 2, 2, 0
CHALLENGE = b"\x01\x02\x03\x04"
A2S_QUERY = b"\xff\xff\xff\xffTSource Engine Query\x00"


def a2s_info(
    name: str, map_name: str, folder: str, players: int, most: int, version: str, tags: str
) -> bytes:
    texts = b"".join(text.encode() + b"\x00" for text in (name, map_name, folder, folder.title()))
    return (
        b"\xff\xff\xff\xffI\x11"
        + texts
        + struct.pack("<HBBB", 0, players, most, 0)
        + b"dl\x01\x01"
        + version.encode()
        + b"\x00\x20"
        + tags.encode()
        + b"\x00"
    )


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, server: _Simulator) -> None:
        self.server = server
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        # No isinstance(): on Python 3.11 the transport is no DatagramTransport.
        self.transport = cast(asyncio.DatagramTransport, transport)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        answer = self.server.answer_query(data)
        if answer is not None and self.transport is not None:
            self.transport.sendto(answer, addr)


class _Simulator(ABC):
    def __init__(self, password: str, players: dict[str, str]) -> None:
        self.password = password
        #: Name -> the id the game uses.
        self.players = players
        self.max_players = 10
        #: Whether the status query answers.
        self.query = True
        self.kicked: dict[str, str] = {}
        self.banned: dict[str, str] = {}
        self.messages: list[str] = []
        self.commands: list[str] = []
        self.stops = 0
        self.bad_passwords = 0
        self.connections = 0
        self.port = 0
        self.rcon_port = 0
        self._udp: asyncio.DatagramTransport | None = None

    async def start(self) -> None:
        self.rcon_port = await self._serve()
        self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Udp(self), local_addr=("127.0.0.1", 0)
        )
        self.port = self._udp.get_extra_info("sockname")[1]

    async def stop(self) -> None:
        if self._udp is not None:
            self._udp.close()

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.stop()

    @abstractmethod
    async def _serve(self) -> int:
        """Start the remote control and return its port."""

    def answer_query(self, data: bytes) -> bytes | None:
        return None

    def remove(self, wanted: str, reason: str = "") -> str | None:
        """Throw out the player with this name or id; returns the name."""
        for name, number in self.players.items():
            if wanted in (name, number):
                del self.players[name]
                self.kicked[name] = reason
                return name
        return None


# --- RCON: Avorion and Project Zomboid ------------------------------------------------------


class RconSimulator(_Simulator):
    #: The body of the second packet that answers an end marker.
    mirror_body = b""
    #: Whether a command without output gets a packet.
    answers_empty = True
    #: Whether an empty packet of type 0 comes back, and an empty command is answered.
    mirrors = True
    #: Whether a second packet that arrives together with the first is dropped.
    one_at_a_time = False
    #: Whether an answer carries the id of the packet before, and type 2.
    previous_id = False
    #: Whether the server has had enough commands for now.
    tired = False
    TIRED = b"Too many commands, try again later."
    split_at = 1 << 20

    def __init__(self, password: str, players: dict[str, str]) -> None:
        super().__init__(password, players)
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def _serve(self) -> int:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        return int(self._server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        await super().stop()
        if self._server is not None:
            self._server.close()
        self.hang_up()

    def hang_up(self) -> None:
        for writer in list(self._writers):
            writer.close()

    @abstractmethod
    def run(self, command: str) -> str: ...

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.add(writer)
        logged_in = False
        stops = self.stops

        previous = 0

        def send(packet_id: int, packet_type: int, body: bytes = b"") -> None:
            if self.previous_id and packet_id != -1:
                packet_id, packet_type = previous, AUTH_RESPONSE
            data = struct.pack("<ii", packet_id, packet_type) + body + b"\x00\x00"
            writer.write(struct.pack("<i", len(data)) + data)

        try:
            while self.stops == stops:
                (size,) = struct.unpack("<i", await reader.readexactly(4))
                data = await reader.readexactly(size)
                if self.one_at_a_time:
                    with contextlib.suppress(TimeoutError):
                        async with asyncio.timeout(0.01):
                            await reader.read(1 << 16)
                packet_id, packet_type = struct.unpack_from("<ii", data)
                body = data[8:-2].decode(errors="replace")
                if self.previous_id and packet_type == AUTH and body == self.password:
                    if self.tired:
                        packet_id = previous = 42
                    logged_in = not self.tired
                    text = self.TIRED if self.tired else b"Authenticated."
                    send(packet_id, AUTH_RESPONSE, text)
                elif packet_type == AUTH:
                    logged_in = body == self.password
                    self.bad_passwords += not logged_in
                    if not self.previous_id:
                        send(packet_id, RESPONSE_VALUE)
                    send(packet_id if logged_in else -1, AUTH_RESPONSE)
                if not logged_in:
                    return
                if not self.mirrors and not body:
                    continue
                if packet_type == RESPONSE_VALUE:
                    send(packet_id, RESPONSE_VALUE)
                    send(packet_id, RESPONSE_VALUE, self.mirror_body)
                elif packet_type == EXECCOMMAND:
                    self.commands.append(body)
                    answer = self.run(body).encode()
                    if answer or self.answers_empty:
                        for start in range(0, max(len(answer), 1), self.split_at):
                            part = answer[start : start + self.split_at]
                            send(packet_id, RESPONSE_VALUE, part)
                await writer.drain()
                previous = packet_id
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()


class ArkSimulator(RconSimulator):
    mirrors = False
    one_at_a_time = True

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My ARK",
    ) -> None:
        """``players``: name -> Steam id."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.saves = 0

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        count, most = len(self.players), self.max_players
        tags = ",OWNINGID:90300000000000001,NUMOPENPUBCONN:8,LEGACY_i:0"
        title = f"{self.name} - (v361.7)"
        return a2s_info(title, "TheIsland", "ark_survival_evolved", count, most, "1.0.0.0", tags)

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        name = name.lower()
        if name == "listplayers":
            lines = [f"{at}. {who}, {key}" for at, (who, key) in enumerate(self.players.items())]
            return "\n" + "\n".join(lines) + " \n " if lines else "No Players Connected \n "
        if name in ("kickplayer", "banplayer"):
            gone = self.remove(rest)
            if name == "banplayer":
                self.banned[gone or rest] = ""
            return f"{rest} {'Banned' if name == 'banplayer' else 'Kicked'} \n "
        if name == "serverchat":
            self.messages.append(rest)
        elif name == "saveworld":
            self.saves += 1
            return "World Saved \n "
        elif name == "doexit":
            self.stops += 1
            return "Exiting... \n "
        return "Server received, But no response!! \n "


class AvorionSimulator(RconSimulator):
    mirror_body = b"\x00\x00\x00\x01\x00\x00\x00\x00"

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        description: str = "An Avorion Server",
    ) -> None:
        """``players``: name -> Steam id, "0" for somebody without Steam."""
        super().__init__(password, dict(players or {}))
        self.numbers = {name: str(number) for number, name in enumerate(self.players, 1)}
        self.description = description
        self.blacklist: list[str] = []
        self.whitelist: list[str] = []

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or len(data) < 36 or struct.unpack_from("<i", data, 20) != (6,):
            return None

        def text(value: str) -> bytes:
            return struct.pack("<i", len(value.encode())) + value.encode()

        payload = (
            struct.pack("<i", 8)
            + data[24:36]
            + text(f"{len(self.players)}/{self.max_players};{self.description};")
            + struct.pack("<QH", 90300000000000001, 27000)
            + text("192.0.2.77")
            + struct.pack("<HB", 27000, 1)
        )
        packet = struct.pack("<iiiii", 872596418, 0, 0, len(payload), 0) + payload
        return packet.ljust(1024, b"\x00")

    def run(self, command: str) -> str:
        try:
            name, *arguments = shlex.split(command.removeprefix("/"))
        except ValueError:
            return f"Could not parse command '{command}'\n"
        except IndexError:
            name, arguments = "", []
        if name == "players":
            return f"online players ({len(self.players)}):\n" + ", ".join(self.players)
        if name == "playerinfo" and arguments == ["-s", "-i"]:
            lines = [
                f"{steam} {self.numbers[item]} {item} " for item, steam in self.players.items()
            ]
            return "\n".join([*lines, ""])
        if name == "kick" and arguments:
            wanted = next((n for n, i in self.numbers.items() if i == arguments[0]), arguments[0])
            gone = self.remove(wanted)
            return f"{gone} has been kicked.\n" if gone else f"Player {wanted} is not online.\n"
        if name in ("blacklist", "whitelist") and arguments[1:2] == ["--id"]:
            entries = self.blacklist if name == "blacklist" else self.whitelist
            title, known = name.title(), arguments[2] in entries
            if arguments[0] == "-a":
                entries.append(arguments[2])
                return f"User '' added to {title}\n"
            if known:
                entries.remove(arguments[2])
            return f"User '' {'removed from' if known else 'not on'} {title}\n"
        if name == "say":
            self.messages.append(" ".join(arguments))
            return "\n"
        if name == "help":
            return (
                "/ban: Ban a player from the server\n/kick: Kick a player from the server\n"
                "/stop: Stops the server\n/w: Send a private message to a player\n"
            )
        if name == "stop":
            self.stops += 1
            return "\n"
        return f'Unknown command: "{name}". To see all available commands type "/help"\n'


class ConanSimulator(RconSimulator):
    mirrors = False
    one_at_a_time = True
    previous_id = True

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, tuple[str, str]] | None = None,
        name: str = "My Conan",
    ) -> None:
        """``players``: name of the character -> name and id of the account."""
        people = dict(players or {})
        super().__init__(password, {who: key for who, (_, key) in people.items()})
        self.accounts = {who: account for who, (account, _) in people.items()}
        self.name = name

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        texts = f"{self.name}\0ConanSandbox\0\0Conan Exiles\0".encode()
        counts = struct.pack("<HBBB", 0, len(self.players), self.max_players, 0)
        return b"\xff\xff\xff\xffI\x02" + texts + counts + b"dl\x00\x00\x00\x00"

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        name = name.lower()
        if self.tired:
            return self.TIRED.decode()
        if name == "listplayers":
            heading = ("Char name", "Player name", "User ID", "Platform ID", "Platform Name")
            rows = [
                (who, self.accounts[who], key, "76561197960265729", "Steam")
                for who, key in self.players.items()
            ]
            widths = [max(map(len, column)) for column in zip(heading, *rows, strict=True)]
            return "".join(
                f"{number:>3} | " + " | ".join(map(str.ljust, row, widths)) + "\n"
                for number, row in zip(
                    ("Idx", *map(str, range(99))), (heading, *rows), strict=False
                )
            )
        if name in ("kickplayer", "banplayer") and rest.startswith("userid "):
            _, wanted, *reason = rest.split(" ", 2)
            gone = self.remove(wanted, "".join(reason))
            if gone is None:
                return f"No player with user id {wanted}."
            if name == "banplayer":
                self.banned[gone] = "".join(reason)
            return f"Successfully executed: {name}"
        if name == "broadcast":
            self.messages.append(rest)
            return "Message has been broadcast."
        if name == "help":
            return (
                "Commands:\n\tShutdown\n\t\tUsage: shutdown\n\trestart\n\t\tUsage: restart\n"
                "\tlistplayers\n\t\tUsage: listplayers\n\tBanPlayer\n\t\tUsage: banplayer "
                "(index|name|userid|platformid|player) <identification> <message>"
            )
        if name == "shutdown":
            self.stops += 1
            return "Successfully executed: shutdown"
        return "Couldn't find the command: " + name + '. Try "help"'


class ZomboidSimulator(RconSimulator):
    answers_empty = False
    split_at = 4086

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: tuple[str, ...] = (),
        name: str = "My Zomboid Server",
        steam: bool = True,
    ) -> None:
        super().__init__(password, {player: player for player in players})
        self.name = name
        self.query = steam
        self.protected: set[str] = set()

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        if data[len(A2S_QUERY) :] != CHALLENGE:
            return b"\xff\xff\xff\xffA" + CHALLENGE
        count, most = len(self.players), self.max_players
        tags = "hidden;vanilla;pvp;VERSION:42.23.0"
        return a2s_info(self.name, "Muldraugh, KY", "zomboid", count, most, "1.0.0.0", tags)

    def run(self, command: str) -> str:
        # How the server splits: words, or whatever stands between two quotes.
        words = [
            word.replace('"', "")
            for word in re.findall(r"([^\"]\S*|\".*?\")\s*", command, re.IGNORECASE)
        ]
        name, arguments = words[0].lower() if words else "", words[1:]
        if name == "players":
            lines = "".join(f"-{player}\n" for player in self.players)
            return f"Players connected ({len(self.players)}): \n{lines}"
        if name in ("kick", "kickuser", "banuser") and (
            len(arguments) == 1 or (len(arguments) == 3 and arguments[1] == "-r")
        ):
            reason = arguments[2] if len(arguments) == 3 else ""
            ban = name == "banuser"
            if arguments[0] in self.protected:
                return f"This user can't be {'banned' if ban else 'kicked'}."
            gone = self.remove(arguments[0], reason)
            if ban:
                self.banned[arguments[0]] = reason
                return f"System banned user {arguments[0]}"
            return f"User {arguments[0]} {'kicked.' if gone else 'doesn' + chr(39) + 't exist.'}"
        if name == "servermsg" and len(arguments) == 1:
            self.messages.append(arguments[0])
            return "Message sent."
        if name == "showoptions":
            return (
                "List of Server Options:\n* Map=Muldraugh, KY\n"
                f"* MaxPlayers={self.max_players}\n* PublicName={self.name}\n* Mods=\n"
                "* ServerWelcomeMessage=Welcome! <LINE> MaxPlayers=99"
            )
        if name == "help":
            return (
                "List of server commands : \n* additem : Give an item to a player. "
                + "x" * 4100
                + "\n"
                "* createhorde2 : UI_ServerOptionDesc_CreateHorde2\n"
                '* kick : Kick a user. Use: /kickuser "username" -r "reason"\n'
                "* quit : Save and quit the server"
            )
        if re.match(r"quit\b", command, re.IGNORECASE):
            self.stops += 1
            return "Quit"
        return f"Unknown command {command}"


# --- HTTP: Palworld and Rust ----------------------------------------------------------------


class _WebSimulator(_Simulator):
    def __init__(self, password: str, players: dict[str, str]) -> None:
        super().__init__(password, players)
        self._runner: web.ServerRunner | None = None

    async def _serve(self) -> int:
        self._runner = web.ServerRunner(web.Server(self._handle), shutdown_timeout=0.1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        return int(self._runner.addresses[0][1])

    async def stop(self) -> None:
        await super().stop()
        if self._runner is not None:
            await self._runner.cleanup()

    @abstractmethod
    async def _handle(self, request: web.BaseRequest) -> web.StreamResponse: ...


class PalworldSimulator(_WebSimulator):
    """``players``: name -> user id. ``rcon_port`` is the port of the REST API."""

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "Default Palworld Server",
    ) -> None:
        super().__init__(password, dict(players or {}))
        self.name = name
        self.saves = 0
        #: Answers that replace the usual ones, by the last part of the address.
        self.raw: dict[str, bytes] = {}

    async def _handle(self, request: web.BaseRequest) -> web.StreamResponse:
        name = request.path.removeprefix("/v1/api/")
        try:
            login = BasicAuth.decode(request.headers.get("Authorization", ""), encoding="utf-8")
        except ValueError:
            login = BasicAuth("")
        if (login.login.lower(), login.password) != ("admin", self.password):
            self.bad_passwords += 1
            return web.Response(status=401, text="Unauthorized")
        if request.method == "GET":
            return web.Response(body=self._read(name), content_type="application/json")
        self.commands.append(name)
        values = json.loads(await request.read() or b"{}")
        done = self._write(name, values)
        return web.Response(status=200 if done else 400, text="" if done else "Bad Request")

    def _read(self, name: str) -> bytes:
        if name in self.raw:
            return self.raw[name]
        players = [
            {
                "name": player,
                "accountName": player.lower(),
                "playerId": "AFAFD830000000000000000000000000",
                "userId": user,
                "ip": "192.0.2.5",
                "ping": 12.6,
                "level": 7,
            }
            for player, user in self.players.items()
        ]
        answers: dict[str, object] = {
            "info": {"version": "v1.1.1.106792", "servername": self.name, "description": ""},
            "metrics": {
                "currentplayernum": len(self.players),
                "serverfps": 58,
                "serverframetime": 17.25,
                "days": 3,
                "maxplayernum": self.max_players,
            },
            "players": {"players": players},
        }
        return json.dumps(answers[name], indent="\t").encode()

    def _write(self, name: str, values: dict[str, object]) -> bool:
        text = str(values.get("message", ""))
        if name == "announce" and text:
            self.messages.append(text)
        elif name == "save":
            self.saves += 1
        elif name == "shutdown" and isinstance(values.get("waittime"), int):
            self.stops += 1
        elif name in ("kick", "ban"):
            user = str(values.get("userid", ""))
            gone = self.remove(user, text)
            if name == "ban" and user.startswith("steam_"):
                self.banned[user] = text
                return True
            return gone is not None
        else:
            return False
        return True


class RustSimulator(_WebSimulator):
    """``players``: name -> Steam id."""

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My Rust Server",
    ) -> None:
        super().__init__(password, dict(players or {}))
        self.name = name
        #: What the server sends to every client before an answer.
        self.log = "Saving complete"
        #: Answers that replace the usual ones, by command.
        self.raw: dict[str, tuple[str, ...]] = {}

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        if data[len(A2S_QUERY) :] != CHALLENGE:
            return b"\xff\xff\xff\xffA" + CHALLENGE
        count, most = len(self.players), self.max_players
        tags = "mp10,cp0,ptrak,qp0,v2638,gmvanilla"
        return a2s_info(self.name, "Procedural Map", "rust", count, most, "2638", tags)

    async def _handle(self, request: web.BaseRequest) -> web.StreamResponse:
        if request.raw_path != f"/{self.password}":
            self.bad_passwords += 1
            if request.transport is not None:
                request.transport.close()
            return web.Response()
        self.connections += 1
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            if message.type is not WSMsgType.TEXT:
                break
            asked = json.loads(message.data)
            await self._send(socket, 0, self.log)
            for answer in self.run(asked["Message"]):
                await self._send(socket, asked["Identifier"], answer)
            if self.stops and asked["Message"] == "quit":
                await socket.close()
        return socket

    async def _send(self, socket: web.WebSocketResponse, number: int, text: str) -> None:
        if not socket.closed:
            answer = {"Message": text, "Identifier": number, "Type": "Generic", "Stacktrace": ""}
            await socket.send_str(json.dumps(answer, indent=2))

    def run(self, command: str) -> tuple[str, ...]:
        name, _, rest = command.partition(" ")
        if command != "version":  # the marker behind every command
            self.commands.append(command)
        if command in self.raw:
            return self.raw[command]
        if name == "version":
            return ("Protocol: 2638.291.1\nBranch: release",)
        if name == "serverinfo":
            info = {
                "Hostname": self.name,
                "MaxPlayers": self.max_players,
                "Players": len(self.players),
                "Map": "Procedural Map",
                "Framerate": 230.0,
            }
            return (json.dumps(info, indent=2),)
        if name == "playerlist":
            found = [
                {"SteamID": steam, "DisplayName": player, "Ping": 23, "Address": "192.0.2.5:5000"}
                for player, steam in self.players.items()
            ]
            return (json.dumps(found, indent=2),)
        if name in ("kick", "ban"):
            wanted, *reasons = shlex.split(rest)
            gone = self.remove(wanted, " ".join(reasons))
            if gone is None:
                return ("Player not found",)
            if name == "ban":
                self.banned[wanted] = " ".join(reasons)
                return (f"Kickbanned User: {wanted} - {gone}",)
            return (f"Kicked: {gone}",)
        if name == "say":
            self.messages.append(rest)
            return ("",)
        if name == "save":
            return ("Saved 745 ents.", "Saving complete", "")
        if name == "quit":
            self.stops += 1
            return ()
        if command == "find .":
            return (
                "Variables:\n"
                " nexus.secretkey  (Generated) Shared secret key (must match) (hidden-key)\n"
                " server.hostname          (Generated) Server name (My (own) server)\n"
                " server.maxplayers  (10)\n"
                "\nCommands:\n"
                " global.kick(  ) (Generated) Kicks the player (with a reason)\n"
                " global.quit(  ) (Generated) Quits the application\n"
                " server.save(  ) Force save the current game\n",
            )
        return ()
