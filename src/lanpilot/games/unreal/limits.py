"""Limits as options of the address a level is loaded with (UT2004, TOXIKK).

The games read ``?TimeLimit=`` and ``?GoalScore=`` when a level starts, so a new value waits for
the next map LANPilot loads. The console's ``set`` would change the defaults of the class, which
belong to the server's configuration. An option stays in the address for the maps after it,
in every game type; LANPilot therefore sends the limits of the game type it loads each time, and
an empty option where it keeps none, which brings back the server's own value.

UT99 and UT3 know the same options, but write their values into the ini file themselves (UT99 when
the level starts, UT3 when it ends), so LANPilot offers no limits for them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from lanpilot.core.adapters import CommandRejectedError, LimitField, Limits
from lanpilot.i18n import M

TIME_LIMIT = LimitField("time", M("Time limit"), M("minutes"))
SCORE_LIMIT = LimitField("score", M("Score limit"))
FRAG_LIMIT = LimitField("score", M("Frag limit"))
CAPTURE_LIMIT = LimitField("score", M("Capture limit"))
OPTION_NAMES = ("TimeLimit", "GoalScore")


@dataclass(frozen=True)
class UrlLimit:
    field: LimitField
    option: str  # the option and the variable of the game type have the same name


class UrlLimits:
    """Mixin for an adapter; it adds :meth:`_limit_options` to what it loads."""

    _kept_limits: Mapping[str, Mapping[str, int]] = {}
    _limits_sent = False

    async def _url_limits(self) -> tuple[str, Sequence[UrlLimit], Mapping[str, int | None]]:
        """The game type that runs, its limits, and the values the running level uses."""
        raise NotImplementedError

    def keep_limits(self, kept: Mapping[str, Mapping[str, int]]) -> None:
        self._kept_limits = {name: dict(values) for name, values in kept.items()}

    async def read_limits(self) -> Limits:
        game_type, limits, running = await self._url_limits()
        kept = self._kept_limits.get(game_type, {})
        wanted = {item.field.key: kept.get(item.field.key) for item in limits}
        values = {
            key: running.get(key) if value is None else value for key, value in wanted.items()
        }
        waits = any(
            value is not None and value != running.get(key) for key, value in wanted.items()
        )
        return Limits(game_type, tuple(item.field for item in limits), values, pending=waits)

    async def set_limits(self, values: Mapping[str, int]) -> None:
        game_type, limits, _ = await self._url_limits()
        if not values.keys() <= {item.field.key for item in limits}:
            raise CommandRejectedError(M("These limits cannot be sent to the server."))
        kept = {**self._kept_limits.get(game_type, {}), **values}
        self._kept_limits = {**self._kept_limits, game_type: kept}

    def _limit_options(self, game_type: str, limits: Sequence[UrlLimit]) -> dict[str, str]:
        """The options to load a level of ``game_type`` with. None at all as long as LANPilot
        never set a limit on this server, so its command line keeps the last word."""
        if not self._kept_limits and not self._limits_sent:
            return {}
        kept = self._kept_limits.get(game_type, {})
        self._limits_sent = bool(kept)
        if not limits:
            # The options of the other game types are still in the address.
            return dict.fromkeys(OPTION_NAMES, "")
        return {
            item.option: f"{kept[item.field.key]:d}" if item.field.key in kept else ""
            for item in limits
        }


def as_url(options: Mapping[str, str]) -> str:
    return "".join(f"?{name}={value}" for name, value in options.items())
