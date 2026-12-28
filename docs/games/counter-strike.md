# Counter-Strike

| Game | Adapter | State |
|---|---|---|
| Counter-Strike 1.6 (GoldSrc, HLDS) | `cs16` | implemented, verified against a real server |
| Counter-Strike 2 (Source 2, Source RCON) | `cs2` | implemented, verified against a real server (open points below) |
| Counter-Strike: Source (Source RCON) | `css` | implemented, verified against a real server |
| Counter-Strike: Global Offensive (Source RCON) | `csgo` | implemented, verified against a real server |

## Counter-Strike 1.6

Measured on 2026-10-13 against a Linux HLDS: `version 48/1.1.2.7/Stdio 10211 secure`,
Counter-Strike 1.6 installed through LinuxGSM. Everything below was observed on that
server unless marked otherwise.

### Setting up the server

- Set `rcon_password "<password>"` in the server's configuration (`cstrike/server.cfg`; with
  LinuxGSM `cstrike/<instance>.cfg`). Without it RCON is off.
- The password must not contain a double quote or a line break; the protocol cannot carry
  them.
- LANPilot needs to reach the game port (default UDP 27015). There is no separate RCON port.

### Status

The status comes from the standard server query (A2S_INFO, through `opengsq`), which needs
no password: server name, map, players, maximum players, and whether a join password is set.
A wrong RCON password therefore never makes a server look offline.

### RCON protocol

- UDP on the game port. Every datagram starts with `FF FF FF FF`.
- `challenge rcon\n` → `challenge rcon 283211007\n\0`. The number stayed the same for the
  whole session. On 2026-10-13 the server executed commands sent with a wrong challenge number,
  too; on 2026-12-28 (same build) it did not. It answers `Bad challenge.` or, **after a restart of
  the server, when it knows no challenge any more, `No challenge for your address.`** These come as
  packets of type `9` (`FF FF FF FF 39` + text), not as print packets, and the command is not run.
  LANPilot then asks for a new challenge once.
- A command is `rcon <challenge> "<password>" <command>\n`. The password is sent in clear
  text with every command, and the server writes every RCON command into its log.
- Output arrives as print packets: `FF FF FF FF 6C` + text + `00 00`.
- **Long output comes in two forms, and both occur.** The server flushes its print buffer at
  about 1395 bytes, so a long answer is several print packets in a row (`cmdlist`: 2,
  a map change: 4). A single print packet that exceeds 1400 bytes is cut into fragments:
  `FE FF FF FF` + 4-byte id + 1 byte (`index << 4 | count`) + data (`cvarlist` started with a
  packet in two fragments, followed by five ordinary print packets).
- There is no end marker. LANPilot treats the answer as complete after 0.3 s of silence.
- An unknown command prints nothing: the answer is `FF FF FF FF 6C 00 00`.
- A wrong password prints `Bad rcon_password.`

### Commands

| Purpose | Command | Answer |
|---|---|---|
| List maps | `maps *` | a line `-------------`, then one `<name>.bsp` per line; **every map is listed twice** |
| Change map | `changelevel <map>` | on success several packets of log lines (`Loading map "<map>"` …); unknown map: `changelevel failed: '<map>' not found on server.` |
| Restart the round | `sv_restart 1` | `L <date>: Server cvar "sv_restart" = "1"`; scores are reset, players stay |
| Reload the level | `restart` | the same log lines as a map change; the current map is loaded again |
| Load | `stats` | header `CPU In Out Uptime Users FPS Players` and one line of values |
| Players | `status` | header lines, then one line per player (`#  name userid uniqueid frag time ping loss adr`) |
| Kick | `kick #<userid> [message]` | nothing, also for an unknown user id |
| IP ban | `addip <minutes> <ip>` (0 = permanent), `writeip` saves to `listip.cfg` | `listip`: `IP filter list: empty` |

- `maps *` listed only the maps in `cstrike/maps`, not those of the Half-Life base game.
- `changelevel de_dust2; echo x` was answered with `changelevel failed: 'de_dust2;' not
  found`, so a semicolon did not start a second command here. LANPilot still refuses any
  map name outside `[A-Za-z0-9_-]{1,64}` before sending it.
- After `changelevel` and `restart` the server needed a few seconds before it answered
  status queries again.

### What the adapter does with it

- `query()` asks the status query, and `stats` over RCON at most once a minute, because
  every RCON command lands in the server's log. If RCON fails, the status is still returned,
  without load values.
