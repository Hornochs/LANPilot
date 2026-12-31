# Insurgency: Sandstorm, Operation: Harsh Doorstop

Measured on 2026-12-31 on Linux: Sandstorm 1.1.0.0 (build 374269), Harsh Doorstop 1.0.0.0 (build 91). **No people were on the servers**; Harsh
Doorstop was tried with bots.

| Game | Status without a password | Remote control |
|---|---|---|
| Insurgency: Sandstorm | A2S, UDP 27131 (`-QueryPort`) | Source RCON, TCP 27015 (`-RconListenPort`) |
| Operation: Harsh Doorstop | A2S, UDP 27005 (`-QueryPort`) | Source RCON, TCP 7779 (`-RCONPort`, needs `-EnableRCON`) |

RCON is Valve's: `size, id, type` as int32, a body and two zero bytes. Passwords travel in clear text.

## Search in the LAN

A2S_INFO as a broadcast to the query port works for both. Tell them by the folder: `sandstorm`, `Harsh Doorstop`. The app id in the answer is 0;
the long one at the end is 581320 and 736590. opengsq reads both with `Source`.

## Insurgency: Sandstorm

### Status

A2S_INFO is answered at once, without a challenge. A2S_RULES and A2S_PLAYER had no answer.

```
< FF FF FF FF 49 11 "LANPilot test" 00 "Farmhouse" 00 "sandstorm" 00 "Insurgency: Sandstorm" 00 00 00 00 08 00 64 6C 01 01
  "1.1.0.0" 00 B1 … "V:374269,S:523,MatchServer_b:false" 00 …
```

The map is the level's name for commands. Neither the game type nor the scenario is in the answer.

### RCON

- The login is answered with one packet of type 2, id -1 for a wrong password. The third wrong one bans the address for 30 minutes:
  the server then accepts a connection and closes it.
- Every connection leaves a thread behind until the server ends, so keep one open.
- **An empty command gets no answer.** Every other command gets at least one packet, an empty one if there is nothing to say. Answers
  come in the order of the commands, cut into packets of 8178 bytes. A cheap command behind the real one marks the end: 12 of
  12 times its answer came after the four packets of the other.
- An empty packet of type 0 comes back once, but sometimes before the answer to an earlier command: no end marker.
- Unknown commands go to the engine's console and answer with an empty packet. **What begins with `quit` ends the server** ("Closing by
  request"), also `quit_nosuch`.

| Command | Answer |
|---|---|
| `help` | `\t<command> <arguments>\n\t\t<description>\n` each |
| `maps` | names of the levels, one per line |
| `scenarios [level]` | `Scenario_Hideout_Push_Security (level: Town, gamemode: Class'/Script/Insurgency.INSPushGameMode')` per line; 28 KB |
| `travelscenario <scenario>` | `Travelling to "/Game/Maps/Town/Town?Scenario=…"` or `Scenario "x" not found`. `Scneario_Citadel_TDM_Small` (sic) crashed the server, 2 of 2 |
| `gamemodeproperty MultiplayerScenario` | `MultiplayerScenario = "ScenarioMultiplayer'/Game/…/Scenario_Hideout_Push_Security.Scenario_Hideout_Push_Security'"` |
| `gamemodeproperty <name> <value>` | `RoundTime = "600" (was "300")` |
| `listgamemodeproperties [filter]` | `RoundTime = 300 (int32, Config)` per line; without a filter 100 KB, **with the password for joining** (`OptionsString`) |
| `listplayers` | see below |
| `kick <id, net id or name> [reason]`, `permban …`, `ban … <minutes>` | `Could not find player matching "x"`; success was not seen |
| `banid <net id> <minutes> <reason>` | `Player has been banned.`; `listbans`, `unban <net id>` |
| `say <text>`, `restartround [0 or 1]` | empty |

While a level loads: `No active gamemode.`, `Invalid gamestate`, `No available world`; then for about a second `MultiplayerScenario = "None"`.

**Player list.** The heading is measured:

```
ID\t | Name\t\t\t\t | NetID\t\t\t | IP\t\t\t | Score\t\t |\n===…===\n
```

The rows are not: according to [sandstorm-admin-wrapper](https://github.com/Joe-Klauza/sandstorm-admin-wrapper) (facts only, no code taken) all of them stand
behind each other on one line, five columns each, separated by tabs and a bar, and the computer's soldiers have the net id `None:INVALID`.

## Operation: Harsh Doorstop

### Status

A2S_INFO with a challenge. The map is its **title** ("Test Map (AAS)"), not the name commands take. Bots are not counted. The flag for a
password stayed 0 although one was set; A2S_RULES has it right, sooner or later: `REQUIRESPWD_b`. The rules also have `GameMode_s` ("Advance and Secure") and
`UGC_b` (mods). With `?bIsLanMatch=1` nothing answers; the server
then listens on UDP 14001, the port of the engine's own LAN search, which was not looked into.

### RCON

- The login is answered with an empty packet of type 0 and one of type 2, id -1 for a wrong password; then the connection closes.
- **Commands without output get no packet at all**, an empty command neither. Unknown ones: `Command not recognized: x`. Answers come in the order of
  the commands, so a command that always answers (`Bot.Autofill` alone) marks the end.
- An empty packet of type 0 is ignored, other types close the connection.
- Commands run once per frame: up to a second while the server sleeps.

| Command | Answer |
|---|---|
| `status` | see below |
| `servertravel <map>` | nothing, after 2 to 12 seconds; `ERROR: The map 'x' is either short package name or does not exist.` after 7 seconds in which the server stands still |
| `nextmap` | nothing; loads the next map of `MapCycle.cfg` |
| `kickid <number> "<reason>"` | `Player with id number '256' was successfully kicked from the server with reason 'x'` or `Failed to kick specified player by id number …` |
| `kick <name> [reason]`, `ban <name> [reason] [minutes]`, `banid <number> …` | the same way; words are grouped with double quotes |
| `addbots <n>`, `addteambots <team> <n>`, `removeteambots <team> <n>` | nothing |
| `net.AllowServerHibernation 0` | `net.AllowServerHibernation = "false"`; an empty server otherwise has no bots |
| `getall DFGameSession MaxPlayers` | `0) HDGameSession /…HDGameSession_1.MaxPlayers = 16`; `getall` reads any property, `Password` too |

```
> status
<

========================================
Server Name: LANPilot test
Local Address: 0.0.0.0:7877
Map: Construction Site [Khafji_Skirmish_ConstructionSite]
Game Mode: Advance and Secure [BP_HDGame_AdvanceAndSecure_C]
Is In Hibernation Mode: No
Match State: InProgress
Session State: InProgress
0 Human Players, 1 Bots, 0 Spectators
========================================
Id #	Player Name                                Unique Net Id
256	Bot 1                                                BOT
========================================
```

- A map without a title is shown without brackets: `Map: LamDong`.
- Between two maps the map is `Untitled_2` or the state `EnteringMap`; a `servertravel` is then ignored without a word.
- The answer with players has no line with the highest number of players.

## What left the network

Recorded for seven minutes each. Harsh Doorstop: one connection to Steam (TCP 27020); with
`?bIsLanMatch=1` only a few to TCP 80 at the start. Sandstorm: Steam (TCP 27024), several connections to
HTTPS and to TCP 11701 and 11704, and STUN (UDP 3478) from a port of its own.
