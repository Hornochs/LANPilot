# Avorion, Project Zomboid, Palworld, Rust

Measured on 2026-12-31 on Linux: Avorion 2.6, Project Zomboid 42.23.0, Palworld 1.1.1 (`v1.1.1.106792`), Rust 2638. **No
players were on the servers**, because all four games need an account that owns them. What a list with players looks like was
read in the servers' programs or in the maker's documentation, and says so.

| Game | Status without a password | Remote control |
|---|---|---|
| Avorion | its own query, UDP 27003 (`--query-port`) | Source RCON, TCP 27015 (`rconPort`) |
| Project Zomboid | A2S on the game port, UDP 16261 | Source RCON, TCP 27015 (`RCONPort`) |
| Palworld | – | REST API, TCP 8212 (`RESTAPIPort`); Source RCON, TCP 25575, deprecated |
| Rust | A2S on its own port, UDP 28017 (`server.queryport`) | WebRcon (WebSocket), TCP 28016 (`rcon.port`) |

All passwords travel in clear text.

## Avorion

### Status query (UDP 27003)

This is what the game's LAN browser asks. Nothing about it is documented; the layout comes from the server's program and was
confirmed on the running server. All numbers are little-endian. A packet is five int32 and the payload:

| Bytes | Meaning |
|---|---|
| 0–3 | sender: 0 in a question, a number the server made up in an answer |
| 4–7 | 0 |
| 8–11 | kind, 0 here |
| 12–15 | length of the payload, at most 1004 |
| 16–19 | 0 |

The server fills its packets with zeros up to 1024 bytes. A question of 36 bytes is enough.

```
> 00000000 00000000 00000000 10000000 00000000    head: 16 bytes follow
  06000000 D2040000 0000000000404C40              6 = "who is there?", any number, any float64 (56.5)
< C2C30234 00000000 00000000 49000000 00000000    head: 73 bytes follow
  08000000 D2040000 0000000000404C40              8 = answer, the number and the float64 from the question
  17000000 "0/10;An Avorion Server;"              text behind its length: players/most;description;
  1B90D02021D04001                                Steam id of the server (uint64)
  A46A                                            game port, 27300
  0A000000 "192.0.2.77" A46A                      public address and port
  01                                              1: a password is needed to join
```

- **Search in the LAN: works as a broadcast** to UDP 27003. The answer comes from port 27003.
- The text has the `description` from `server.ini`, not the `name`. It may contain semicolons; only the last one is the end.
- **The address is the public one of the network the server stands in.** Do not show or pass it on.
- `--steam-query-port` (27020) is an A2S port, but nothing answered there with `isListed=false`. Whether it does with
  `isListed=true` was not tried, because that puts the server on the public list.
- A payload that begins with int32 10 is a request to shut down, which the server takes only from 127.0.0.1.
- Nothing left the network in seven minutes with `isListed=false` except one connection to Steam (TCP 27019).

opengsq does not know this query.

### RCON

- The login is answered with an empty packet of type 0 and one of type 2, id -1 if the password is wrong; then the connection closes.
- One packet per answer, however long (`/help` has 2126 bytes). Commands work with and without `/`.
- An empty command is answered with `Unknown command: ""`, so it is no good end marker. An empty packet of type 0 comes back twice,
  first empty, then with the body `00 00 00 01 00 00 00 00`, and after the answers to earlier commands. Other types: the connection closes.
- Packets of 5000 bytes: the connection closes. 1000 bytes were fine.