- **After the server has refused the password once, the adapter stops sending it.** HLDS bans
  an address that keeps sending wrong passwords (`sv_rcon_maxfailures`, 10 by default; not
  provoked on the test server). The adapter reports the refusal until the server entry is
  edited, which creates a fresh adapter.
- The map list is deduplicated and filtered through the map name pattern.
- Players come from `status`. The player line format is the engine's (format strings
  `#%2i %8s %i %s`, ` %3i`, ` %02i:%02i`, ` %4i  %3i`, ` %s` in `engine_i486.so`): slot,
  quoted name, user id, unique id (`BOT` for bots), frags, time, ping, loss, address. The
  name is matched up to the last quote that is followed by valid fields, so quotes in names
  do not shift them; HLTV proxies (`hltv:…` instead of frags) are left out.
- Kick: `kick #<userid> <message>`. Ban: `addip 0 <ip>`, the kick, `writeip` — by IP address,
  because a server with `sv_lan 1` gives every player the same unique id
  (`STEAM_ID_LAN`); the test server's `server.cfg` runs `exec listip.cfg`, so the ban
  outlasts a restart. Bots cannot be banned. The message keeps only letters, digits, spaces
  and `.,!?()_-`, at most 64 characters, so it cannot end the command.
- **Teams**: `status` has none. `user <user id>` prints a person's settings (`SV_User_f` and `Info_Print` in
  `engine_i486.so`: the name padded to 20 characters, then the value) and leaves bots out. The game
  sets `model` to the one of the team (`terror`, `leet`, `arctic`, `guerilla`, `militia`; `urban`, `gsg9`,
  `sas`, `gign`, `spetsnaz`, `vip`), from which LANPilot reads the team. Not yet seen with a player;
  a spectator may keep the model of the team they left. Bots of Condition Zero have no team in the list.
- Console: the command goes to RCON as it is (measured: `echo hi` → `hi `).

- **Counter-Strike 1.6 has no bots** (measured 2026-12-27, build 10211): the names of the bot
  commands are in `cs.so`, the library it shares with Condition Zero, but the server registers
  none of them (`cvarlist bot` and `cmdlist bot` list nothing, `bot_quota` and `bot_add` do
  nothing). LANPilot therefore offers no bots for it.

### Not verified yet

- Player list, kick and ban with players connected: the test server had none and has no bot
  plugin. Only the empty `status`, `kick` of an unknown user id and `listip` were measured.
- Behaviour with a join password set.
- Servers older than build 10211 and Windows servers.
- What exactly happens when `sv_rcon_maxfailures` is reached.

### Simulator

`lanpilot.testing.goldsrc.GoldSrcSimulator` answers the status query and RCON the way the
measured server did, including both forms of long output, and keeps a list of players
(`player_commands`) that `status`, `kick`, `addip` and `writeip` work on. The adapter's tests
run against it.

## Counter-Strike 2

Measured on 2026-10-14 against a Linux CS2 dedicated server installed through LinuxGSM:
A2S version `1.41.9.0`, `status` reports `1.41.9.0/14190 10924 insecure public`.
Everything below was observed on that server unless marked otherwise.

### Setting up the server

- Set `rcon_password "<password>"` in the server's configuration. Without it RCON is off.
- LANPilot needs to reach the game port over **UDP** (status query) and **TCP** (RCON); both
  use the same port number, 27015 by default.

### Status

The standard server query (A2S_INFO through `opengsq`) works without a password: name,
map, players, maximum players, visibility; `game` is `Counter-Strike 2`, `folder` `csgo`,
keywords such as `empty,insecure`. A2S_PLAYER answered with an empty list on the empty
server; A2S_RULES did not answer at all.

### RCON protocol

- TCP on the game port; packets `size`, `id`, `type` (all int32 little-endian), body, two
  null bytes.
- Login: AUTH (type 3) with the password. CS2 answers with **only** the AUTH_RESPONSE
  (type 2, same id), within about 30 ms; it does not send the empty RESPONSE_VALUE that
  CS:Source sends first.
- A command is EXECCOMMAND (type 2). The output arrives as one RESPONSE_VALUE packet; even
  `maps *` (3.4 KB) and `status` came as a single packet. A command without output (for
  example `mp_restartgame 1`) is still answered, with an empty packet.
