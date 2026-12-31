# Unreal Engine 4: Insurgency: Sandstorm, Operation: Harsh Doorstop

| Game | Adapter | State |
|---|---|---|
| Insurgency: Sandstorm | `sandstorm` | implemented, verified against a real server without players |
| Operation: Harsh Doorstop | `harshdoorstop` | implemented, verified against a real server with bots |

Measured on 2026-12-31 on Linux: Sandstorm 1.1.0.0 (build 374269), Harsh Doorstop 1.0.0.0 (build 91). Bytes and examples:
[../protocols/unreal4.md](../protocols/unreal4.md).

**Not tried: everything that needs a person on the server.** Kick was tried on bots (Harsh Doorstop), ban and the message to
everyone only as commands. How Sandstorm lists people comes from the documentation of another tool.

## What they have in common

- **Status** from the Steam query (UDP), without a password. Which scenario runs, or which map by its name for commands, only the
  console tells. If the console does not answer, LANPilot shows the rest and tries again after a minute.
- **A map change takes 5 to 20 seconds** on a slow machine, in which the servers refuse or ignore another one. LANPilot then says that
  the server is loading a map.
- **Everything that begins with `quit` or `exit` ends the server**, `quit_x` too (Sandstorm, measured). LANPilot refuses such lines
  in the console.
- The password travels in clear text, and RCON has full power over the server.
- No map rotation and no limits: both games follow files on the server (`MapCycle.txt`, `MapCycle.cfg`), which RCON does not show.

## Insurgency: Sandstorm

Start parameters: `-Rcon -RconPassword=<password> -RconListenPort=27015`, and `-QueryPort=27131`.

- **The third wrong password bans the address for 30 minutes**, the right password included. The server then closes every connection
  at once and LANPilot says "The RCON connection was closed by the server". A restart of the server lifts the ban.
  LANPilot sends a refused password only once.
- **Every connection costs the server a thread that never ends** (10 connections, 10 threads more). LANPilot keeps one
  connection open while it can.
- **Maps are scenarios**: a level with a game type and often a side ("Push (Security)") or a part of the level ("Firefight (East)"). LANPilot
  reads all of them from the server, 265 on a new one, mods included, and shows 20 levels with their game types. The names are the
  ones in the game: `Town` is Hideout, `Oilfield` is Refinery. The shooting range, the tutorial and a leftover of the makers are left out,
  and `Scneario_Citadel_TDM_Small` (sic), which crashed the server both times it was loaded. Every other level and game type was loaded once.
- **Restart the match** is `restartround` without swapping the sides. On the empty server no effect could be seen.
- **Kick and ban** by the id of the player's platform, with a reason. A ban is for good; lift it with `unban <id>` in the console, `listbans`
  shows them.
- The computer's soldiers are not in the player list.
- **Bots and limits** are properties of the game type (`listgamemodeproperties Bot`, `gamemodeproperty RoundTime 600`) and last
  until the scenario ends. Without people no match starts, so their effect could not be measured; LANPilot leaves them to the console.
  `listgamemodeproperties` without a filter also shows the password for joining.
- The server reports its name and public address to its maker's service, also with `?bIsLanMatch=1`. Give it a password for joining: that one goes
  into the map's address, `Farmhouse?Scenario=…?password=<password>`.
- **LAN scan:** the Steam query as a broadcast to UDP 27131. The test server was found.

## Operation: Harsh Doorstop

Start parameters: `-EnableRCON -RCONPort=7779 -RCONPassword=<password>`, and `-QueryPort=27005`.

- **An empty server sleeps** and removes its bots. As long as LANPilot keeps **bots**, it switches that off
  (`net.AllowServerHibernation 0`), and the bots play on their own. With 0 bots the server may sleep again. Bots stay over a
  map change. Their skill cannot be set.
- **At most five connections**, two in LinuxGSM's configuration (`MaxActiveConnections`). Commands wait for the next
  frame, which takes a second on a server that sleeps.
- **The server cannot list its maps.** LANPilot offers the 39 that come with the game; each was loaded once. Meuse-Argonne,
  which has no title in the game, is left out. A map from the workshop shows up in the list while it is played and the list is read again; change
  to others with `servertravel <map>` in the console.
- A map name the server does not have blocks it for seven seconds.
- **Kick and ban** by the number in the list, with a reason. Bots can only be kicked.
- **Password for joining**: `Password=` under `[/Script/DonkehFramework.DFGameSession]` and `[/Script/HDMain.HDGameSession]` in `Game.ini`. As a
  start parameter it did nothing. The Steam query calls the server open for a while even so, so LANPilot shows nothing about it.
- **LAN mode**: with `?bIsLanMatch=1` behind the map the server answers no Steam query. LANPilot then reads everything over RCON, and the LAN scan
  does not find the server.
- The server crashed once in about 60 map changes, on a machine with little memory left.
- **LAN scan:** the Steam query as a broadcast to UDP 27005. The test server was found.

## Simulators

`lanpilot.testing.unreal4` has `SandstormSimulator` and `HarshDoorstopSimulator`.