| Command | Answer |
|---|---|
| `/players` | `online players (0):\n`, then the names, joined with `, ` (read in the program) |
| `/playerinfo -s -i` | a line `<Steam id> <number> <name> ` per player who is online (read in the program); `-o` adds the others |
| `/kick <name, number or Steam id>` | `Player 76561197960265729 is not online.` |
| `/blacklist -a --id <Steam id>` | `User '' added to Blacklist`; `-r` removes, `-c` checks, `-l` lists only names |
| `/ban <name>` | `Player x not found.` – also for Steam ids |
| `/say <text>` | empty line. Double quotes group words; one alone gives `Could not parse command` |
| `/status` | load and update times, and **writes `profiling_stats.txt` into the server's folder every time** |
| `/stop [seconds] [message]` | empty line, the server saves and ends. `/stop x` ends it at once |

`server.ini` is written again when the server ends: change it while the server is stopped.

## Project Zomboid

### Status

A2S_INFO on the game port with a challenge, as on Source servers, also as a broadcast. A question to `UDPPort` (16262) is
answered from 16261.

```
< FF FF FF FF 49 11 "LANPilot test" 00 "Muldraugh, KY" 00 "zomboid" 00 "Project Zomboid" 00 00 00 00 10 00 64 6C 01 01
  "1.0.0.0" 00 B1 …  "hidden;vanilla;pvp;VERSION:42.23.0" 00 …
```

- Tell it by the folder `zomboid`; the app id in the answer is 0, the long one at the end 108600. The version is only in the tags; `hidden`
  means `Public=false`.
- A2S_RULES has `description`, `modCount`, `mods`, `open`, `public`, `pvp`, `version`.
- A server that is started with `-nosteam` has no A2S.
- opengsq reads it with `Source`.
- With `Public=false` and `UPnP=false`, recorded for seven minutes: one connection to Steam (TCP), three packets to Steam's relays (UDP
  27046, 27051). `UPnP=true` is the default and asks the router to open the ports.

### RCON

- Login as on Avorion. At most five connections; more are closed at once. Packets must be 10 to 4096 bytes long.
- Commands run on the main thread, which takes about 0.1 seconds. Answers are cut into packets of 4086 bytes of UTF-8, in the middle of a
  character if need be. **An empty answer sends no packet at all.**
- An empty packet of type 0 comes back twice, empty both times, after the answers to earlier commands: a good end marker. An empty command is
  answered with `Unknown command `. Other types are ignored.
- Words are split at spaces, except between double quotes; a quote cannot be written. No `/` in front.

| Command | Answer |
|---|---|
| `players` | `Players connected (0): \n`, then `-<name>\n` per player (read in the program; up to four per connection) |
| `kickuser "<name>" -r "<reason>"` | `User x doesn't exist.`; in the program also `User x kicked.` and `This user can't be kicked.` |
| `banuser "<name>" -r "<reason>"` | `System banned user x`, whether the user exists or not; `unbanuser "<name>"` lifts it |
| `servermsg "<text>"` | `Message sent.` |
| `showoptions` | `List of Server Options:\n`, then `* PublicName=…`, `* MaxPlayers=…`, `* Map=…`; passwords are left out |
| `help` | `* name : text`, in the language of the server's system |
| `quit` | `Quit`; the server saves and ends |

## Palworld

HTTP with JSON, basic authentication with the user `admin` (in any case) and `AdminPassword`. The maker's documentation:
<https://docs.palworldgame.com/category/rest-api>. Everything is below `/v1/api/`.

```
> GET /v1/api/info
< {"version": "v1.1.1.106792", "servername": "LANPilot test", "description": "", "worldguid": "…"}
> GET /v1/api/metrics
< {"currentplayernum": 0, "serverfps": 58, "serverfpsaverage": 59.49, "serverframetime": 17.23, "days": 0,
   "maxplayernum": 8, "basecampnum": 0, "uptime": 41}
> GET /v1/api/players
< {"players": []}
> POST /v1/api/announce {"message": "Hello"}
< 200, empty
```

- A player has `name`, `accountName`, `playerId`, `userId` (`steam_7656…`), `ip`, `ping`, `location_x`, `location_y`, `level`,
  `building_count` (documentation).