- **Wrong ids.** CS2 executes all packets that arrive together and labels every answer with
  the id of the **last** of them. Sending a command and an empty end marker back to back
  gave two answers that both carried the marker's id: first the output, then the empty
  answer to the marker. Two commands sent together were both answered with the second id.
  When the marker was sent half a second later, the ids were correct. A client that waits
  for "a packet with the marker's id" (as `opengsq`'s `SourceRcon` does) therefore returns
  an empty answer for every command; LANPilot has its own transport for this reason.
- An empty EXECCOMMAND is answered with an empty RESPONSE_VALUE. A RESPONSE_VALUE packet
  sent as marker (the trick documented for Source 1) came back as one packet with body
  `00 01 00 00`, not as two packets.
- The connection survives map changes. An idle connection still worked after 90 s; the
  check at 180 s got no answer, but at that time the server had stopped answering
  altogether (see below), so the idle limit is unknown (CS:Source kept one for 600 s).
  LANPilot opens a new connection after 60 s without a command.
- A wrong password is answered with a single AUTH_RESPONSE with id -1; the connection
  stays open, and a following login with the right password worked. Whether CS2 bans after
  repeated failures is unknown (it has no `sv_rcon_*` cvars).
- Unknown commands print `Unknown command '<name>'!`.
- The `sv_rcon_*` cvars of older engines (`sv_rcon_maxfailures`, `sv_rcon_banpenalty`, …)
  do not exist on CS2: asking for them prints nothing.

### Commands

| Purpose | Command | Answer |
|---|---|---|
| List maps | `maps *` | one tab-indented name per line, no `.bsp`, sorted; includes many non-maps (see below) |
| Change map | `changelevel <map>` | `Changelevel to <map>`, `changelevel "<map>"`, `CHostStateMgr::QueueNewRequest( Changelevel (<map>), 3 )`; unknown map: `changelevel <map>:  invalid map name` |
| Change map while a map is loading | `changelevel <map>` | `Can't changelevel, server not in a map`; the change is dropped |
| Restart the match | `mp_restartgame 1` | nothing |
| Reload the level | `changelevel <current map>` | as a map change |
| `restart` | – | `SV: Cheat command 'restart' ignored.` |
| `map <map>` | – | the same as `changelevel` |
| Load | `stats` | **nothing**; CS2 has no load values |
| Players | `status` | server block, a `spawngroups` block, then `id time ping loss state rate adr name` lines and `#end` |
| Workshop maps on disk | `ds_workshop_listmaps` | one name per line; empty without workshop maps |
| Host a workshop map | `host_workshop_map <id>` | nothing; download and change follow in the background |
| Change to a workshop map | `ds_workshop_changelevel <name>` | nothing, also for an unknown name; the change follows after about 1.5 s |

- `maps *` listed 138 entries for 25 playable maps: `prefabs/…`, `ui/…`, `editor/…`,
  `templates/…`, `*_vanity` scenes, `workshop_preview_*`, `error`, `graphics_settings`,
  `lobby_mapveto`, `warehouse_vanity`. LANPilot keeps names without `/` and drops the
  `_vanity` and `workshop_preview_` names and the three single names. `rush_001` stays in
  the list; whether it is playable has not been checked.
- After `changelevel` the status query reported the new map after 1–3.5 s; one change
  from `de_nuke` to `de_inferno` took 9 s.
- **Changes in quick succession.** Two `changelevel` sent at the same moment: the second
  replaces the first. A `changelevel` sent 0.1–0.5 s after another one, while the server
  was loading, was refused with `Can't changelevel, server not in a map`. One 1.5 s later
  was queued normally. LANPilot reports the refusal as an error and asks to try again.
- `host_workshop_map 3070288532` downloaded and loaded `bhop_water` in about 10 s. The
  status query and `status` then report the map name `bhop_water`, and
  `ds_workshop_listmaps` prints `bhop_water`. Workshop ids appear nowhere in the output.
  After a restart of the server the list was empty again until `host_workshop_map` ran;
  the second download took 1.5 s.
- While the workshop map is on disk, `maps *` lists it too (`bhop_water` and
  `bhop_water_v1`), but `changelevel bhop_water` answers `invalid map name`: workshop maps
  can only be loaded with `ds_workshop_changelevel`.

### What the adapter does with it

- Status from the query only; no `stats`, so the adapter has no `LOAD_STATS`.
- The map list is the filtered `maps *` plus the names from `ds_workshop_listmaps`, marked
  as workshop maps (`extra = {"workshop": "1"}`); a name in both lists is taken as a
  workshop map. `bhop_water_v1` stays a normal entry; whether it can be loaded at all is
  unknown. Workshop maps are changed with
  `ds_workshop_changelevel <name>`, the others with `changelevel <name>`.
- Hard restart: the current map from the status query, `changelevel` (or
  `ds_workshop_changelevel` if it is in the workshop listing) to that map.
- A map change refused because the server is loading becomes an error for the operator.
- The transport stops sending the password after one refusal, as for Counter-Strike 1.6.

The `cs2` adapter was run against the server on 2026-10-14: status, map list (24 maps),
unknown map, map change, match restart, level reload, and a workshop map in the list and
reloaded through `ds_workshop_changelevel`. Map change and match restart also worked
through the web interface.

### Server hangs with `bhop_water`

Twice the server stopped answering about 30–60 s after the workshop map `bhop_water`
(id 3070288532) had been loaded (13:06 and 13:55): the TCP port still accepted
connections, but neither the status query nor RCON were answered, and it did not recover
on its own. When the server left that map after about 40 s, nothing happened. No wrong
password had been sent before either hang. The likely cause is this map, not RCON; a
different workshop map has not been tried. LANPilot shows such a server as offline.

### Not verified yet

- Whether `bhop_water_v1` (listed by `maps *`) can be loaded.
- Whether CS2 bans addresses after repeated wrong passwords.
- How long an idle RCON connection is kept.
- A person's line in `status`: the player list was measured with bots, the line of a person follows the
  known format (`2 01:23 15 0 active 786432 10.0.0.5:27005 'Ada'`).
- Teams. No command of the console tells them: `script` does not exist, `status` and `status_json` name
  none (looked for on 2026-12-28 in the lists of `find`). The server's log does, but it is only sent
  over HTTP to an address the server can reach (`logaddress_add_http`).
- Ban: CS2 has neither `addip` nor `writeip`, so LANPilot offers the kick only.
- Workshop collections (`host_workshop_collection`).

## Counter-Strike: Source

Measured on 2026-10-14 against a Linux CS:Source dedicated server installed through
LinuxGSM: A2S version `11003710`, `version` reports build label `11003710`, protocol 24,
server app id 232330. It ran on the same address as the CS2 server before it.

### Status

The server query works without a password (`game` `Counter-Strike: Source`, `folder`
`cstrike`, app id 240). A2S_PLAYER answered with an empty list; A2S_RULES answered, but
`opengsq` 3.7 failed to parse it (not used by LANPilot). During a map change the query
went unanswered for about one second, during `restart` for about eight.

### RCON protocol

- Login: the server answers with an empty RESPONSE_VALUE (type 0) and then the
  AUTH_RESPONSE (type 2), both with the request's id. A wrong password gives the empty
  packet with the request's id and then AUTH_RESPONSE with id **-1**; the connection stays
  open.
- **Ids are correct**: two commands sent together were answered with their own ids, and
  the empty end marker is answered with an empty RESPONSE_VALUE carrying its id.
- Long output is split into packets of about 4000 bytes, all with the command's id
  (`cvarlist`: 173 KB in 44 packets).
- `echo` output ends in a space before the line break; unknown commands print
  `Unknown command "<name>"`.
- The connection survives map changes and `restart`, and an idle connection still worked
  after 600 s. LANPilot nevertheless opens a new one after 60 s without a command, as on
  CS2, which costs one login.
- Ban settings are those of Source 1: `sv_rcon_maxfailures` 10, `sv_rcon_minfailures` 5
  within `sv_rcon_minfailuretime` 30 s, `sv_rcon_banpenalty` 0 (minutes; 0 means
  permanent). Not provoked.

### Commands

| Purpose | Command | Answer |
|---|---|---|
| List maps | `maps *` | `-------------`, then `PENDING:   (fs) <name>` per map, **without `.bsp`** |
| Change map | `changelevel <map>` | nothing; unknown map: `Failed to find map <map>` |
| Restart the match | `mp_restartgame 1` | nothing |
| Reload the level | `changelevel <current map>` | nothing (about 1 s until the server answers again) |
| Reload the level | `restart` | nothing (about 8 s); works, but LANPilot uses `changelevel` like on CS2 |
| Load | `stats` | header `CPU In_(KB/s) Out_(KB/s) Uptime Map_changes FPS Players Connects`, one line of values |
| Players | `status` | `hostname`, `version`, `udp/ip`, `steamid`, `map`, `tags`, `players`, `edicts`, then a header `# userid name uniqueid connected ping loss state adr` |

- `maps *` listed 20 maps, including the test maps `test_hardware` and `test_speakers`,
  which LANPilot keeps.

### What the adapter does with it

The `css` adapter was run against this server on 2026-10-14: status with CPU and FPS, the
map list (20 maps), an unknown map (reported as such), map change, match restart and level
reload, each followed by the query reporting the right map after 1–2 s. With a wrong
password the status kept working and the password was sent once.

**Players** (phase 5; the server was not available for it, so this follows the known format
of Source 1 `status`, not a measurement): a player line is
`#      3 "Ada"  [U:1:12345]  01:23  25  0 active 10.0.0.5:27005` (user id, quoted name,
unique id, connected, ping, loss, state, address); a bot is `#      2 "Bot01" BOT active`.
The adapter kicks with `kickid <userid> <message>` and bans by IP address like on
Counter-Strike 1.6 (`addip 0 <ip>`, `kickid`, `writeip`), with the same rules for the
message. The console sends the command as it is. A person's line was seen on 2026-12-28 as described
(`#     33 "Ada"   [U:1:12345]   02:14   30    0 active 10.0.0.5:27005`).

**Teams and scores** (measured with bots on 2026-12-28, build 11345315): `status` has neither. The console
command `script` runs a line of Squirrel, without `sv_cheats`, and its output is in the RCON answer.
LANPilot asks every player for `entindex()`, `GetTeam()` (1 spectator, 2 T, 3 CT) and `m_iFrags`, and
`users` (`0:66:"Ada"`, slot and user id) tells who that is: the slot is the entity's number less one.
A `;` ends the command also inside a script, so the line must do without. On a server without `script`
the list has no teams.

**Ping** (measured with a person on 2026-12-28): `status` printed 29 to 30 ms while the scoreboard showed 5.
`status` prints the whole delay of the connection, including the wait for the server's next tick. The
scoreboard takes off half the time between two packets of the player (`0.5 / cl_cmdrate`) and one and a half
ticks, and shows at least 5 and at most 1000 ms (read from `UTIL_GetPlayerConnectionInfo` in the server
library): 30 - 5 - 22.5 = 2.5, shown as 5. Scripts cannot read the scoreboard's value itself
(`m_iPing` is empty except on TF2), so LANPilot asks for `cl_cmdrate` (`Convars.GetClientConvarValue`) and
the tick (`FrameTime()`) and calculates the same. CS:GO calculates alike, but its scripts have no `Convars`;
LANPilot takes 64 packets per second there, which makes the ping up to 4 ms too low for a player who sends
128 (not tried with a person). Without `script` the ping is the one of `status`.

### Not verified yet

- Player list, kick and ban, against a server; behaviour with players connected.
- Workshop or custom maps in subdirectories.

## Counter-Strike: Global Offensive

Measured on 2026-10-14 against a Linux CS:GO dedicated server (the legacy build after CS2's
release) installed through LinuxGSM: A2S version `1.38.8.1`, `status` reports
`1.38.8.1/13881 1575/8853 secure`. It ran on the same address as the other two before it.

### Status

The server query works without a password (`game` `Counter-Strike: Global Offensive`,
`folder` `csgo`; `opengsq` reports the app id as 9032 and the game id as 4465480).
A2S_PLAYER answered with an empty list, A2S_RULES did not answer. During a map change the
query went unanswered for 4–10 s.

### RCON protocol

- Login and ids as on CS:Source: an empty RESPONSE_VALUE, then the AUTH_RESPONSE; correct
  ids for commands sent together.
- **Log lines in the answers.** The server appends the lines it writes to its log to the
  RCON answers, at least `L 10/14/2026 - 14:18:30: rcon from "<address>": command
  "<command>"` for every command. The empty end marker is therefore **not** answered with an
  empty packet but with its own log line (`command ""`). The transport ignores such lines
  when it looks for the end and removes them from the text; without that, every command
  would have waited for the timeout.
- **The connection is closed on every map change** (`changelevel`, and so the level
  reload). The next command on that connection fails. The transport then connects again
  and sends the command once more, because a connection that closed before any answer
  arrived cannot have run it. While the map loads, the new login waits until the server
  is ready again (6.9 s in one test).
- `echo` adds a space before the line break, like CS:Source. The `sv_rcon_*` cvars are
  unknown commands on this build.

### Commands

| Purpose | Command | Answer |
|---|---|---|
| List maps | `maps *` | `-------------`, then `PENDING:   (fs) <name>.bsp` per map (**with** `.bsp`) |
| Change map | `changelevel <map>` | nothing (plus the log line); unknown map: `CModelLoader::Map_IsValid:  No such map 'maps/<map>.bsp'` and `changelevel failed: <map> not found` |
| Restart the match | `mp_restartgame 1` | nothing |
| Reload the level | `changelevel <current map>` | as a map change |
| Load | `stats` | header `CPU NetIn NetOut Uptime Maps FPS Players Svms +-ms ~tick`, one line of values |
| Players | `status` | `hostname`, `version`, `udp/ip`, `os`, `type`, `map`, `players`, then `# userid name uniqueid connected ping loss state rate adr` and `#end` |
| Workshop | `ds_workshop_listmaps` | `Unknown command` |

- `maps *` listed 39 entries, including `lobby_mapveto`, which LANPilot leaves out, and
  `training1`, which it keeps.

### What the adapter does with it

The `csgo` adapter was run against this server on 2026-10-14: status with CPU and FPS, the
map list (38 maps), an unknown map, map change, match restart directly after the change
(through a new connection), level reload, a second map change 0.3 s after the first (it
waited for the server and arrived), and a wrong password (sent once). Map change and match
restart also worked through the web interface.

**Teams** (measured with bots on 2026-12-28) come from a line of script as on CS:Source. Bots have the class
`cs_bot` there instead of `player`, and scripts cannot read scores. Bots stand in `status` without a
slot: `# 7 "Nick" BOT active 64`.

**Players** (not measured, like on CS:Source): CS:GO prints the slot after the user id and
the rate before the address: `#  3 2 "Ada" STEAM_1:1:12345 01:23 25 0 active 196608
10.0.0.5:27005`, bots `# 3 2 "Bot01" BOT active 64`, and ends the list with `#end`. The
adapter accepts both forms; kick and ban work as on CS:Source.

### Not verified yet

- Player list, kick and ban, against a server; behaviour with players connected.
- Workshop maps (`workshop/<id>/<name>`): not supported yet, such names are filtered out.

## Bots on Source and Source 2

Measured on 2026-12-27 with CS:Source, CS:GO 1.38.8.1 and CS2 1.42.0.2, without people on the servers;
for the test `bot_join_after_player` was set to 0 and the hibernation of CS:GO and CS2 was switched off.

| Variable | Meaning | Default |
|---|---|---|
| `bot_quota` | the number | 0; CS:GO and CS2 10 (casual) |
| `bot_quota_mode` | `normal`: that many bots; `fill`: bots until that many play; `match`: a ratio; CS:GO has `competitive` too | `normal`; `fill` on CS:GO and CS2 (casual) |
| `bot_difficulty` | 0 easy, 1 normal, 2 hard, 3 expert, "the skill of bots joining the game" | 1 |
| `bot_join_after_player` | bots wait until a person joins | 1 |
| `sv_auto_adjust_bot_difficulty` | CS:GO, CS2: "Adjust the difficulty of bots each round based on contribution score" | 1 |

- `bot_quota` counts at once, up and down, within a few seconds.
- `bot_kick` removes every bot **and sets `bot_quota` to 0**, so the quota has to be set again.
- Printed values: CS:Source `"bot_quota" = "5" ( def. "0" )` with the flags on the next line, CS:GO the same
  with everything on one line, CS2 `bot_quota = 5` and `true`/`false` for switches.
- **CS:GO and CS2 load quota, mode and difficulty with every map** from the configuration of the
  game mode (`gamemode_casual.cfg`: 10, `fill`, 1), also when the same map is loaded again. The values
  are back before RCON answers again. CS2 also switches `sv_auto_adjust_bot_difficulty` on again.
  CS:Source keeps its values over a map change and forgets them with a restart of the server.
- CS2's `status` lists bots in its player table (`0  BOT  0  0  active  0 'Kadeem'`: id, time, ping, loss,
  state, rate, name); rows of players who left stay as `65535 [NoChan] … challenging`.

