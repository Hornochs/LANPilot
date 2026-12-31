"""Simulators of Insurgency: Sandstorm and Operation: Harsh Doorstop servers for tests.

They behave like the measured servers (docs/games/unreal4.md, docs/protocols/unreal4.md): the Steam
query (UDP, off with ``query = False``) and RCON, which ignores an empty command and answers the
others in their order.

* ``SandstormSimulator`` cuts answers into packets of 8178 bytes and has no game to ask while
  ``loading`` is true.
* ``HarshDoorstopSimulator`` sends nothing for a command without output, ignores a map change while
  ``loading`` is true, and removes the bots of a server that may sleep.
"""

from __future__ import annotations

import re
import shlex

from lanpilot.testing.survival import A2S_QUERY, CHALLENGE, RconSimulator, a2s_info

SCENARIOS = {
    "Scenario_Hideout_Checkpoint_Security": (
        "Town",
        "Class'/Script/Insurgency.INSCheckpointGameMode'",
    ),
    "Scenario_Hideout_Push_Insurgents": ("Town", "Class'/Script/Insurgency.INSPushGameMode'"),
    "Scenario_Hideout_Tutorial": (
        "Town",
        "Class'/Game/Maps/Dev/BP_CheckpointTutorial.BP_CheckpointTutorial_C'",
    ),
    "Scenario_Farmhouse_Range": ("Farmhouse", "Class'/Script/Insurgency.INSRangeMode'"),
    "Scenario_Farmhouse_Skirmish": (
        "Farmhouse",
        "BlueprintGeneratedClass'/Game/Modes/BP_SkirmishGameMode.BP_SkirmishGameMode_C'",
    ),
    "Scenario_Farmhouse_Team_Deathmatch": (
        "Farmhouse",
        "Class'/Script/Insurgency.INSTeamDeathmatchGameMode'",
    ),
}


