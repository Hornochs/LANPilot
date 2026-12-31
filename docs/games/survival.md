# Survival games: ARK, Avorion, Conan Exiles, HumanitZ, Palworld, Project Zomboid, Rust, Soulmask

| Game | Adapter | State |
|---|---|---|
| ARK: Survival Evolved | `ark` | implemented, verified against a real server without players |
| Avorion | `avorion` | implemented, verified against a real server without players |
| Conan Exiles | `conan` | implemented, verified against a real server without players |
| HumanitZ | `humanitz` | implemented, verified against a real server without players |
| Palworld | `palworld` | implemented, verified against a real server without players |
| Project Zomboid | `zomboid` | implemented, verified against a real server without players |
| Rust | `rust` | implemented, verified against a real server without players |
| Soulmask | `soulmask` | implemented, verified against a real server without players |

Measured on 2026-12-31 on Linux: ARK 361.7, Avorion 2.6, Conan Exiles (Enhanced, Unreal Engine 5), Palworld 1.1.1, Project Zomboid 42.23.0, Rust 2638, HumanitZ (build 50), Soulmask 1.1.15. Bytes and examples:
[../protocols/survival.md](../protocols/survival.md).

**Not tried: everything that needs a player on the server.** The games need an account that owns them. How the list of players looks was read in the
servers' programs (ARK, Avorion, Conan Exiles, HumanitZ, Project Zomboid, Rust, Soulmask) or in the documentation (Palworld); kick and ban were only tried on
people who were not there.

## What they have in common

- **One world per server** and no command to load another one. The world is the only entry of the map list, which shows whether the
  remote control works, and which can carry a picture of your own. No game types, bots, limits or map rotation.
- **Restart** ends the server. Tick "The server is started again automatically when it ends" in LANPilot only if something starts it
  again: systemd with `Restart=always`, a container's restart policy or a loop:

  ```bash
  while true; do ./start-server.sh; sleep 5; done
  ```

  Measured with such a loop on a slow machine: Avorion was back after 14 seconds, Palworld after 38, Project Zomboid after three
  minutes, Rust after 36 seconds, ARK after four minutes, Conan Exiles after six, HumanitZ after 48 seconds, Soulmask after five. LANPilot does not end the server from the console.
- **Status without a password** on all but Palworld and HumanitZ. If the query does not answer, LANPilot asks the remote console instead,
  and tries the query again after a minute.
- The passwords travel in clear text, and the remote control has full power over the server: keep its port away from the players' network
  if you can.

## ARK: Survival Evolved

`GameUserSettings.ini`, section `[ServerSettings]`, then restart the server:

```
RCONEnabled=True
RCONPort=27020
ServerAdminPassword=<password>
```

- LANPilot asks UDP 27015 for the status, the port of `-QueryPort`.
- **The server says "Kicked" and "Banned" for anybody**, there or not. LANPilot looks into the list of players first. Lift a ban with
  `UnbanPlayer <id>` in the console. The game takes no reasons.
- **Message** in the chat (`ServerChat`). Letters outside ASCII arrive broken, so LANPilot writes ä as ae and leaves out what has no
  such spelling. `Broadcast` opens a window that everybody has to close; it is left to the console.
- **Restart:** LANPilot saves the world, then ends the server.
- **Memory:** 5 GB on an empty island, and three minutes to start.
- There is no LAN mode: the server reports to Steam, so give it a password (`ServerPassword`).
- **LAN scan:** the Steam query as a broadcast to UDP 27015. The test server was found.
- ARK: Survival Ascended has no server for Linux and was not tried.

## Avorion

`server.ini` in the galaxy's folder, **while the server is stopped** (it writes the file again when it ends):

```
rconIp=0.0.0.0
rconPassword=<password>
rconPort=27015
```

- LANPilot asks UDP 27003 for the status, the port of the game's LAN browser. It is another one only if the server starts with `--query-port`.
- **The name in LANPilot is the `description`** from `server.ini`: the server does not tell its `name`.
- `isListed=false` keeps the server off the public list. `backups=true`, the default, writes backups to `~/.avorion` of the server's user.
- **Ban** puts the player's Steam id on the blacklist, takes it off the whitelist and throws the player out. Players without Steam have no
  ban button. Lift a ban with `/blacklist -r --id <Steam id>` in the console. The game takes no reasons.
- **Message:** backslashes become `/`, because they start a color, and `"` becomes `'`.
- LANPilot shows no load: `/status` has it, but writes a file on the server every time.
- **LAN scan:** broadcast to UDP 27003. The test server was found.

## Conan Exiles

`ConanSandbox/Saved/Config/LinuxServer/Game.ini`, then restart the server:

```
[RconPlugin]
RconEnabled=1
RconPassword=<password>
RconPort=25575
```

- LANPilot asks UDP 27015 for the status, the port of `-QueryPort`. It calls every server open, also one with a password, so LANPilot shows
  nothing about it.
- **About one command per second.** After 122 commands in 74 seconds the server refused commands and logins for a while; `RconMaxKarma=60`
  is the limit. LANPilot says so, and the status goes on without the console.
- **Kick and ban** by the user id of the game's service, with a reason. Lift a ban with `unbanplayer <id>` in the console.
- **Message** with `broadcast`.
- **Restart:** LANPilot sends `shutdown`. The server needed five minutes to end on a machine that was short of memory, and accepted logins without
  answering in that time. The command `restart` ends it too; LANPilot refuses both in the console.
- **`sql` in the console** works on the world's database: a wrong command destroys the world.
- **Memory:** 8.5 GB on an empty world.
- There is no LAN mode: the server reports to its maker, so give it a password (`ServerPassword` in `ServerSettings.ini`).
- **LAN scan:** the Steam query as a broadcast to UDP 27015, told by the title of the game. The test server was found.

