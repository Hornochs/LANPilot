# GoldSrc and Source games beyond Counter-Strike

Half-Life Deathmatch, Team Fortress Classic, Day of Defeat, Opposing Force and
Counter-Strike: Condition Zero (GoldSrc), Day of Defeat: Source, Half-Life 2: Deathmatch
and Team Fortress 2 (Source). Ricochet, Deathmatch Classic, Sven Co-op and six free mods have a
section of their own: [Half-Life mods](#half-life-mods).

These games run on the same engines as Counter-Strike and speak the same protocols: the
A2S status query, GoldSrc RCON over UDP or Source RCON over TCP, and the engine commands
`maps *`, `changelevel`, `restart`, `status`, `stats`, `kick`/`kickid`, `addip` and
`writeip`. Everything [counter-strike.md](counter-strike.md) says about the engines holds
for them; this file lists only what was measured per game and where the games differ.

Measured on 2026-10-22 on the development host: the GoldSrc games from one HLDS install
(app 90, build 10211, the five mods installed with `app_set_config 90 mod <folder>`), DoD:S
(app 232290), HL2:DM (app 232370) and TF2 (app 232250, `srcds_run_64`, build 11138802),
each started with `+sv_lan 1 +rcon_password <…>` on port 27016. None of them had human
players; the bots of Condition Zero stay out until a human joins, as on CS 1.6, TF2's bots
were used for the player list and the kick. TF2 was also added and used through the web
interface of the development instance.

## Adapters

| Adapter id | Game | Engine | Soft restart | Images (GameTracker, GameBanana id) |
|---|---|---|---|---|
| `hldm` | Half-Life Deathmatch | GoldSrc | – | `hl`, 34 |
| `tfc` | Team Fortress Classic | GoldSrc | – | `tfc`, 284 |
| `dod` | Day of Defeat | GoldSrc | `mp_clan_restartround 1` | `dod`, 11 |
| `opfor` | Half-Life: Opposing Force | GoldSrc | – | –, 262 |
| `czero` | Counter-Strike: Condition Zero | GoldSrc | `sv_restart 1` | `czero`, 7 |
| `dods` | Day of Defeat: Source | Source | `mp_restartgame 1` | `dods`, 10 |
| `hl2dm` | Half-Life 2: Deathmatch | Source | `mp_restartgame 1` | `hl2dm`, 5 |
| `tf2` | Team Fortress 2 | Source | `mp_restartgame 1` | `tf2`, 297 |

The hard restart is `restart` on GoldSrc and a `changelevel` to the current map on Source,
as for Counter-Strike. Every adapter has the map list, map change, players with kick and ban
by IP address, load values from `stats`, the console and the LAN scan.

Code: `games/valve/goldsrc.py` and `games/valve/source.py` hold the engine code (moved there
from `games/counterstrike/`), `games/valve/halflife.py` and `games/valve/sourcegames.py` the
games, `games/valve/common.py` the status query, the LAN scan and the player control.

## Status query (A2S_INFO)

| Game | folder | game | app id | version | protocol |
|---|---|---|---|---|---|
| Half-Life Deathmatch | `valve` | `Half-Life` | 70 | `1.1.2.2/Stdio` | 48 |
| Team Fortress Classic | `tfc` | `Team Fortress Classic` | 20 | `1.1.2.2/Stdio` | 48 |
| Day of Defeat | `dod` | `Day of Defeat` | 30 | `1.1.2.6/Stdio` | 48 |
| Opposing Force | `gearbox` | `Opposing Force` | 50 | `1.1.2.2/Stdio` | 48 |
| Condition Zero | `czero` | `Condition Zero` | 80 | `1.0.0.3/Stdio` | 48 |
| Day of Defeat: Source | `dod` | `Day of Defeat` | 300 | `11003710` | 17 |
| Half-Life 2: Deathmatch | `hl2mp` | `Half-Life 2 Deathmatch` | 320 | `10889068` | 17 |
| Team Fortress 2 | `tf` | `Team Fortress` | 440 | `11138802` | 17 |

The LAN scan tells the games apart by app id; a GoldSrc answer must also carry the game's
folder, and an answer without app id (the old GoldSrc layout) is classified by folder alone
(`classify()` in `games/valve/common.py`). All GoldSrc and Source adapters of one scan share
one broadcast.

**The current Source servers (DoD:S, HL2:DM, TF2) do not answer the status query from
127.0.0.1.** From the host's LAN address they answer as usual (first with a challenge,
`FF FF FF FF 41 …`, which the A2S client handles). RCON over TCP answers on both. A server
running on the LANPilot host must therefore be added with the host's LAN address, not with
`127.0.0.1`. While the Steam libraries are still starting, `status` already answers and
shows `udp/ip  : ?.?.?.?:?`; the status query only answers once the log says `Assigned
anonymous gameserver Steam ID`.

