# TOXIKK

| Game | Adapter | State |
|---|---|---|
| TOXIKK 1.2 (Windows server, also under Wine) | `toxikk` | implemented, verified against a real server; with a player on the real game client the kick and the map change have been tried (see "Open") |

Measured on 2026-12-26 against the Windows dedicated server of TOXIKK 1.2 (Unreal Engine 3,
engine version 12791, built 2015-01-29) under Wine 10 on Debian 13. Other players were played
by LANPilot's own implementation of the game connection, except for one player on the real game
client on 2026-12-27. Everything below was observed on
that server unless marked otherwise.

TOXIKK has no RCON, no WebAdmin and no other remote control. An administrator joins the game,
logs in with `AdminLogin` and types commands into the game's console. LANPilot does the same:
it joins as a spectator over the game's own network connection, without the game and without
Steam. This works for servers in **LAN mode** only.

## Setting up the server

- Start the server with `?bIsLanMatch=true`:

  ```
  TOXIKK.exe server BL-Foundation?dedicated=True?bIsLanMatch=true?Difficulty=2?numplay=4 -unattended -seekfreeloading -nohomedir
  ```

  Without it the server asks every visitor for a Steam login (read in the game's scripts, not
  tried), which LANPilot cannot give and does not work around.
- `AdminPassword` in `[Engine.AccessControl]` of `UDKGame/Config/UDKGame.ini` is the password
  LANPilot needs. An empty one switches administration off.
- LANPilot takes one of the places for spectators while it is connected (`MaxSpectators` in
  `[Engine.GameInfo]`, 4 by default), never a player's place. When all are taken it cannot
  join: the server makes no exception for administrators. LANPilot frees its place when it
  leaves; a visitor who vanishes without a goodbye (a killed process) keeps it for 200 seconds.
- `UDKMapList.ini` holds the entries of the map vote. They are LANPilot's map list, so custom
  maps belong there: `GameVoteProfiles=(GameClass="cruzade.CRZBloodLust",GameName="",MapName="BL-MyMap",…)`.
  Leave `GameName` empty: the server sends that name instead of the game type, and LANPilot
  then cannot know what to load (it recognises the names of the six game types).
- Ports: UDP 7777 (game, `-port=` changes it) and UDP 14001 (LAN beacon), and the answers of
  the beacon to UDP 14001 of the machine LANPilot runs on. LANPilot has to be in the same
  network segment, because those answers are broadcasts.

## What LANPilot does

| Function | How |
|---|---|
| Status, LAN scan | LAN beacon, without a password and without joining |
| Map list | the server's map vote: every map once per game type |
| Map change | `ServerChangeMap` with map and game type; the running options (`bIsLanMatch`, bots, …) stay |
| Restart (hard) | `ServerRestartMap`: loads the running map again |
| Players | the replicated player list: score, ping, team, bots and spectators marked. Pings come in steps of 4 ms, so on a LAN most people have 0 |
| Kick | `ServerKickBan` with the player's number, then checked |
| Console | `ServerAdmin`, without its output (see below) |
| Bots | `KillBots` and `AddBots` for the number, `?Difficulty=` with the next map (see below) |
| Map pictures | the 12 stock maps' pictures come with LANPilot (origin: [NOTICE.md](../../NOTICE.md)); custom maps need an uploaded one |

Not offered:

- **Ban.** The game's ban blocks the player's IP address (and Steam ID) for good in
  `UDKGame.ini`. LANPilot cannot see that address, so it could not tell whether it would lock
  itself out.
- **Soft restart.** There is no command that starts the match again without loading the map.

LANPilot joins when it is needed and leaves 20 seconds after the last use. Players see a
spectator called "LANPILOT" (the server writes names in capitals). The message "logged in as a
server administrator" appears only when LANPilot sends a command or reads the map list;
opening the player list does not log in.

## A missing map ends the server

