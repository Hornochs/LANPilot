"""The order of the maps: what LANPilot keeps, and how it compares with the server.

LANPilot stores the rotation an operator set in ``servers.rotation``, as a JSON object; NULL
means that it leaves the order to the server. Beside it stands the list the server had before,
because that tells two things apart: a server that has *that* list again was restarted, and one
that has a *third* list got it from somebody else, for example from an Ansible playbook. The
first is set right without asking, about the second an operator decides.

Entries are kept by map name and game type, not by the id of a map list's row: reading the list
again gives all rows new ids.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from lanpilot.core.adapters import MapRef, Rotation, RotationScope, RotationStorage
from lanpilot.core.maps import MAX_GAME_TYPE_LENGTH, MAX_KEY_LENGTH, MAX_NAME_LENGTH
from lanpilot.core.maps import MAX_MAPS as MAX_LISTED
from lanpilot.db.models import ServerMap
from lanpilot.i18n import M

MAX_MAPS = 300  # in a list an operator puts together; a server's own may be longer


class RotationError(ValueError):
    """The maps cannot be a rotation. The message is safe to show."""


class Standing(StrEnum):
    """How the server's list stands to the one LANPilot keeps."""

    IN_PLACE = "in_place"
    RETURNED = "returned"  # the server was restarted and has the list from before again
    DIFFERENT = "different"  # somebody else changed it


def identity(item: MapRef) -> tuple[str, str]:
    return (item.key.lower(), item.game_type or "")


def cleaned(maps: Iterable[MapRef]) -> tuple[MapRef, ...]:
    """Every map once per game type, bounded and printable."""
    kept: dict[tuple[str, str], MapRef] = {}
    for item in maps:
        name, game_type = item.name or None, item.game_type or None
        if (
            not _text(item.key, MAX_KEY_LENGTH)
            or (game_type and not _text(game_type, MAX_GAME_TYPE_LENGTH))
            or len(kept) >= MAX_LISTED
        ):
            continue
        if name and not _text(name, MAX_NAME_LENGTH):
            name = None
        kept.setdefault(identity(item), MapRef(item.key, name, game_type))
    return tuple(kept.values())