What the adapters do: `bot_quota_mode` and `bot_quota` are set together. For another difficulty the
bots that play are removed first, because they would keep theirs. On CS:GO and CS2 LANPilot also sets
`sv_auto_adjust_bot_difficulty 0`; otherwise the game would change the difficulty after every
round, and what an operator picked would only be where the bots start.

Not verified: how the bots make room for people, and their skill in a game.

## Game modes of CS:GO and CS2

Measured on 2026-12-28 with CS:GO 1.38.8.1 and CS2 1.42.0.2.

- `game_type` and `game_mode` can be set over RCON. They count for the next map that is loaded:
  after `game_type 1`, `game_mode 0`, `changelevel ar_shoots` the server plays Arms Race, with the
  time limit, rounds and bots of `gamemode_armsrace.cfg`. **No restart of the server is needed**, and
  the mode stays for the maps after it.
- After a restart of the server the mode of its command line runs again (LinuxGSM: `+game_type 0
  +game_mode 0`, Casual). LANPilot does not change it back.
- The status query does not tell the mode; `game_type` and `game_mode` do over RCON.

| Mode | `game_type` / `game_mode` | CS:GO | CS2 |
|---|---|---|---|
| Casual | 0 / 0 | ✔ 15 rounds | ✔ 15 rounds |
| Competitive | 0 / 1 | ✔ 30 rounds | ✔ 24 rounds |
| Wingman | 0 / 2 | ✔ 16 rounds | ✔ 16 rounds |
| Arms Race | 1 / 0 | ✔ 30 min | ✔ 10 min |
| Demolition | 1 / 1 | ✔ 10 rounds | runs, but the game brings no map for it |
| Deathmatch | 1 / 2 | ✔ 10 min | ✔ 10 min |
| Danger Zone | 6 / 0 | ✔ `dz_*` maps | – |
| Retakes | 0 / 5 | – | ✔ 15 rounds |
| Rush | 0 / 6 | – | ✔ `rush_001`, 15 rounds |