## GoldSrc games

- `maps *` lists every map twice (once per search path), names with `.bsp`, as on CS 1.6.
  Half-Life Deathmatch lists the single-player maps of the game (`c1a0` and so on) too:
  they are on the server and could be loaded. TFC and Day of Defeat list them and the maps of
  Half-Life Deathmatch as well, which have no starting places for their teams. LANPilot does not
  offer any of these for a map change (`UNPLAYABLE` in `games/valve/common.py`).
- `changelevel <map>` answers with the `…_unload.cfg`/`…_load.cfg` lines and changes at
  once; an unknown map answers `changelevel failed: '<map>' not found on server.`
- `restart` reloads the level; `stats` and `status` print the engine formats of CS 1.6.
- `kick #<userid>` for an unknown user id prints nothing.
- Round restart: only Condition Zero has `sv_restart` (as on CS 1.6). Half-Life, TFC and
  Opposing Force have neither `sv_restart` nor any other round restart (`cvarlist
  sv_restart` lists none, `cvarlist mp_` neither), so their adapters offer only the hard
  restart. Day of Defeat has `mp_clan_restartround`; on a server without players the value
  stays at 1, also across a map change, because no round runs. The restart itself still
  has to be seen with players.
- HLDS writes every RCON command to its console and log **with the password**
  (`rcon <challenge> "<password>" <command>`). Whoever can read the server's console or log
  can read the password.

### Condition Zero: bots

Measured on 2026-12-27 (build 10211), without people, with `bot_join_after_player 0` for the test:

- `bot_quota <n>` is the number of bots and counts at once, up and down. There is no
  `bot_quota_mode`; `bot_quota_match` is a variable of its own (0) that LANPilot does not touch.
- With `bot_quota 16` on a server with 16 places 15 bots join: `bot_auto_vacate` keeps one free.
- `bot_difficulty` 0 (the default) to 3 is for bots that join afterwards; `bot_kick` removes all bots
  and sets `bot_quota` to 0. LANPilot does that for a new difficulty and sets the quota again.
- The values stay over a map change (`"bot_quota" is "3"` is how the console prints them).
- `status` lists the bots as on CS 1.6: `"Waldo" 7 BOT …`.

## Half-Life mods

Measured on 2026-12-30 with the servers LinuxGSM installs, `sv_lan 1`, without players. The contract test
of LANPilot (`lanpilot.testing.contract`) passed on all nine.

| Adapter id | Game | Folder, app id | Server | GameBanana id | Limits | Map rotation |
|---|---|---|---|---|---|---|
| `ricochet` | Ricochet | `ricochet`, 60 | HLDS 10211 | 270 | time, frags | ✔ |
| `dmc` | Deathmatch Classic | `dmc`, 40 | HLDS 10211 | 558 | time, frags | ✔ |
| `svencoop` | Sven Co-op 5.26 | `svencoop`, 0 | own engine, 10269 | 54 | time | ✔ |
| `ns` | Natural Selection 3.2 | `ns`, 70 | HLDS 10211 | 152 | time | ✔ |
| `ts` | The Specialists 3.0 | `ts`, 70 | HLDS 10211 | 62 | time, frags | ✔ |
| `ahl` | Action Half-Life | `action`, 70 | ReHLDS 3.15 | 1218 | time, frags | ✔ |
| `brainbread` | BrainBread 1.3.37 | `brainbread`, 70 | HLDS 8684 | 39 | time, frags | one map late |
| `bdef` | Base Defense | `bdef`, 0 | HLDS 6153 | 6368 | – | – |
| `vs` | Vampire Slayer VI | `vs`, 70 | HLDS 8684 | 5345 | time | ✔ |

GameTracker files the maps of all of them under `hl`, but knows none of the ones tried from Action Half-Life
and BrainBread. The status answers and what they mean for telling the games apart are in
[../protocols/goldsrc.md](../protocols/goldsrc.md), as well as the fragments of Sven Co-op and the
half second between two parts of `maps *`, for which LANPilot waits longer (`MAP_LIST_QUIET_SECONDS`).