def _text(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable()


def same_order(first: Iterable[MapRef], second: Iterable[MapRef]) -> bool:
    """Whether both play the same maps in the same order. A rotation is a circle: where the list
    begins makes no difference."""
    one, two = [identity(item) for item in first], [identity(item) for item in second]
    if len(one) != len(two):
        return False
    if not one:
        return True
    if one[0] not in two:
        return False
    start = two.index(one[0])  # every map is in it only once
    return one == two[start:] + two[:start]


def same_maps(first: Iterable[MapRef], second: Iterable[MapRef]) -> bool:
    return {identity(item) for item in first} == {identity(item) for item in second}


def same_map(one: MapRef, two: MapRef) -> bool:
    """A server does not always name the game type; then the map alone counts."""
    if one.key.lower() != two.key.lower():
        return False
    return not one.game_type or not two.game_type or one.game_type == two.game_type


@dataclass(frozen=True)
class KeptRotation:
    """One list LANPilot keeps."""

    maps: tuple[MapRef, ...]
    #: What the server had before LANPilot set its list.
    own: tuple[MapRef, ...] = ()
    own_source: str = ""
    #: The entry played last, or -1. The one behind it comes next.
    position: int = -1
    #: The level that ran when ``position`` was brought up to date: map and game type.
    seen: tuple[str, str] | None = None
    #: Whether another map of the list was loaded than the one that was next, so that the
    #: server's own idea of what comes next is off. Not stored.
    adrift: bool = field(default=False, compare=False)

    @property
    def next_index(self) -> int:
        return (self.position + 1) % len(self.maps)

    @property
    def next(self) -> MapRef:
        return self.maps[self.next_index]

    def index_of(self, current: MapRef) -> int | None:
        same = [i for i, item in enumerate(self.maps) if item.key.lower() == current.key.lower()]
        exact = [i for i in same if (self.maps[i].game_type or "") == (current.game_type or "")]
        found = exact or same
        return found[0] if found else None

    def arrived(self, current: MapRef) -> KeptRotation:
        """Another level may run now. A map that is not in the list changes nothing about which
        one comes next."""
        level = identity(current)
        if level == self.seen:
            return self
        index = self.index_of(current)
        if index is None:
            return replace(self, seen=level)
        adrift = self.adrift or index != self.next_index
        return replace(self, seen=level, position=index, adrift=adrift)

    def with_next(self, index: int) -> KeptRotation:
        return replace(self, position=index - 1, adrift=False)

    def with_maps(self, maps: tuple[MapRef, ...], current: MapRef | None) -> KeptRotation:
        """Another list; it goes on behind the map that runs, or behind the one played last."""
        changed = replace(self, maps=maps, position=-1, adrift=False)
        last = self.maps[self.position] if 0 <= self.position < len(self.maps) else None
        for item in (current, last):
            if item is not None and (index := changed.index_of(item)) is not None:
                changed = replace(changed, position=index)
                break
        return replace(changed, seen=identity(current) if current is not None else None)


#: Game type ("" where one list counts for all) -> the list kept for it.
KeptRotations = Mapping[str, KeptRotation]


def standing(kept: KeptRotation, current: Rotation, storage: RotationStorage) -> Standing:
    maps = cleaned(current.maps)
    if storage is RotationStorage.STEERED or same_order(kept.maps, maps):
        return Standing.IN_PLACE
    if storage is RotationStorage.MEMORY and (
        same_order(kept.own, maps) or (current.shuffled and same_maps(kept.own, maps))
    ):
        return Standing.RETURNED
    return Standing.DIFFERENT


def check(
    wanted: Sequence[tuple[str, str]], known: Iterable[MapRef], scope: RotationScope
) -> tuple[MapRef, ...]:
    """The entries of a form as maps. Only maps LANPilot knows of go to a server."""
    if not wanted:
        raise RotationError(M("Add at least one map."))
    if len(wanted) > MAX_MAPS:
        raise RotationError(M("A rotation has at most {most} maps.", most=MAX_MAPS))
    by_identity: dict[tuple[str, str], MapRef] = {}
    for item in known:
        by_identity.setdefault((item.key, item.game_type or ""), item)
    maps = []
    for key, game_type in wanted:
        found = by_identity.get((key, game_type if scope is RotationScope.MIXED else ""))
        if found is None:
            raise RotationError(M("{key} is not in this server's map list.", key=key[:100]))
        maps.append(found)
    result = cleaned(maps)
    if len(result) != len(maps):
        raise RotationError(M("Every map can be in the rotation only once."))
    return result


def offered(
    rows: Iterable[ServerMap],
    scope: RotationScope,
    game_type: str,
    common_game_types: Sequence[str],
    fits: Callable[[ServerMap], bool],
) -> list[MapRef]:
    """The maps an operator can put into a rotation."""
    found: dict[tuple[str, str], MapRef] = {}
    for row in rows:
        if not fits(row):
            continue
        if scope is RotationScope.PER_GAME_TYPE and not (
            row.game_type == game_type or (not row.game_type and game_type in common_game_types)
        ):
            continue
        own_type = row.game_type if scope is RotationScope.MIXED else ""
        found.setdefault((row.key.lower(), own_type), MapRef(row.key, row.name, own_type or None))
    return sorted(found.values(), key=lambda item: (item.game_type or "", item.label.lower()))


def all_maps(kept: KeptRotations) -> list[MapRef]:
    """Every map of the lists LANPilot keeps and of the ones the server had before."""
    found: dict[tuple[str, str], MapRef] = {}
    for one in kept.values():
        for item in (*one.own, *one.maps):
            found.setdefault(identity(item), item)
    return list(found.values())


# --- storing ---------------------------------------------------------------------------


def dump(kept: KeptRotations) -> str | None:
    if not kept:
        return None
    return json.dumps(
        {
            game_type: {
                "maps": _dump_maps(item.maps),
                "own": _dump_maps(item.own),
                "own_source": item.own_source,
                "position": item.position,
                "seen": item.seen,
            }
            for game_type, item in kept.items()
        },
        sort_keys=True,
    )


def _dump_maps(maps: Iterable[MapRef]) -> list[list[str]]:
    return [[item.key, item.game_type or "", item.name or ""] for item in maps]


def load(stored: str | None) -> KeptRotations:
    """The stored rotations; whatever is not as :func:`dump` writes it is left out."""
    if stored is None:
        return {}
    try:
        data = json.loads(stored)
        return {
            str(game_type): kept
            for game_type, raw in data.items()
            if (kept := _load_one(raw)) is not None
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        return {}


def _load_one(raw: Mapping[str, object]) -> KeptRotation | None:
    maps = _load_maps(raw["maps"])
    if not maps:
        return None
    position, seen, source = raw["position"], raw["seen"], raw["own_source"]
    return KeptRotation(
        maps,
        _load_maps(raw["own"]),
        source if isinstance(source, str) else "",
        position if type(position) is int and -1 <= position < len(maps) else -1,
        (str(seen[0]), str(seen[1])) if isinstance(seen, list) and len(seen) == 2 else None,
    )


def _load_maps(raw: object) -> tuple[MapRef, ...]:
    if not isinstance(raw, list):
        return ()
    return cleaned(MapRef(key, name or None, game_type or None) for key, game_type, name in raw)