Which maps go with a mode is taken from the games' `gamemodes.txt` (`games/counterstrike/modes.py`).
Maps LANPilot does not know, such as workshop maps, are offered in every mode. CS:GO's "skirmish"
modes (`game_type 5`), training and the cooperative modes are left out. Leaving Danger Zone took
the server more than 15 seconds.

## Limits and chat

Measured on 2026-12-28 without people on the servers, partly with bots.

- `mp_timelimit`, `mp_maxrounds` and `mp_winlimit` count at once. CS 1.6, Condition Zero and CS:Source
  change the map when the time is over; `mp_maxrounds 2` and `mp_winlimit 1` ended the map on
  Condition Zero and CS:Source, `mp_maxrounds` also the match on CS:GO and CS2. CS:GO and CS2 have no
  `mp_winlimit`; there `timeleft` shows that the new time limit counts ("No Time Limit" during the
  warm-up).
- CS 1.6 and Condition Zero keep the values over a map change. CS:Source and, with every map, CS:GO
  and CS2 load those of their configuration again.
- `say <text>` shows the text in the chat as one of the console. On **CS 1.6** everything after `say`
  is text. On **Source and CS2** `;` starts another command and `//` a comment, also inside a chat
  message: `say a; say b` sent two messages. Quotation marks around the text prevent that but are
  shown. LANPilot sends `,` for `;`, removes `http://` and shortens `//` to `/`. Umlauts and `€`
  arrive (UTF-8).