**A server that is told to load a map it does not have ends its process** ("Failed to load
package", measured with an invented name). The announcement of the change can no longer be
taken back at that point. LANPilot therefore never sends a map name without looking it up in
the server's current map list first, and its console refuses the commands that change the map
(`servertravel`, `open`, `switchlevel` and others). An entry of `UDKMapList.ini` for a map that
is not installed still ends the server, for LANPilot as well as for a vote in the game.

## LAN beacon

- Query: 16 bytes to UDP 14001, version 7, platform 1, game id `0x4D5707DB`, `SQ` and an 8-byte
  nonce (opengsq `Toxikk`). The sender's port does not matter.
- **The answer always goes to 255.255.255.255, port 14001**, never to the sender. A socket bound
  to exactly this address receives it, also on the machine of the server itself, and leaves
  the server's own socket alone.
- Two servers on one machine: a query to the machine's address is answered by the one started
  last, a broadcast by both. The answers carry the game port.
- The number of players does not include bots and spectators; bots are a property of their own.
- After a map change the field for the owner's name is empty. The server's name is also in
  property `0x40000003`.
- The map's spelling can change (`BL-DEKK` after a change to `BL-Dekk`).
- While the server loads a map it does not answer (4 to 8 seconds here).

## Game connection

UDP on the game port; packets of at most 512 bytes, read bit by bit, least significant first.

- **Packet:** 3 bytes session id, 14 bits packet number, then entries, then a 1 as end mark. An
  entry starting with 1 acknowledges a packet (14 bits); one starting with 0 is a *bunch*.
- **Bunch:** control flag (then open and close flags), reliable flag, channel (11 bits), for
  reliable ones the sequence number (10 bits, per channel) and the channel type (3 bits: 1
  control, 2 object), length in bits (12 bits), data.
- **Numbers below a limit** take as many bits as the limit needs, leaving out a bit that could
  only exceed it. **Strings** are a 32-bit length and the characters with a final null; a
  negative length means UTF-16.
- Every packet is acknowledged; reliable bunches are repeated in new packets until then.

### Joining

| Message (number) | From | Content |
|---|---|---|
| HandshakeStart (26) | client | platform, 1 byte (0) |
| HandshakeChallenge (27) | server | 32-bit number; its upper three bytes are the session id from now on |
| HandshakeResponse (28) | client | CRC-32 (polynomial `04C11DB7`, most significant bit first, over UTF-16) of a fixed text and the number |
| HandshakeComplete (29) | server | – |
| Hello (0) | client | oldest and own engine version (9188, 12791), 0 for "no Steam", the game's id |
| Challenge (3) | server | version, text |
| Netspeed (4), Login (5) | client | bytes per second; answer (unchecked), URL options (`?Name=…?SpectatorOnly=1`), 64-bit user id (0) |
| Failure (6) | server | reason, e.g. `cruzade.CRZGameMessage.MaxedOutMessage` |
| Uses (7), … | server | GUID, name and generation of each package (301 on the test server) |
| Welcome (1) | server | map and game class |
| **Have (8), …** | client | GUID and generation of **every** package |
| Join (9) | client | – |

Without the Have messages the server accepts the client ("Join succeeded" in its log) but
never sends it a single object.

Refusals: `Engine.AccessControl.NeedPassword` when the server has a game password; the admin
password is accepted in its place (`?Password=`). LANPilot sends it that way only after the
server asked, and only if it contains nothing that has a meaning in a URL. A server whose
`UDKEngine.ini` shows network messages (`Suppress=DevNet` removed) writes these options to its
log.

### Objects, properties, functions

- After the join the server opens one channel per replicated object. The first it sends is the
  visitor's own player controller (a lost packet can make it arrive later). An object is announced by the number of its class's default
  object: the position in its package plus the number of objects in all packages before it, in
  the order of the Uses messages.
- A property change or function call starts with the number of the field in its class.
  Properties and network functions of the base class come first, then the class's own, by
  their position in the package. `scripts/build_toxikk_netfields.py` works these numbers out
  from the game's script packages; `netfields.py` is its result. The adapter compares the
  GUIDs of these packages when it joins and refuses other versions.
- Parameters of a call: yes/no values as one bit, everything else with a bit in front that
  says whether it differs from zero.
- **The server puts all calls of a moment into one bunch** (`ClientGameEnded` and
  `ClientTravel` at a map change), so calls LANPilot has no use for must be read as well.
- The entries of the player list arrive one by one within a second of the first.

### Administration

- `ServerAdminLogin(password)`: **a wrong password is not answered.** A right one shows in the
  own player entry (`bAdmin`) and as a message to all. The server ignores further attempts of
  the same visitor for five seconds. LANPilot sends a refused password once and then waits for
  another one to be entered.
- `ServerChangeMap("BL-Dekk?Game=cruzade.CRZTeamGame")`: the server sends `ClientTravel` with
  the map package's GUID at once, counts down four seconds and loads. It ends all connections;
  the new map was up 8 to 14 seconds after the call. A player on the real game client came along
  without doing anything (measured once, 2026-12-27): connected again in the second the new map
  was up. LANPilot waits up to 11 seconds for the
  beacon to name the new map and reports it if the old one is still running then.
- **Whoever changes the map has to stay for the countdown.** If neither a player nor a
  spectator is there and the map has been running for more than 60 seconds (`RestartWait`), the
  game restarts within a second and loads the map the server was started with instead. LANPilot
  therefore stays connected until the server ends the visit.
- `ServerKickBan(target, ban)`: **the server compares the target with all names first and only
  then with the numbers.** Kicking number 266 removed the player who was called "266" instead.
  LANPilot uses the name if somebody has taken the number as a name, and refuses if that is not
  unique either. Administrators cannot be kicked. Kicked bots are replaced when the server
  fills up with bots (`numplay`). The entry of a kicked player goes away after about two seconds.
- A kick of a player on the real game client (measured once, a name with a non-ASCII character):
  the player ends up in the main menu, does not come back by itself and can join again by hand.
  The server's log shows a new connection from the same address in the second of the kick, which
  stayed until the next map change; what it is, and whether it takes a place, is not known.
- `ServerAdmin(command)` runs any console command, **but its output is never sent**: the engine
  returns an empty text when output also goes to the log, and TOXIKK always asks for the log.
  The output is in `UDKGame/Logs/Launch.log` on the server (written with a delay unless the
  server runs with `-forcelogflush`). LANPilot shows the messages that arrive right after the
  command, for example for `say`.
- These commands end the server process (measured): `quit`, `exit`, `disconnect`, `debug crash`,
  also behind a `|`, in upper or lower case. The console refuses them, commands that load a
  map or leave the game (`open`, `servertravel`, `demoplay`, …) and commands that run others
  (`admin`, `exec`).

**Command list.** The engine has no command that lists the others. LANPilot suggests those it uses itself
(`say`, `AddBots`, `KillBots`) and `get`, `getall` and `set`.

## Bots

Measured on 2026-12-27 without people on the server; the values were read in the server's log with
`getall CRZBloodLust DesiredPlayerCount` and the like.

- The server fills up to `DesiredPlayerCount` players with bots, in every game type tried (Bloodlust,
  Squad Assault, Squad Survival, Cell Capture). It comes from the start option `?NumPlay=` (1 to 32).
- `AddBots <n>` raises that number by `n`, counted from the players and bots that are there if they
  are more, and brings at most **nine** bots at once; `AddBots 0` brings the next nine. A
  negative number lowers it (to 1 at least), but bots that are too many stay until they are killed.
- `KillBots` removes all bots and sets the number to the people who are there: 0 on an empty server.
- `set CRZBloodLust DesiredPlayerCount 6` does nothing.
- **The difficulty can only be changed with a map.** `ServerChangeMap("BL-Dekk?Game=…?NumPlay=6?Difficulty=5")`
  replaces both options, and the server keeps them for the maps after that one, also when
  the change names none. Loading the running map again that way works too.
- The names of the difficulties 0 to 7 are those of the game's own menu (`Cruzade.int`):
  Ridiculous, Novice, Average, Experienced, Adept, Masterful, Inhuman, Godlike. Unreal
  Tournament 3 and the server lists built on it name them differently.
- The beacon tells the number of bots and the difficulty (setting 0). After a map was loaded an
  empty server brings no bots by itself: one joined each time a visitor (here LANPilot) left. The
  beacon counts those, or says the `NumPlay` of the options as long as nobody has visited the
  server. `AddBots` brings them all at once, also on an empty server.

LANPilot sends `KillBots` and `AddBots` when the number changes, waits until the beacon shows
it, and adds both options whenever it changes the map or reloads the level. For "no bots" it
sends `KillBots` on every map, because the options start at 1. Not verified: how the bots make
room for people who join.

## Limits and chat

Measured on 2026-12-28 on an empty server.

- `?TimeLimit=` and `?GoalScore=` work in all five game types tried; the beacon reports the values of the
  running level (`time_limit`, `frag_limit`). They stay for the maps after it, and an empty option
  brings back the server's own value. `?FragLimit=` does nothing. The server's ini files kept their
  values.
- `say <text>` in the game's console shows a message to everybody; umlauts arrive. `|` would start
  another command and `//` a comment, as on UT3; LANPilot sends `/` for both.

## Game types

| Class | Name | Controller class |
|---|---|---|
| `cruzade.CRZBloodLust` | Bloodlust | `CRZPlayerController` |
| `cruzade.CRZTeamGame` | Squad Assault | `CRZPlayerController` |
| `cruzade.CRZSquadSurvival` | Squad Survival | `CRZSSPlayerController` |
| `cruzade.CRZCellCapture` | Cell Capture | `CRZPlayerController` |
| `cruzade.CRZAreaDomination` | Area Domination | `CRZPlayerController` |
| `cruzade.CRZArchRivals` | Arch Rivals | `CRZARPlayerController` (not measured) |

The first five were loaded on the test server through LANPilot, each followed by a visit.

## Ping

Measured on 2026-12-28 with a second visitor that reported pings of its own: a game client tells the
server its ping every 4 seconds (`ServerUpdatePing`), and the server keeps a quarter of it. 100 ms
arrived as 100, 3 ms as 0. A 0 a player had from the start is never sent, so LANPilot shows 0 for a
person the server reports no ping for, and nothing for bots.

## Open

- Players on real game clients: whether anything LANPilot does disturbs them, and their pings,
  scores and teams in the list. Only the kick and the map change have been tried, with one player.
- Arch Rivals and time trials, servers with mods or mutators, custom maps.
- A server in internet mode: its refusal is taken from the game's scripts.
