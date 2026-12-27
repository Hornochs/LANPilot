"""Bots of the simulated GoldSrc and Source servers, as the real ones were measured
(docs/games/counter-strike.md and docs/games/valve.md, "Bots"):

* ``bot_quota`` is the number of bots (``bot_quota_mode normal``) or of players to fill up
  to (``fill``); bots come and go as soon as it changes;
* ``bot_difficulty`` counts for bots that join afterwards;
* ``bot_kick`` removes every bot and sets the quota to 0;
* CS:GO and CS2 load all three with every map from the configuration of the game mode.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lanpilot.testing.rcon_players import SimulatedPlayer

DEFAULTS = {"quota": "0", "quota_mode": "normal", "difficulty": "1"}
GAME_MODE = {"quota": "10", "quota_mode": "fill", "difficulty": "1"}  # gamemode_casual.cfg
FIRST_BOT_ID = 100


@dataclass
class BotCommands:
    roster: list[SimulatedPlayer]
    prefix: str = "bot_"
    #: How the console prints a variable.
    variable: str = '"{name}" = "{value}" ( def. "0" )\n game notify replicated\n - What it does.\n'
    #: Whether there is a ``bot_quota_mode`` (not on GoldSrc).
    modes: bool = True
    #: Whether ``bot_kick`` needs the word "all" (TF2).
    kick_needs_all: bool = False
    #: What every map sets; ``None``: the values stay.
    map_defaults: dict[str, str] | None = None
    #: Whether the server ignores new values, e.g. because a plugin sets its own.
    stubborn: bool = False
    #: ``sv_auto_adjust_bot_difficulty`` (CS:GO and CS2; on unless switched off).
    adapt: bool | None = None
    values: dict[str, str] = field(default_factory=lambda: dict(DEFAULTS))
    _next_id: int = FIRST_BOT_ID

    def run(self, name: str, argument: str) -> str | None:
        """The answer to a command about bots; ``None`` if it is another command."""
        if name == "sv_auto_adjust_bot_difficulty" and self.adapt is not None:
            if argument:
                self.adapt = argument != "0"
                return ""
            on, off = ("true", "false") if "{name} =" in self.variable else ("1", "0")
            return self.variable.format(name=name, value=on if self.adapt else off)
        if not name.startswith(self.prefix):
            return None
        short = name.removeprefix(self.prefix)
        if short == "kick":
            if not self.kick_needs_all or argument == "all":
                self._kick_all()
            return ""
        if short not in self.values or (short == "quota_mode" and not self.modes):
            return None
        if not argument:
            return self.variable.format(name=name, value=self.values[short])
        if not self.stubborn:
            self.values[short] = argument
            self._adjust()
        return ""

    def map_loaded(self) -> None:
        if self.map_defaults is not None:
            self.values.update(self.map_defaults)
        self._adjust()

    @property
    def bots(self) -> list[SimulatedPlayer]:
        return [player for player in self.roster if player.bot]

    def _kick_all(self) -> None:
        if self.bots or not self.kick_needs_all:  # TF2 keeps the quota if nobody was kicked
            self.values["quota"] = "0"
        self.roster[:] = [player for player in self.roster if not player.bot]

    def _adjust(self) -> None:
        wanted = int(self.values["quota"])
        if self.values["quota_mode"] == "fill":
            wanted = max(0, wanted - (len(self.roster) - len(self.bots)))
        for bot in self.bots[wanted:]:
            self.roster.remove(bot)
        while len(self.bots) < wanted:
            self.roster.append(
                SimulatedPlayer(
                    self._next_id,
                    f"Bot{self._next_id}",
                    "BOT",
                    ping=0,
                    address="",
                    skill=int(self.values["difficulty"]),
                )
            )
            self._next_id += 1