- `kick`, `ban` (`userid`, `message`) and `unban` (`userid`): 400 `Bad Request` for a kick of somebody who is not there. **`ban` of a
  Steam id that never played is accepted** and stays until `unban`.
- `save` needs no body. `shutdown` needs `waittime` of at least 1 (seconds), and takes `message`; it ended the server two seconds later. `stop` ends it at once (documentation).
- `settings` lists the configuration without the passwords, `game-data` is switched off by default (404).
- Wrong password: 401 `Unauthorized`. Ten in a row changed nothing. Unknown addresses: 404 with an error of Unreal Engine's.
- The server writes a log line for every request.
- **No search in the LAN**: nothing answered on the port of `-queryport` without `-publiclobby`, which puts the server on the public list.
- The program sends reports to its maker's error service (Sentry) as long as it runs; no switch for it was found.
- opengsq has `Palworld`, which reads name and players this way.

RCON (`RCONEnabled=True`) is deprecated and worse: all answers have id 0, only the first of several packets that arrive together is
read, a command that arrives in pieces gets no answer, and `Broadcast Hello world` shows `Hello`.

## Rust

### Status

A2S_INFO with a challenge, on a **port of its own**: `server.queryport`, by default 28017; 0 means the game port. It works as a broadcast. The
folder is `rust`, the app id 0, the long one at the end 252490. The tags have more: `mp5` most players, `cp0` players, `qp0` waiting,
`v2638` version, `gmvanilla` game mode. A2S_RULES has `fps`, `uptime`, `world.seed`, `world.size` and the addresses of the map and its picture, which the server
**uploads to its maker** when it has made a new map.

opengsq reads it with `Source`.

### WebRcon

JSON over a WebSocket; the password is the path.

```
> GET /<password>  with the usual WebSocket headers
> {"Identifier": 2, "Message": "playerlist", "Name": "LANPilot"}
< {"Message": "[]", "Identifier": 2, "Type": "Generic", "Stacktrace": ""}
```

- **A wrong password: the server closes the connection without an HTTP answer.** After five of them the address is banned for 300
  seconds (`rcon.maxpasswordfailures`, `rcon.banduration`), also with the right password (read in the program). Beware of HTTP libraries that repeat a request in that case: aiohttp does.
- The path is compared as it was sent, nothing is decoded: percent signs would have to be in the password itself.
- With passwords like `password`, `changeme` or none the server switches RCON off (read in the program).
- Every client also gets the log (`Identifier` 0) and the chat (`Identifier` -1, `Type` `Chat`, `Message` another JSON object).
- Answers carry the number of the command, in the order of the commands. Usually it is one; `save` sends four, `echo` two.
  **A command the server does not know gets no answer.** Sending `version` behind every command shows where an answer ends.
- Text that is not JSON closes the connection. While the server makes a map, connections are accepted, but answers take minutes.

| Command | Answer |
|---|---|
| `serverinfo` | JSON: `Hostname`, `MaxPlayers`, `Players`, `Queued`, `Joining`, `Map`, `Framerate`, `Memory`, `Uptime`, `Version` … |
| `playerlist` | JSON list: `SteamID` (text), `OwnerSteamID`, `DisplayName`, `Ping`, `Address`, `EntityId`, `ConnectedSeconds`, `ViolationLevel`, `Health`, `Position`, `IsMuted`, `TeamID` (read in the program) |
| `kick <Steam id> "<reason>"` | `Player not found`; in the program also `Kicked: <name>` |
| `ban <Steam id> "<reason>"` | the same; only for players who are there, saved at once. `banid <Steam id> "<name>" "<reason>"` bans anybody, `unban <Steam id>` lifts it |
| `say <text>` | empty; everything behind the space is the text, quotes and semicolons included |
| `find .` | all variables and commands, 290 KB. **Every variable with its value, secrets for other services included** |
| `quit` | none; the server throws everybody out, saves and ends. `restart <seconds> "<reason>"` counts down first |