## HumanitZ

`GameServerSettings.ini` next to the server's program, then restart the server:

```
RCONEnabled=true
RConPort=8888
RCONPass="<password>"
```

- There is **no status query**: the server registers with Epic's service only. LANPilot reads everything over RCON, does not know the highest number of
  players, and the LAN scan does not find the server.
- **Load:** the server's frames per second. An empty server stands still and then shows thousands.
- **Status** also has the season, the weather and the time in the game.
- **Kick and ban** by the player's id; the game takes no reasons. A name that contains something like a second id gets no buttons. Lift a ban with
  `unban <id>` in the console, `fetchbanned` shows them.
- **Message** with `admin`; `<` and `>` become brackets, because they start formatting.
- **Restart:** LANPilot saves the world, then sends `shutdown`. `RestartNow` was answered with "Restart requested!" on an empty server and did
  nothing. LANPilot refuses both in the console.
- **Console:** the server does not answer commands it does not know; LANPilot says so after five seconds.
- There is no LAN mode: the server reports to its maker. Give it a password (`Password`); `SearchID` is what players look for.
- **Memory:** 4 GB after the start, 2 GB later.

## Palworld

`PalWorldSettings.ini`, then restart the server:

```
AdminPassword="<password>",RESTAPIEnabled=True,RESTAPIPort=8212
```

- LANPilot uses the REST API. RCON is deprecated by the maker, and cuts messages at the first space.
- There is **no console** and **no LAN scan**: the API has no free commands, and nothing on the server answers a broadcast.
- **Load:** frames per second and milliseconds per frame. An idle server shows about 60 and 17.
- **Restart:** LANPilot saves the world, then lets the server count down from three seconds with the message "The server restarts."
- Lifting a ban: `unban` in the API, or the ban list in the server's `Saved` folder. LANPilot has no button for it.
- The server writes a line into its log for every question, so for every status.
- The program was started on a CPU without AVX.

## Project Zomboid

`~/Zomboid/Server/<name>.ini`, then restart the server:

```
RCONPort=27015
RCONPassword=<password>
UPnP=false
```

- `UPnP=true` is the default and asks the router to open the ports: switch it off at a LAN party.
- A server started with `-nosteam` has no status query; LANPilot then reads name, maximum and map over RCON (tried), and the LAN scan does not find it.
- **Kick and ban** by name, with a reason. Names with a double quote cannot be sent and get no buttons. A ban is for the user name; lift it
  with `unbanuser "<name>"`. Administrators can be protected against both.
- **Message to everyone** with `servermsg`; `"` becomes `'`.
- The **command list** is the server's own `help`, in the language of the server's system.
- `RCONPort` has the same default as the game port of Source servers.
- **LAN scan:** the Steam query as a broadcast to UDP 16261. The test server was found.

## Rust

Start parameters: `+rcon.web 1 +rcon.port 28016 +rcon.password <password>`.

- **The password is part of an address.** Use letters, digits and simple punctuation, no spaces, `/`, `?`, `#` or `%`. The server switches RCON
  off for passwords like `password` or `changeme`.
- **After five wrong passwords the server bans the address for five minutes**, even with the right one (read in the server's program). LANPilot tries a refused
  password again only after ten minutes. If the right password is refused, wait five minutes, then save the server's settings in LANPilot again.
- The **query port** is 28017 unless `server.queryport` is set; with 0 it is the game port.
- **Load:** the server's frames per second, from `serverinfo`.
- **Kick and ban** by Steam id, with a reason. The game announces both in the chat. Lift a ban with `unban <Steam id>`.
- **Console:** Rust does not answer commands it does not know; LANPilot says so. `quit` and `restart` are refused.
- **Command list** from `find .`, 2440 entries. The answer has the values of all variables, some of them secret; LANPilot cuts the
  text off at the first parenthesis, so a few descriptions end early.
- A new map takes minutes, and the server uploads it with a picture to its maker. There is no LAN mode: the server
  shows up in the public list.
- **LAN scan:** the Steam query as a broadcast to UDP 28015–28017. The test server was found.

## Soulmask

Start parameters: `-rconpsw=<password> -rconport=19000 -rconaddr=0.0.0.0`. LinuxGSM sets none of them. In `WS/Saved/Config/LinuxServer/Engine.ini`, while
the server is stopped:

```
[Server.SafeIP]
IP=<address of LANPilot>
```

- **Without that entry RCON does not answer**: the server accepts the connection and closes it, and LANPilot says "The RCON connection was closed by the
  server". `Update_RconClientAddress 1 <address>` in the server's local console adds an address until the next restart.
- LANPilot asks UDP 27015 for the status, the port of `-QueryPort`.
- **There is no kick.** Ban puts the account on the list of blocked ones; whether that also throws out somebody who is playing could not be tried. Lift a
  ban with `Update_ServerPermissionList 1 0 <account>` in the console, `List_ServerPermissionList` shows the lists.
- **Message** with `SayToSystemChannel`.
- **Long answers come in pages**; LANPilot asks for all of them and puts them together.
- **Restart** with `SaveAndExit 1`, which saves the world. LANPilot refuses it in the console.
- **Memory:** 9 GB on an empty world, and four to five minutes to start.
- There is no LAN mode: the server reports to Steam, so give it a password (`-PSW`).
- **LAN scan:** the Steam query as a broadcast to UDP 27015. The test server was found.

## Simulators

`lanpilot.testing.survival` has `ArkSimulator`, `AvorionSimulator`, `ConanSimulator`, `HumanitzSimulator`, `PalworldSimulator`, `RustSimulator`,
`SoulmaskSimulator` and `ZomboidSimulator`.