- Status, map list, map change, `restart`, `stats`, `say`, `addip`, `listip`, `writeip`, `cmdlist`, `cvarlist`
  and the refusal of a wrong password are those of the engine, as on Half-Life. The format strings of the
  player list in the engine libraries are the same on all builds; no player was seen.
- **Time limit:** with `mp_timelimit 1` the map changed after one minute, on Ricochet, The Specialists and
  Vampire Slayer after two. On Base Defense nothing happened within four minutes: the game ends with a win or
  a defeat. There LANPilot offers neither limits nor the order of the maps.
- **Frag limit:** `mp_fragsleft` follows `mp_fraglimit` as on Half-Life (9999 without players, 7 on Action
  Half-Life). Natural Selection, Vampire Slayer and Base Defense do not use it; on the co-op game Sven Co-op LANPilot
  leaves it out. Vampire Slayer has `mp_roundlimit`, whose effect needs players.
- **Which map comes next** is decided by Sven Co-op and BrainBread when a map *begins*, by the others when it
  ends. On Sven Co-op `mp_nextmap_cycle` holds the name and can be set, so LANPilot does that with a new
  order, and the game then goes on behind that map. `mp_nextmap` was ignored when the time was over.
  BrainBread has no such variable: a new order counts from the map after the next one.
- **Every map of Sven Co-op sets its own time limit** when it loads (0 on campaign maps, 30 to 99 on others).
  LANPilot sets kept limits again after a map change.
- **Map cycle on ReHLDS** (Action Half-Life, also common for Counter-Strike 1.6): `motd` refuses a plain file
  name, LANPilot then reads the file as `/mapcycle.txt`.
- Natural Selection and Action Half-Life allow settings such as `"\minplayers\4"` behind a map. They hold
  characters LANPilot does not send, so writing a new order leaves only the names of the maps.
- **Round restart:** The Specialists have `restartround`, Vampire Slayer `sv_restart` and `sv_restartround`. On an
  empty server nothing showed whether they work, so LANPilot offers only the hard restart; the
  console takes them.
- **Bots:** The Specialists (`addbot`), Action Half-Life (`mp_bots`) and Vampire Slayer (`mp_minbots`, `mp_maxbots`)
  have some. None joined the empty dedicated servers, so LANPilot does not offer them.

Running the servers:

- BrainBread 1.3.37 does not start with the library that comes along (`undefined symbol:
  __cxa_throw_bad_array_new_length`): remove `libstdc++.so.6` from the server's folder and start it with
  `LD_PRELOAD` on the 32-bit `libstdc++.so.6` of the system.
- Vampire Slayer crashed about once in twenty map changes ("Segmentation fault"), after `changelevel` as well
  as after `restart`. Let a service manager start it again.

## Source games

DoD:S and HL2:DM answer RCON exactly like CS:Source (the same engine build 11003710 for
DoD:S): `maps *` prints `PENDING:   (fs) <map>` without `.bsp`, `changelevel` to a known map
prints nothing, an unknown map answers `Failed to find map <map>`, `kickid` for an unknown
id answers `userid "<id>" not found`, `stats` prints the Source 1 columns (`CPU`,
`In_(KB/s)`, … `FPS` …). The `status` header names the player columns `# userid name
uniqueid connected ping loss state  adr`, as on CS:Source.