## Map rotation

Measured on 2026-12-28 without people on the servers, on CS:GO and CS2 with bots.

- **CS 1.6 and all GoldSrc games** play the file `mapcyclefile` names (`mapcycle.txt`). Over RCON the
  engine writes one file only, the message of the day: `motd_write <text>` writes into the file
  `motdfile` names, `motd` prints it (`motd:` and the text). `motdfile` takes any plain `.txt` name in the
  game's folder, so LANPilot points it at the map cycle for a moment and puts it back. The
  message of the day itself is not touched; `motdfile` is checked again right before writing.
  - The text needs real line feeds; `\n` typed as two characters mixes up the letters around it.
    `;` does not start another command.
  - An `rcon …` line may have 509 bytes. A longer one is neither run nor answered, so a list has
    room for about 450 characters, 30 to 40 maps. LANPilot refuses longer ones.
  - **The game reads the file again only when `mapcyclefile` holds another name than before**, and
    then starts with its first map. LANPilot therefore writes the list so that the next map stands
    first, and sets `mapcyclefile` to another spelling of the same file (`./mapcycle.txt`,
    `././mapcycle.txt` …). After a restart it is `mapcycle.txt` again.
  - Two maps in a row were played as set at the time limit on CS 1.6, Condition Zero, Day of Defeat,
    Half-Life DM, TFC and Opposing Force. The last three stay on the scoreboard for about two minutes
    when nobody is there.
  - The file from before comes back with its comments, unless they contain `"`, `;`, `\` or `%` or
    the text is too long (TFC's file has 1196 bytes); then only its maps do. The page offers the old
    text as a download.
- **CS:Source, TF2, DoD:S and HL2:DM:** `nextlevel <map>` is not usable: "will trigger a changelevel to the
  specified map at the end of the round". With all limits at 0 CS:Source changed the map after the first
  round, and even when the first people joined, because the game ends a round then ("Going to
  intermission..."); TF2 did after a round was won. LANPilot gives the server a file instead:
  - `script StringToFile("lanpilot_mapcycle.txt","de_dust2\nde_nuke\n")` writes into the game's folder
    `scriptdata`, `FileToString` reads it. A command holds 511 characters, so LANPilot puts the text
    together in pieces first.
  - `mapcyclefile scriptdata/lanpilot_mapcycle.txt` counts at once. The game takes the map behind the
    running one, or the first if the running one is not in the list.
  - A `server.cfg` with `mapcyclefile` sets it back with every map, so LANPilot sets it again.
  - The time limit starts anew when the first people join (9:24 → 9:59 left). CS:Source waits for the end
    of the round when the time is over (`timeleft`: "Last Round").
- **CS:GO and CS2:** `nextlevel <map>` wins over the server's map cycle, once; the map change empties it.
  `nextlevel ""` takes it back. It waits for the end of the match: on CS:GO two rounds ended and the map
  stayed.
- **CS:GO and CS2** let the players vote at the end of a match, and the vote wins over `nextlevel`.
  With `mp_endmatch_votenextmap 0` the server took the map that was set (CS:GO's log: "ConVar
  'nextlevel' is set, next map will be 'de_nuke'"). The configuration of the game mode switches the
  vote on again with every map, so LANPilot sets both each time. Workshop maps are left out;
  whether `nextlevel` finds them was not tried.
- **As a file:** `cfg/mapcycle.txt` for the Source games. CS:GO and CS2 need a map group: with LANPilot's
  `gamemodes_server.txt` in the `csgo` folder and `+mapgroup mg_lanpilot` in the start line,
  `print_mapgroup_sv` listed the maps on both. The names of the game modes are those of
  `gamemodes.txt`; for one LANPilot has no name for (CS2's Rush) the file has the map group only.

## Source RCON simulator

`lanpilot.testing.source.SourceSimulator` answers the status query and Source RCON on one
port number. `game="cs2"` (default), `"csgo"` and `"css"` reproduce the measured behaviour
of each game: the wrong ids of CS2, the log lines and dropped connections of CS:GO. For
CS:Source and CS:GO it also answers `status` with players and handles `kickid`, `addip` and
`writeip` (`player_commands`). The adapters' tests run against all three.

## LAN discovery

Measured on 2026-10-20 against CS 1.6 (HLDS build 10211, same host as LANPilot) and CS2
1.41.9.0 (another host), both on port 27015. CS:Source and CS:GO were not measured.

- `FF FF FF FF 54 "Source Engine Query" 00` (A2S_INFO) reaches both servers as a directed
  broadcast (the last address of the network), as `255.255.255.255` and as unicast; answers came
  within 1 to 11 ms, only from port 27015 (27016–27020 and 26900–26905 were asked too).
- Both answer the broadcast with a challenge (`FF FF FF FF 41` + 4 bytes), from the server's
  own address. The query repeated with that challenge, by unicast to that sender, gives the
  info (`0x49`); opengsq's `Source.get_info()` does exactly that. CS 1.6 asked over
  127.0.0.1 skips the challenge. No `0x6D` (old GoldSrc) answer was seen.
- What tells the games apart:

| Field | CS 1.6 | CS2 |
|---|---|---|
| app id | 10 | 730 |
| folder | `cstrike` | `csgo` |
| game | `Counter-Strike` | `Counter-Strike 2` |
| version | `1.1.2.7/Stdio` | `1.41.9.0` |
| protocol | 48 | 17 |

CS2 kept CS:GO's app id and folder, so the adapter takes `game` (`Counter-Strike 2`) and
then the version (1.39 and later is CS2; CS:GO ended with 1.38.x) to tell them apart;
CS:Source is app id 240. `classify()` in `games/valve/common.py` does this. The Counter-Strike
adapters of one scan share one broadcast (`find_servers()`) with the other GoldSrc and Source
games ([valve.md](valve.md)).