class SandstormSimulator(RconSimulator):
    mirrors = False
    split_at = 8178

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        scenarios: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        """``players``: name -> net id; ``scenarios``: name -> level and class of the game type."""
        super().__init__(password, dict(players or {}))
        self.scenarios = dict(scenarios or SCENARIOS)
        self.scenario = next(iter(self.scenarios))
        self.loading = False
        self.rounds = 0
        self.travels: list[str] = []

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        level = self.scenarios[self.scenario][0]
        count, most = len(self.players), self.max_players
        tags = "V:374269,S:523,MatchServer_b:false"
        return a2s_info("My Sandstorm", level, "sandstorm", count, most, "1.1.0.0", tags)

    def run(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        if name in ("gamemodeproperty", "listplayers") and self.loading:
            return "No active gamemode." if name == "gamemodeproperty" else "Invalid gamestate"
        if name == "travelscenario" and self.loading:
            return "No available world"
        if name == "listplayers":
            heading = (
                "ID\t | Name\t\t\t\t | NetID\t\t\t | IP\t\t\t | Score\t\t |\n" + "=" * 79 + "\n"
            )
            soldier = "0\t | Rifleman\t | None:INVALID\t | \t | 0\t | "
            rows = "".join(
                f"{number}\t | {who}\t\t\t | {key}\t | 192.0.2.7\t | {number * 10}\t | "
                for number, (who, key) in enumerate(self.players.items(), 1)
            )
            return heading + (soldier + rows if rows else "")
        if command == "gamemodeproperty MultiplayerScenario":
            path = f"/Game/Scenarios/{self.scenario}.{self.scenario}"
            return f"MultiplayerScenario = \"ScenarioMultiplayer'{path}'\""
        if name == "gamemodeproperty":
            return f'{rest} = "{len(self.players)}"'
        if name == "scenarios":
            return "".join(
                f"{key} (level: {level}, gamemode: {mode})\n"
                for key, (level, mode) in self.scenarios.items()
            )
        if name == "travelscenario":
            if rest not in self.scenarios:
                return f'Scenario "{rest}" not found'
            self.scenario = rest
            self.travels.append(rest)
            return f'Travelling to "/Game/Maps/X?Scenario={rest}"'
        if name in ("kick", "permban"):
            wanted, _, reason = rest.partition(" ")
            gone = self.remove(wanted, reason)
            if gone is None:
                return f'Could not find player matching "{wanted}"'
            if name == "permban":
                self.banned[gone] = reason
        elif name == "say":
            self.messages.append(rest)
        elif name == "restartround":
            self.rounds += 1
        elif name == "help":
            return (
                "Listing all commands.\n\thelp [command substring]\n\t\tDisplays a list of "
                "commands.\n\tlistplayers \n\t\tLists players currently connected to the server.\n"
            )
        return ""


MAPS = {
    "OmahaBeach": "Omaha Beach",
    "Carentan": "Carentan",
    "Carentan_Skirmish_Church": "Church",
    "LamDong": "",
    "WorkshopMap": "Somebody's Map",
}


class HarshDoorstopSimulator(RconSimulator):
    mirrors = False
    answers_empty = False

    def __init__(
        self,
        *,
        password: str = "secret",  # noqa: S107 - default of a test double
        players: dict[str, str] | None = None,
        name: str = "My Harsh Doorstop",
    ) -> None:
        """``players``: name -> Steam id."""
        super().__init__(password, dict(players or {}))
        self.name = name
        self.numbers = {who: 256 + at for at, who in enumerate(self.players)}
        self.bots: list[int] = []
        self._next = 256 + len(self.players)
        self.map = "OmahaBeach"
        self.loading = False
        self.sleeps = True
        self.travels: list[str] = []

    def answer_query(self, data: bytes) -> bytes | None:
        if not self.query or not data.startswith(A2S_QUERY):
            return None
        if data[len(A2S_QUERY) :] != CHALLENGE:
            return b"\xff\xff\xff\xffA" + CHALLENGE
        count, most = len(self.players), self.max_players
        title = MAPS[self.map] or self.map
        return a2s_info(self.name, title, "Harsh Doorstop", count, most, "1.0.0.0", "BUILDID:91")

    def _status(self) -> str:
        title = MAPS[self.map]
        shown = "Untitled_2" if self.loading else f"{title} [{self.map}]" if title else self.map
        asleep = self.sleeps and not self.players
        line = "=" * 40
        text = (
            f"\n\n{line}\nServer Name: {self.name}\nLocal Address: 0.0.0.0:7777\nMap: {shown}\n"
            "Game Mode: Advance and Secure [BP_HDGame_AdvanceAndSecure_C]\n"
            f"Is In Hibernation Mode: {'Yes' if asleep else 'No'}\nMatch State: InProgress\n"
            f"Session State: InProgress\n{len(self.players)} Human Players, {len(self.bots)} Bots, "
            f"0 Spectators\n{line}\n"
        )
        rows = [(self.numbers[who], who, key) for who, key in self.players.items()]
        rows += [(number, f"Bot {number - 255}", "BOT") for number in self.bots]
        if rows:
            text += "Id #\tPlayer Name" + " " * 32 + "Unique Net Id\n"
            text += "".join(f"{number}\t{who:<40}{key:>16}\n" for number, who, key in rows)
            text += line + "\n"
        return text

    def run(self, command: str) -> str:
        words = shlex.split(command) if command.startswith(("kick", "ban")) else command.split()
        name, arguments = words[0].lower() if words else "", words[1:]
        if self.sleeps and not self.players:
            self.bots.clear()
        if name == "status":
            return self._status()
        if name == "bot.autofill":
            return 'Bot.Autofill = "-1"      LastSetBy: Constructor\n'
        if name == "net.allowserverhibernation" and arguments:
            self.sleeps = arguments[0] != "0"
            return f'net.AllowServerHibernation = "{"true" if self.sleeps else "false"}"\n'
        if command == "getall DFGameSession MaxPlayers":
            path = "0) HDGameSession /X.X:PersistentLevel.HDGameSession_1"
            return f"{path}.MaxPlayers = {self.max_players}\n"
        if name == "servertravel":
            if arguments[0] not in MAPS:
                return (
                    f"ERROR: The map '{arguments[0]}' is either short package name or does not "
                    "exist.\n"
                )
            if not self.loading:
                self.map = arguments[0]
                self.travels.append(self.map)
            return ""
        if name in ("kickid", "banid"):
            return self._remove(name == "banid", int(arguments[0]), " ".join(arguments[1:2]))
        if name == "addbots":
            for _ in range(int(arguments[0])):
                self.bots.append(self._next)
                self._next += 1
            return ""
        if name == "say":
            self.messages.append(re.sub(r"^\S+ ", "", command))
            return ""
        return f"Command not recognized: {command}"

    def _remove(self, ban: bool, number: int, reason: str) -> str:
        done = "banned" if ban else "kicked"
        good = (
            f"Player with id number '{number}' was successfully {done} from the server with reason "
            f"'{reason}'\n"
        )
        if number in self.bots and not ban:
            self.bots.remove(number)
            return good
        who = next((name for name, at in self.numbers.items() if at == number), "")
        if self.remove(who, reason) is None:
            return (
                f"Failed to {done[:-2]} specified player by id number with reason '{reason}', no "
                f"player with the id number '{number}' exists or the {done[:-2]} operation has "
                "failed!\n"
            )
        if ban:
            self.banned[who] = reason
        return good