- `mp_restartgame <seconds>` exists on both ("game will restart in the specified number of
  seconds"); `mp_restartround` exists on HL2:DM, `mp_clan_restartround` on DoD:S. A server
  without players hibernates, and the value then stays set until the server wakes up.
- DoD:S and HL2:DM have no bots to play against: DoD:S has the cheat `bot`, HL2:DM `hl2mp_bot_add`, whose
  bots stand around. They were used for the player lists.
- **Teams and scores** come from a line of script, as on CS:Source
  ([counter-strike.md](counter-strike.md#counter-strike-source)), measured with bots on 2026-12-28.
  TF2: 2 Red, 3 Blue; DoD:S: 2 Allies, 3 Axis; HL2:DM: 0 without `mp_teamplay`, else 2 Combine, 3 Rebels
  (these two not seen). The score is `m_iFrags`; on TF2 and DoD:S this is not the number of the
  game's own scoreboard, which also counts captures.
  The ping is calculated as on CS:Source; the scripts answer here too, but no person was connected.

### Team Fortress 2

- RCON answers like the other Source games; `status` has an extra `account :` line (`not
  logged in  (No account specified)`) and `tags`, which the parser skips.
- `maps *` lists 238 maps, among them `background01` (the menu background) and
  `itemtest`; they stay in the stored list, but LANPilot does not offer them.
- **A map change takes 25 seconds and more** (about 40 s with four bots): the server
  answers neither the status query nor RCON while it loads, so LANPilot shows it as
  "offline" for that time. `changelevel` itself answers at once (empty).
- `mp_restartgame 1` is carried out also on an empty server: the value is back at 0 a few
  seconds later.
- Bots (`tf_bot_add <n>`) join only with `tf_bot_join_after_player 0`, and not on maps
  without a navigation mesh (`pl_badwater` on the test server). In `status` they read `#
  <userid> "<name>" BOT active`, as on CS:Source; LANPilot lists them as bots, kicks them
  (`kickid`; with `tf_bot_quota` set, the server adds a new bot at once) and refuses to ban
  them (no IP address).

- **Number and difficulty** (measured 2026-12-27, `koth_viaduct`): `tf_bot_quota` and
  `tf_bot_quota_mode` (`normal`, `fill`, `match`) work like CS:Source's `bot_quota`, and so does
  `tf_bot_difficulty` (0 to 3, default 1, for bots that join afterwards). `tf_bot_kick all` removes the
  bots and sets the quota to 0, but only if there were any; without `all` it does nothing.
  An empty server hibernates (`tf_allow_server_hibernation 1`) and takes no bots in until a person
  joins. With both switched off for the test, bots came once the map was loaded with a quota or one
  bot was there; a quota set on a server that had been empty since the map was loaded brought
  none within 20 seconds. The values stay over a map change.

## Limits and chat

Measured on 2026-12-28 without people on the servers.

| Game | Limits | Seen |
|---|---|---|
| Half-Life DM, Opposing Force, TFC | `mp_timelimit`, `mp_fraglimit` | the map changes when the time is over; `mp_fragsleft` follows the frag limit |
| Day of Defeat | `mp_timelimit` | the map changes; the game has no `mp_fraglimit` |
| DoD:S | `mp_timelimit` | the map changes after 60 s with `1`. `mp_winlimit` and `mp_fraglimit` exist, but their effect was not seen |
| HL2:DM | `mp_timelimit`, `mp_fraglimit` | `timeleft` follows the time limit; the map changed as soon as the only bot had reached the frag limit |
| TF2 | `mp_timelimit`, `mp_maxrounds`, `mp_winlimit` | the server's log: "Reached Win Limit", "Reached Round Limit"; the map changes when the time is over |

They count at once. Opposing Force, DoD:S and HL2:DM load the values of their configuration with the next
map, the others keep them. Opposing Force also has `mp_ctf_capture` for its CTF maps; it needs
players to be tried, so LANPilot leaves it alone.

Chat: `say <text>`, on GoldSrc as on CS 1.6, on Source as on CS:Source
([counter-strike.md](counter-strike.md#limits-and-chat)).

## Map rotation

As on Counter-Strike ([counter-strike.md](counter-strike.md#map-rotation)): the GoldSrc games get their
`mapcycle.txt` over `motd_write`, the Source games a map cycle file written by a script. With `nextlevel`
set, TF2 changed the map after the first round that was won; without it the round ended and the match
went on. All three took the next map from the file when the time was over (2026-12-28, with bots).

## Command lists

Measured on 2026-12-29 on all twelve servers.

- **Source and Source 2** print commands and variables in one list with `cvarlist`: name, value (`cmd` for a
  command), flags, help text. 1219 (DoD:S) to 2033 (TF2) entries; the flag `cheat` marks what needs
  `sv_cheats 1`. CS2 has longer columns and writes the flags without quotes.
- **CS2 sends the whole answer in one RCON packet**: 361 KB for `cvarlist`, 730 KB for `find a`.
- **GoldSrc** has `cmdlist` and `cvarlist`, both without help texts; LANPilot brings texts for the common
  ones. **`cmdlist` cuts names off after 16 characters** (`richpresence_gam`). LANPilot completes the
  names known from the games' libraries and marks others, for example those of plugins. Sven Co-op prints
  the full names.
- `cvarlist` prints the value of `rcon_password`. LANPilot keeps no values.

## Open

- Bots with people on the server: that they make room, and their skill in a game.
- Players: the player list, kick and ban follow the engine formats measured with CS 1.6
  and CS:Source; none of these servers had a player.
- The round restarts of Day of Defeat, DoD:S and HL2:DM with players.
- TF2 workshop maps (`workshop/<id>`) are not handled.
