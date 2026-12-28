"""The game modes of CS:GO and CS2 and the stock maps made for them.

A mode is a pair of console variables, ``game_type`` and ``game_mode``. The server reads them
when it loads a map and runs the configuration of that mode (``gamemode_*.cfg``), which sets the
time limit, the number of rounds and the bots. The numbers and the maps come from the games' own
``gamemodes.txt``; which modes run was measured (docs/games/counter-strike.md).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from lanpilot.core.adapters import MapRef


@dataclass(frozen=True)
class GameMode:
    name: str
    game_type: str
    game_mode: str
    maps: tuple[str, ...]
    #: Whether a match is a number of rounds; the others end by time or when somebody has won.
    rounds: bool = True
    #: Whether LANPilot offers the mode's time limit.
    timed: bool = True


def _names(text: str) -> tuple[str, ...]:
    return tuple(text.split())


_CSGO_MAPS = _names(
    "cs_agency cs_assault cs_italy cs_militia cs_office de_ancient de_anubis de_cache de_canals "
    "de_cbble de_dust2 de_inferno de_mirage de_nuke de_overpass de_train de_tuscan de_vertigo"
)
CSGO_MODES = (
    GameMode("Casual", "0", "0", _CSGO_MAPS),
    GameMode("Competitive", "0", "1", _CSGO_MAPS),
    GameMode(
        "Wingman",
        "0",
        "2",
        _names(
            "de_boyard de_cbble de_chalice de_inferno de_lake de_overpass de_shortdust "
            "de_shortnuke de_train de_vertigo"
        ),
    ),
    GameMode(
        "Arms Race",
        "1",
        "0",
        _names(
            "ar_baggage ar_dizzy ar_lunacy ar_monastery ar_shoots de_lake de_safehouse de_stmarc"
        ),
        rounds=False,
    ),
    GameMode(
        "Demolition",
        "1",
        "1",
        _names("de_bank de_lake de_safehouse de_shortdust de_stmarc de_sugarcane"),
    ),
    GameMode("Deathmatch", "1", "2", _CSGO_MAPS, rounds=False),
    GameMode(
        "Danger Zone",
        "6",
        "0",
        _names("dz_blacksite dz_ember dz_sirocco dz_vineyard"),
        rounds=False,
        timed=False,
    ),
)

_CS2_BOMB_MAPS = _names(
    "de_ancient de_ancient_night de_anubis de_cache de_cbble de_dust2 de_inferno de_mirage "
    "de_nuke de_overpass de_train de_vertigo"
)
_CS2_MAPS = ("cs_italy", "cs_office", *_CS2_BOMB_MAPS)
CS2_MODES = (
    GameMode("Casual", "0", "0", _CS2_MAPS),
    GameMode("Competitive", "0", "1", _CS2_MAPS),
    GameMode(
        "Wingman",
        "0",
        "2",
        _names(
            "de_cbble de_debris de_eldorado de_inferno de_nuke de_overpass de_poseidon de_vertigo"
        ),
    ),
    GameMode(
        "Arms Race",
        "1",
        "0",
        _names("ar_baggage ar_pool_day ar_shoots ar_shoots_night"),
        rounds=False,
    ),
    # The server knows the mode, but the game brings no maps for it any more.
    GameMode("Demolition", "1", "1", _names("de_safehouse de_shortdust")),
    GameMode("Deathmatch", "1", "2", _CS2_MAPS, rounds=False),
    GameMode("Retakes", "0", "5", _CS2_BOMB_MAPS),
    GameMode("Rush", "0", "6", ("rush_001",)),
)


# The numbers' names in the games' gamemodes.txt: (game type, game mode).
CONFIG_NAMES = {
    ("0", "0"): ("classic", "casual"),
    ("0", "1"): ("classic", "competitive"),
    ("0", "2"): ("classic", "scrimcomp2v2"),
    ("0", "5"): ("classic", "retakes"),
    ("1", "0"): ("gungame", "gungameprogressive"),
    ("1", "1"): ("gungame", "gungametrbomb"),
    ("1", "2"): ("gungame", "deathmatch"),
    ("6", "0"): ("freeforall", "survival"),
}


def by_name(modes: Sequence[GameMode], name: str) -> GameMode | None:
    return next((mode for mode in modes if mode.name == name), None)


def by_numbers(modes: Sequence[GameMode], game_type: str, game_mode: str) -> GameMode | None:
    numbers = (game_type, game_mode)
    return next((mode for mode in modes if (mode.game_type, mode.game_mode) == numbers), None)


def sort_maps(modes: Sequence[GameMode], maps: Sequence[MapRef]) -> list[MapRef]:
    """Each stock map once per mode it is made for. Any other map, such as one from the
    workshop, stays without a game type: LANPilot cannot know what it is made for."""
    known = {name for mode in modes for name in mode.maps}
    by_key = {item.key: item for item in maps}
    return [
        MapRef(name, by_key[name].name, mode.name, by_key[name].extra)
        for mode in modes
        for name in mode.maps
        if name in by_key
    ] + [item for item in maps if item.key not in known]
