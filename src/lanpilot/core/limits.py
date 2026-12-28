"""Limits of a match: checking what an operator entered, and how the values are stored.

An operator sets the limits of one game type: 25 frags mean something else than 25 captured
flags. LANPilot keeps them per game type in ``servers.limits``, as a JSON object; NULL means
that it leaves the limits to the server.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from lanpilot.core.adapters import Limits
from lanpilot.core.adapters.base import LIMIT_KEY
from lanpilot.i18n import M

MOST = 1_000_000  # no field goes beyond it; bounds what is read back from the database
NUMBER = re.compile(r"[0-9]{1,7}")


class LimitError(ValueError):
    """The values do not fit the game. The message is safe to show."""


@dataclass(frozen=True)
class KeptLimits:
    """What LANPilot keeps in place on one server."""

    #: Game type ("" for a game without) -> field key -> value.
    by_game_type: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    #: The server's own values from before LANPilot changed them, where all game types share the
    #: variables (``GameAdapter.limits_shared``). They count for the other game types.
    own: Mapping[str, int] = field(default_factory=dict)

    def keeps(self, game_type: str) -> bool:
        return game_type in self.by_game_type

    def wanted(self, current: Limits) -> dict[str, int]:
        """The values that should be in place for what runs now; empty: whatever there is."""
        values = {**self.own, **self.by_game_type.get(current.game_type, {})}
        return {item.key: values[item.key] for item in current.fields if item.key in values}

    def with_values(
        self, game_type: str, values: Mapping[str, int], own: Mapping[str, int]
    ) -> KeptLimits:
        """Keep ``values``; ``own`` are the ones they replace, remembered only the first time."""
        kept = {**self.by_game_type.get(game_type, {}), **values}
        return KeptLimits({**self.by_game_type, game_type: kept}, {**own, **self.own})

    def without(self, game_type: str) -> KeptLimits:
        kept = {name: values for name, values in self.by_game_type.items() if name != game_type}
        return replace(self, by_game_type=kept) if kept else KeptLimits()


NOTHING_KEPT = KeptLimits()


def read_number(text: str) -> int | None:
    """What a form field holds: a whole number, or ``None`` if it was left empty."""
    text = text.strip()
    if not text:
        return None
    if not NUMBER.fullmatch(text):
        raise LimitError(M("Enter whole numbers."))
    return int(text)


def check(current: Limits, values: Mapping[str, int]) -> dict[str, int]:
    """``values`` if the game type that runs has these limits; raises ``LimitError`` otherwise."""
    fields = {item.key: item for item in current.fields}
    if not values:
        raise LimitError(M("Enter at least one value."))
    for key, value in values.items():
        item = fields.get(key)
        if item is None:
            raise LimitError(M("This game type does not have that limit."))
        if type(value) is not int or not item.least <= value <= item.most:
            raise LimitError(
                M(
                    "{limit}: enter a number between {least} and {most}.",
                    limit=item.label,
                    least=item.least,
                    most=item.most,
                )
            )
    return dict(values)


def in_place(current: Limits, wanted: Mapping[str, int]) -> bool:
    return all(current.values.get(key) == value for key, value in wanted.items())


def dump(kept: KeptLimits) -> str | None:
    if not kept.by_game_type:
        return None
    return json.dumps(
        {
            "game_types": {name: dict(values) for name, values in kept.by_game_type.items()},
            "own": dict(kept.own),
        },
        sort_keys=True,
    )


def load(stored: str | None) -> KeptLimits:
    """The stored limits; whatever is not as :func:`dump` writes it is left out."""
    if stored is None:
        return NOTHING_KEPT
    try:
        data = json.loads(stored)
        by_game_type = {
            name: values for name, raw in data["game_types"].items() if (values := _numbers(raw))
        }
        own = _numbers(data["own"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return NOTHING_KEPT
    return KeptLimits(by_game_type, own) if by_game_type else NOTHING_KEPT


def _numbers(raw: Mapping[str, object]) -> dict[str, int]:
    return {
        key: value
        for key, value in raw.items()
        if LIMIT_KEY.fullmatch(key) and type(value) is int and 0 <= value <= MOST
    }
