"""The one place where actions on game servers are carried out.

Every action goes through ``Actions._perform``: it checks the role, the server and the
capability, runs the operation serialised with the poll loop, writes the audit entry
whether it worked or not, and asks for a fresh status. Routes do not talk to adapters
themselves.

Actions use a database session of their own, so a failure can be rolled back without
touching the objects the web request has loaded.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from weakref import WeakKeyDictionary

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lanpilot import audit, i18n
from lanpilot.auth.roles import Role
from lanpilot.core import bots, limits, maps, rotation, servers
from lanpilot.core.adapters import (
    AdapterError,
    BotMode,
    BotSettings,
    Capability,
    CommandList,
    CommandRejectedError,
    GameAdapter,
    Limits,
    MapRef,
    Player,
    RestartMode,
    Rotation,
    RotationFile,
    RotationStorage,
)
from lanpilot.core.commands import clean_commands
from lanpilot.core.limits import KeptLimits
from lanpilot.core.rotation import KeptRotation, KeptRotations, Standing
from lanpilot.core.runtime import (
    INTERNAL_ERROR,
    ServerBusyError,
    ServerManager,
    ServerState,
    rotation_detail,
)
from lanpilot.db.models import ServerMap
from lanpilot.i18n import M

logger = logging.getLogger(__name__)

ACTION_TIMEOUT_SECONDS = 15.0
# Player lists are shared for this long: every open server page asks for one on each live
# update, and each query takes the server's lock that actions need too.
PLAYER_LIST_MAX_AGE_SECONDS = 3.0
BUSY = M("The server is busy with other requests; try again in a moment.")
MAX_PLAYERS = 256
MAX_PLAYER_TEXT = 64
MAX_REASON_LENGTH = 100
MAX_COMMAND_LENGTH = 500
MAX_CONSOLE_OUTPUT = 64 * 1024
CONSOLE_OFF = M("The console is switched off (enable_console in the configuration).")
# The commands of a server change only with its version or its plugins.
COMMAND_LIST_MAX_AGE_SECONDS = 600.0

Operation = Callable[[GameAdapter, AsyncSession], Awaitable[str]]


class ActionError(Exception):
    """An action was refused or failed. The message is safe to show; ``status`` is the HTTP
    status that fits."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Actor:
    """Who is acting. Plain values, so it stays valid whatever happens to a session."""

    user_id: int
    username: str
    role: Role
    ip: str | None = None


# Console commands that set a password: only the command's name goes into the audit log,
# e.g. "rcon_password", "sv_password", "SetServerPassword" or "set ... AdminPassword".
SECRET_IN_COMMAND = re.compile(r"pass(word|wd)?|secret|key", re.IGNORECASE)


def audited_command(command: str) -> str:
    """The command as the audit log keeps it: at most 200 characters, and for a command
    that may carry a password only its first word."""
    if SECRET_IN_COMMAND.search(command):
        words = command.split(maxsplit=1)
        return f"{words[0][:64] if words else ''} (arguments not recorded)"
    return command[:200]


class Actions:
    def __init__(
        self,
        manager: ServerManager,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        console_enabled: bool = False,
    ) -> None:
        self._manager = manager
        self._sessionmaker = sessionmaker
        self._console_enabled = console_enabled
        self._player_lists: dict[int, tuple[float, list[Player]]] = {}
        self._player_queries: dict[int, asyncio.Task[list[Player]]] = {}
        self._command_lists: WeakKeyDictionary[GameAdapter, tuple[float, CommandList]] = (
            WeakKeyDictionary()
        )

    @property
    def console_enabled(self) -> bool:
        return self._console_enabled

    async def _perform(
        self,
        actor: Actor,
        server_id: int,
        *,
        action: str,
        required_role: Role,
        capability: Capability,
        detail: Mapping[str, object],
        operation: Operation,
        db: AsyncSession,
        talks_to_server: bool = True,
    ) -> str:
        """Run ``operation`` and return its success message; raise ``ActionError`` otherwise.

        ``talks_to_server`` is false for an operation that only changes what LANPilot has
        stored: its success says nothing about the server.
        """

        async def record(extra: Mapping[str, object], *, success: bool) -> None:
            audit.record(
                db,
                action=action,
                actor_id=actor.user_id,
                actor_name=actor.username,
                target_type="server",
                target_id=server_id,
                detail={**detail, **extra},
                ip=actor.ip,
                success=success,
            )
            await db.commit()

        async def refused(message: str, status: int) -> ActionError:
            await db.rollback()  # drop whatever the operation had begun to change
            await record({"error": str(message)}, success=False)
            return ActionError(message, status=status)

        manager = self._manager
        if not actor.role.allows(required_role):
            raise await refused(M("This needs the {role} role.", role=required_role.value), 403)
        state = manager.state(server_id)
        if state is None:
            raise ActionError(M("This server does not exist."), status=404)
        if not state.enabled:
            raise await refused(M("This server is disabled."), 409)
        if not state.usable:
            raise await refused(state.error or M("This server is not set up correctly."), 409)
        if not state.can(capability):
            raise await refused(
                M("{adapter_name} does not support this.", adapter_name=state.adapter_name), 400
            )

        try:
            message = await manager.call(
                server_id, lambda adapter: operation(adapter, db), seconds=ACTION_TIMEOUT_SECONDS
            )
        except ServerBusyError:
            raise await refused(BUSY, 503) from None
        except TimeoutError:
            seconds = f"{ACTION_TIMEOUT_SECONDS:.0f}"
            raise await refused(
                M("The server did not answer within {seconds} seconds.", seconds=seconds), 504
            ) from None
        except AdapterError as exc:
            raise await refused(i18n.message_of(exc) or type(exc).__name__, 502) from exc
        except LookupError:
            raise ActionError(M("This server does not exist."), status=404) from None
        except Exception:
            logger.exception("action %s on server %s failed unexpectedly", action, server_id)
            raise await refused(INTERNAL_ERROR, 500) from None

        await record({"server": state.name}, success=True)
        if talks_to_server:
            manager.set_control_error(server_id, None)  # the password evidently works
            manager.poll_soon(server_id)
        return message

    async def change_map(
        self, actor: Actor, server_id: int, map_id: int, game_type: str | None = None
    ) -> str:
        """Switch to a map from the server's stored list, identified by its row id.

        ``game_type`` is the game type an operator chose for it. A map that goes with every game
        type needs it to change the type; for the others it must be the map's own.
        """
        async with self._sessionmaker() as db:
            row = await maps.get_map(db, server_id, map_id)
            if row is None:
                # Nothing was sent anywhere, so there is nothing to audit.
                raise ActionError(M("Pick a map from this server's list."), status=400)
            target = maps.to_ref(row)
            state = self._manager.state(server_id)
            if game_type and not row.game_type:
                if state is None or game_type not in state.common_game_types:
                    raise ActionError(M("Pick a game type from the list."), status=400)
                target = replace(target, game_type=game_type)
            elif game_type and game_type != row.game_type:
                raise ActionError(M("This map does not go with that game type."), status=400)
            label = row.label

            async def operation(adapter: GameAdapter, _db: AsyncSession) -> str:
                await adapter.change_map(target)
                self._manager.map_loads(server_id)
                return f"Map changed to {label}."

            return await self._perform(
                actor,
                server_id,
                action="server.change_map",
                required_role=Role.OPERATOR,
                capability=Capability.MAP_CHANGE,
                detail={"map": row.key, "game_type": target.game_type or ""},
                operation=operation,
                db=db,
            )

    async def restart(self, actor: Actor, server_id: int, mode: RestartMode) -> str:
        async def operation(adapter: GameAdapter, _db: AsyncSession) -> str:
            await adapter.restart(mode)
            if mode is RestartMode.SOFT:
                return "The match was restarted."
            self._manager.map_loads(server_id)
            return "The level was reloaded."

        soft = mode is RestartMode.SOFT
        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.restart",
                required_role=Role.OPERATOR,
                capability=Capability.RESTART_SOFT if soft else Capability.RESTART_HARD,
                detail={"mode": mode.value},
                operation=operation,
                db=db,
            )

    async def set_bots(
        self, actor: Actor, server_id: int, count: int, mode: BotMode, level: str
    ) -> str:
        """Set number and difficulty of the bots and keep them in place: LANPilot sets them
        again when the server has others after a map change or restart. They are stored once
        the server has taken them."""
        wanted = BotSettings(count, mode, level)
        state = self._manager.state(server_id)
        if state is None:
            raise ActionError(M("This server does not exist."), status=404)
        if state.bot_options is not None:  # else _perform() refuses
            try:
                bots.check(
                    state.bot_options, wanted, state.status.max_players if state.status else 0
                )
            except bots.BotSettingsError as exc:
                # Nothing was sent anywhere, so there is nothing to audit.
                raise ActionError(i18n.message_of(exc), status=400) from None

        async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
            await adapter.set_bots(wanted)
            current = await adapter.read_bots()
            if current != wanted:
                raise CommandRejectedError(M("The server did not take the bot settings over."))
            await self._store_bots(db, server_id, wanted)
            self._manager.bots_set(server_id, wanted, current)
            return "The bots were set."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.set_bots",
                required_role=Role.OPERATOR,
                capability=Capability.BOTS,
                detail=bots.describe(wanted),
                operation=operation,
                db=db,
            )

    async def release_bots(self, actor: Actor, server_id: int) -> str:
        """Stop keeping the bot settings in place. Nothing is sent: the server goes on with
        them until its own configuration sets others."""

        async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
            await self._store_bots(db, server_id, None)
            adapter.forget_bots()
            self._manager.bots_released(server_id)
            return "The server decides about its bots."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.release_bots",
                required_role=Role.OPERATOR,
                capability=Capability.BOTS,
                detail={},
                operation=operation,
                db=db,
                talks_to_server=False,
            )

    @staticmethod
    async def _store_bots(db: AsyncSession, server_id: int, wanted: BotSettings | None) -> None:
        server = await servers.get_server(db, server_id)
        if server is None:
            raise LookupError(server_id)
        server.bots = bots.dump(wanted) if wanted is not None else None
        await db.flush()

    async def set_limits(
        self, actor: Actor, server_id: int, game_type: str, values: Mapping[str, int]
    ) -> str:
        """Set limits of the game type that runs and keep them for it: LANPilot sets them again
        whenever the server runs this game type with others.

        ``game_type`` is the one the operator saw. If the server runs another one by now, the
        numbers mean something else and nothing is set."""

        async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
            before = await self._limits_of(adapter, game_type)
            try:
                wanted = limits.check(before, values)
            except limits.LimitError as exc:
                raise CommandRejectedError(i18n.message_of(exc)) from None
            await adapter.set_limits(wanted)
            current = await adapter.read_limits()
            if current.game_type != before.game_type or not limits.in_place(current, wanted):
                raise CommandRejectedError(M("The server did not take the limits over."))
            own = {
                key: value
                for key in (wanted if adapter.limits_shared else ())
                if (value := before.values.get(key)) is not None
            }
            kept = await self._kept_limits(db, server_id)
            kept = kept.with_values(current.game_type, wanted, own)
            await self._store_limits(db, server_id, kept)
            self._manager.limits_decided(server_id, kept, current)
            return "The limits were set."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.set_limits",
                required_role=Role.OPERATOR,
                capability=Capability.LIMITS,
                detail={**values, "game_type": game_type[:100]},
                operation=operation,
                db=db,
            )

    async def release_limits(self, actor: Actor, server_id: int, game_type: str) -> str:
        """Stop keeping the limits of a game type. Nothing is sent: they stay as they are until
        the server's own configuration sets others. Only where all game types share them
        LANPilot puts back what the server had before it changed them."""
        state = self._manager.state(server_id)
        shared = state is not None and bool(state.limits_kept.own)

        async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
            kept = await self._kept_limits(db, server_id)
            current = None
            if kept.own:
                current = await self._limits_of(adapter, game_type)
                if own := KeptLimits(own=kept.own).wanted(current):
                    await adapter.set_limits(own)
                    current = await adapter.read_limits()
            kept = kept.without(game_type)
            await self._store_limits(db, server_id, kept)
            self._manager.limits_decided(server_id, kept, current)
            return "The server decides about its limits."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.release_limits",
                required_role=Role.OPERATOR,
                capability=Capability.LIMITS,
                detail={"game_type": game_type[:100]},
                operation=operation,
                db=db,
                talks_to_server=shared,
            )

    @staticmethod
    async def _limits_of(adapter: GameAdapter, game_type: str) -> Limits:
        current = await adapter.read_limits()
        if current.game_type != game_type:
            raise CommandRejectedError(
                M("The server runs another game type by now. Check the limits and try again.")
            )
        return current

    @staticmethod
    async def _kept_limits(db: AsyncSession, server_id: int) -> KeptLimits:
        server = await servers.get_server(db, server_id)
        if server is None:
            raise LookupError(server_id)
        return limits.load(server.limits)

    @staticmethod
    async def _store_limits(db: AsyncSession, server_id: int, kept: KeptLimits) -> None:
        server = await servers.get_server(db, server_id)
        if server is None:
            raise LookupError(server_id)
        server.limits = limits.dump(kept)
        await db.flush()

    # --- the order of the maps ------------------------------------------------------------

    async def look_at_rotation(self, server_id: int) -> str | None:
        """Read the order of the maps for a page. Returns why that failed, if it did; reading
        only, so no audit entry."""
        state = self._manager.state(server_id)
        if state is None or not state.usable or not state.can(Capability.ROTATION):
            return None

        async def operation(adapter: GameAdapter) -> None:
            self._manager.rotation_read(server_id, await adapter.read_rotation())

        try:
            await self._manager.call(server_id, operation, seconds=ACTION_TIMEOUT_SECONDS)
        except ServerBusyError:
            return BUSY
        except TimeoutError:
            return M("The server did not answer in time.")
        except AdapterError as exc:
            return i18n.message_of(exc) or type(exc).__name__
        except LookupError:
            return None
        except Exception:
            logger.exception("reading the rotation of server %s failed unexpectedly", server_id)
            return INTERNAL_ERROR
        self._manager.poll_soon(server_id)  # it may have to be set right
        return None

    async def offered_maps(
        self, db: AsyncSession, state: ServerState, game_type: str
    ) -> list[MapRef]:
        """The maps that can be put into a server's rotation."""
        runtime = self._manager.get(state.server_id)
        adapter = runtime.adapter if runtime is not None else None
        if adapter is None:
            return []

        def fits(row: ServerMap) -> bool:
            return adapter.playable(row.key) and adapter.in_rotation(maps.to_ref(row))

        return rotation.offered(
            await maps.list_maps(db, state.server_id),
            state.rotation_scope,
            game_type,
            state.common_game_types,
            fits,
        )

    async def set_rotation(
        self, actor: Actor, server_id: int, game_type: str, wanted: Sequence[tuple[str, str]]
    ) -> str:
        """Set the order of the maps and keep it. ``wanted`` are map name and game type of every
        entry; ``game_type`` is the one whose list the operator saw."""
        async with self._sessionmaker() as db:
            state = self._manager.state(server_id)
            if state is None:
                raise ActionError(M("This server does not exist."), status=404)
            known = await self.offered_maps(db, state, game_type)
            kept = state.rotations_kept.get(game_type)
            known += kept.maps if kept is not None else ()
            if state.rotation is not None and state.rotation.game_type == game_type:
                known += rotation.cleaned(state.rotation.maps)  # e.g. a list to start from
            try:
                chosen = rotation.check(wanted, known, state.rotation_scope)
            except rotation.RotationError as exc:
                # Nothing was sent anywhere, so there is nothing to audit.
                raise ActionError(i18n.message_of(exc), status=400) from None

            async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
                before = await self._rotation_of(adapter, game_type)
                running = _running(self._manager.state(server_id))
                lists = await self._kept_rotations(db, server_id)
                kept = lists.get(game_type)
                if kept is None:
                    kept = KeptRotation((), rotation.cleaned(before.maps), before.source)
                elif rotation.standing(kept, before, _storage(adapter)) is Standing.DIFFERENT:
                    # Somebody gave the server another list: that is its own from now on.
                    kept = replace(
                        kept, own=rotation.cleaned(before.maps), own_source=before.source
                    )
                kept = kept.with_maps(chosen, running)
                await self._put_rotation(adapter, db, server_id, lists, game_type, kept)
                return "The map rotation was set."

            return await self._perform(
                actor,
                server_id,
                action="server.set_rotation",
                required_role=Role.OPERATOR,
                capability=Capability.ROTATION,
                detail=rotation_detail(game_type[:100], KeptRotation(chosen)),
                operation=operation,
                db=db,
            )

    async def play_next(
        self, actor: Actor, server_id: int, game_type: str, key: str, entry_type: str
    ) -> str:
        """Let the rotation go on with one of its maps when the match that runs is over."""

        async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
            if not adapter.rotation_takes_next or _storage(adapter) is RotationStorage.BY_HAND:
                raise CommandRejectedError(M("This game cannot be told which map comes next."))
            before = await self._rotation_of(adapter, game_type)
            lists = await self._kept_rotations(db, server_id)
            kept = lists.get(game_type)
            wanted = MapRef(key, None, entry_type or None)
            identities = [rotation.identity(item) for item in kept.maps] if kept else []
            if kept is None or rotation.identity(wanted) not in identities:
                raise CommandRejectedError(M("This map is no longer in the rotation."))
            if rotation.standing(kept, before, _storage(adapter)) is Standing.DIFFERENT:
                raise CommandRejectedError(
                    M("The server has another map rotation by now. Decide first which one counts.")
                )
            kept = kept.with_next(identities.index(rotation.identity(wanted)))
            await self._put_rotation(adapter, db, server_id, lists, game_type, kept)
            return f"{kept.next.label} comes next."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.play_next",
                required_role=Role.OPERATOR,
                capability=Capability.ROTATION,
                detail={"map": key[:200], "game_type": entry_type[:100] or game_type[:100]},
                operation=operation,
                db=db,
            )

    async def adopt_rotation(self, actor: Actor, server_id: int, game_type: str) -> str:
        """Take over the list the server has. Nothing is sent."""
        detail: dict[str, object] = {}

        async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
            before = await self._rotation_of(adapter, game_type)
            found = rotation.cleaned(before.maps)
            if not found:
                raise CommandRejectedError(M("The server has no map rotation to take over."))
            lists = await self._kept_rotations(db, server_id)
            running = _running(self._manager.state(server_id))
            kept = KeptRotation(found, found, before.source).with_maps(found, running)
            detail.update(rotation_detail(game_type[:100], kept))
            lists = {**lists, game_type: kept}
            await self._store_rotations(db, server_id, lists)
            self._manager.rotation_decided(server_id, lists, before)
            return "The server's map rotation was taken over."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.adopt_rotation",
                required_role=Role.OPERATOR,
                capability=Capability.ROTATION,
                detail=detail,
                operation=operation,
                db=db,
            )

    async def release_rotation(self, actor: Actor, server_id: int, game_type: str) -> str:
        """Leave the order of the maps to the server again. It gets back the list it had, unless
        somebody has given it another one meanwhile."""

        async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
            before = await self._rotation_of(adapter, game_type)
            lists = dict(await self._kept_rotations(db, server_id))
            kept = lists.pop(game_type, None)
            storage = _storage(adapter)
            current = before
            if (
                kept is not None
                and storage is not RotationStorage.BY_HAND
                and rotation.standing(kept, before, storage) is Standing.IN_PLACE
                and (kept.own != kept.maps or storage is RotationStorage.STEERED)
                # An empty list in a file would leave the server without maps.
                and (kept.own or storage is not RotationStorage.FILE)
            ):
                await adapter.set_rotation(kept.own, 0, kept.own_source)
                current = await adapter.read_rotation()
                if not rotation.same_order(kept.own, rotation.cleaned(current.maps)):
                    raise CommandRejectedError(
                        M("The server did not take its earlier map rotation back.")
                    )
            await self._store_rotations(db, server_id, lists)
            self._manager.rotation_decided(server_id, lists, current)
            return "The server decides about its map rotation."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.release_rotation",
                required_role=Role.OPERATOR,
                capability=Capability.ROTATION,
                detail={"game_type": game_type[:100]},
                operation=operation,
                db=db,
            )

    async def rotation_file(self, server_id: int, game_type: str) -> RotationFile | None:
        """The kept rotation, or else the server's, as a file for its configuration."""
        runtime = self._manager.get(server_id)
        if runtime is None or runtime.adapter is None:
            return None
        state = runtime.state
        kept = state.rotations_kept.get(game_type)
        chosen: tuple[MapRef, ...] = kept.maps if kept is not None else ()
        if kept is None and state.rotation is not None and state.rotation.game_type == game_type:
            chosen = rotation.cleaned(state.rotation.maps)
        if not chosen or not state.can(Capability.ROTATION):
            return None
        try:
            return await runtime.adapter.rotation_file(chosen, game_type)
        except AdapterError as exc:
            raise ActionError(i18n.message_of(exc) or type(exc).__name__, status=502) from exc

    async def _put_rotation(
        self,
        adapter: GameAdapter,
        db: AsyncSession,
        server_id: int,
        lists: KeptRotations,
        game_type: str,
        kept: KeptRotation,
    ) -> None:
        """Send one list, read it back, and store it once the server has it."""
        storage = _storage(adapter)
        current = None
        if storage is not RotationStorage.BY_HAND:
            await adapter.set_rotation(kept.maps, kept.next_index)
            current = await adapter.read_rotation()
            taken = rotation.standing(kept, current, storage) is Standing.IN_PLACE
            if current.next is not None and adapter.rotation_takes_next:
                taken = taken and rotation.same_map(current.next, kept.next)
            elif storage is RotationStorage.STEERED:
                taken = False
            if not taken:
                raise CommandRejectedError(M("The server did not take the map rotation over."))
        lists = {**lists, game_type: kept}
        await self._store_rotations(db, server_id, lists)
        self._manager.rotation_decided(server_id, lists, current)

    @staticmethod
    async def _rotation_of(adapter: GameAdapter, game_type: str) -> Rotation:
        current = await adapter.read_rotation()
        if current.game_type != game_type:
            raise CommandRejectedError(
                M("The server runs another game type by now. Check the rotation and try again.")
            )
        return current

    @staticmethod
    async def _kept_rotations(db: AsyncSession, server_id: int) -> KeptRotations:
        server = await servers.get_server(db, server_id)
        if server is None:
            raise LookupError(server_id)
        # Not a copy from before the lock: the poll loop writes how far the list was played.
        await db.refresh(server)
        return rotation.load(server.rotation)

    @staticmethod
    async def _store_rotations(db: AsyncSession, server_id: int, kept: KeptRotations) -> None:
        server = await servers.get_server(db, server_id)
        if server is None:
            raise LookupError(server_id)
        server.rotation = rotation.dump(kept)
        await db.flush()

    async def say(self, actor: Actor, server_id: int, message: str) -> str:
        """Show a message to everybody on the server."""
        state = self._manager.state(server_id)
        if state is None:
            raise ActionError(M("This server does not exist."), status=404)
        text = clean_text(message, len(message))
        if not text:
            raise ActionError(M("Enter a message."), status=400)
        if len(text) > state.chat_max_length:
            raise ActionError(
                M(
                    "The message is longer than {most} characters.",
                    most=state.chat_max_length,
                ),
                status=400,
            )

        async def operation(adapter: GameAdapter, _db: AsyncSession) -> str:
            await adapter.say(text)
            return "The message was sent."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.say",
                required_role=Role.OPERATOR,
                capability=Capability.CHAT,
                detail={"message": text},
                operation=operation,
                db=db,
            )

    async def add_map(self, actor: Actor, server_id: int, key: str) -> str:
        """Add a map the server has but does not list, after the server confirmed it."""
        key = key.strip()
        if not key or len(key) > maps.MAX_KEY_LENGTH or not key.isprintable():
            raise ActionError(M("Enter the map's file name as the server knows it."), status=400)
        async with self._sessionmaker() as db:
            if await maps.find_map(db, server_id, key) is not None:
                raise ActionError(M("This map is already in the list."), status=409)

            async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
                found = await adapter.look_up_map(key)
                try:
                    row = await maps.add_manual(db, server_id, found, adapter.id)
                except ValueError as exc:
                    raise CommandRejectedError(i18n.message_of(exc)) from None
                return f"{row.label} was added to the map list."

            return await self._perform(
                actor,
                server_id,
                action="server.add_map",
                required_role=Role.ADMIN,
                capability=Capability.MANUAL_MAPS,
                detail={"map": key[:200]},
                operation=operation,
                db=db,
            )

    async def refresh_maps(self, actor: Actor, server_id: int) -> str:
        """Ask the server for its maps again and replace the stored list."""

        async def operation(adapter: GameAdapter, db: AsyncSession) -> str:
            reported = await adapter.list_maps()
            count = await maps.replace_reported(db, server_id, reported, adapter.id)
            self._manager.maps_read(adapter.id, reported)
            return f"The server lists {count} maps."

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.refresh_maps",
                required_role=Role.OPERATOR,
                capability=Capability.MAP_LIST,
                detail={},
                operation=operation,
                db=db,
            )

    # --- players and console (phase 5) ----------------------------------------------------

    async def list_players(self, server_id: int) -> list[Player]:
        """The players on the server right now. Reading only: no role check beyond being
        signed in (done by the route), and no audit entry."""
        state = self._manager.state(server_id)
        if state is None:
            raise ActionError(M("This server does not exist."), status=404)
        if not state.usable or not state.can(Capability.PLAYERS):
            raise ActionError(
                M("{adapter_name} cannot list players.", adapter_name=state.adapter_name),
                status=400,
            )
        cached = self._player_lists.get(server_id)
        if cached is not None and time.monotonic() - cached[0] < PLAYER_LIST_MAX_AGE_SECONDS:
            return list(cached[1])
        # One query per server at a time; everyone who asks meanwhile shares its answer.
        query = self._player_queries.get(server_id)
        if query is None:
            query = asyncio.create_task(self._query_players(server_id))
            self._player_queries[server_id] = query
            query.add_done_callback(lambda done: self._query_finished(server_id, done))
        # Shielded: one caller giving up must not cancel the query for the others.
        return list(await asyncio.shield(query))

    async def _query_players(self, server_id: int) -> list[Player]:
        try:
            reported = await self._manager.call(
                server_id, lambda adapter: adapter.list_players(), seconds=ACTION_TIMEOUT_SECONDS
            )
        except ServerBusyError:
            raise ActionError(BUSY, status=503) from None
        except TimeoutError:
            raise ActionError(M("The server did not answer in time."), status=504) from None
        except AdapterError as exc:
            raise ActionError(i18n.message_of(exc) or type(exc).__name__, status=502) from exc
        except LookupError:
            raise ActionError(M("This server does not exist."), status=404) from None
        players = clean_players(reported)
        self._player_lists[server_id] = (time.monotonic(), players)
        return players

    def _query_finished(self, server_id: int, query: asyncio.Task[list[Player]]) -> None:
        if self._player_queries.get(server_id) is query:
            del self._player_queries[server_id]
        if not query.cancelled():
            query.exception()  # retrieved, even if every caller gave up waiting

    def forget_players(self, server_id: int) -> None:
        """Drop the shared player list, e.g. after a kick, so the next page shows the change."""
        self._player_lists.pop(server_id, None)

    async def kick(self, actor: Actor, server_id: int, player_id: str, reason: str) -> str:
        return await self._remove_player(actor, server_id, player_id, reason, ban=False)

    async def ban(self, actor: Actor, server_id: int, player_id: str, reason: str) -> str:
        return await self._remove_player(actor, server_id, player_id, reason, ban=True)

    async def _remove_player(
        self, actor: Actor, server_id: int, player_id: str, reason: str, *, ban: bool
    ) -> str:
        reason = clean_text(reason, MAX_REASON_LENGTH)
        detail: dict[str, object] = {"player_id": player_id[:MAX_PLAYER_TEXT], "reason": reason}

        async def operation(adapter: GameAdapter, _db: AsyncSession) -> str:
            # Only someone who is on the server right now: ids can be reused later.
            players = clean_players(await adapter.list_players())
            target = next((player for player in players if player.id == player_id), None)
            if target is None:
                raise CommandRejectedError(M("This player is no longer on the server."))
            detail["player"] = target.name
            if not (target.can_ban if ban else target.can_kick):
                text = (
                    M("{name} cannot be banned on this server.", name=target.name)
                    if ban
                    else M("{name} cannot be kicked on this server.", name=target.name)
                )
                raise CommandRejectedError(text)
            if ban:
                await adapter.ban(target, reason)
                return f"{target.name} was banned."
            await adapter.kick(target, reason)
            return f"{target.name} was kicked."

        async with self._sessionmaker() as db:
            try:
                return await self._perform(
                    actor,
                    server_id,
                    action="server.ban" if ban else "server.kick",
                    required_role=Role.ADMIN if ban else Role.OPERATOR,
                    capability=Capability.BAN if ban else Capability.KICK,
                    detail=detail,
                    operation=operation,
                    db=db,
                )
            finally:
                self.forget_players(server_id)

    async def list_commands(self, server_id: int) -> CommandList:
        """What can be typed into the server's console, cleaned and sorted. For the console
        page only: the route checks the role. Reading changes nothing, so no audit entry."""
        if not self._console_enabled:
            raise ActionError(CONSOLE_OFF, status=403)
        runtime = self._manager.get(server_id)
        if runtime is None or runtime.adapter is None:
            raise ActionError(M("This server does not exist."), status=404)
        if not runtime.adapter.supports(Capability.COMMAND_LIST):
            raise ActionError(M("This game does not support this."), status=400)
        # Kept per adapter object, which a changed server gets anew.
        known = self._command_lists.get(runtime.adapter)
        if known is not None and time.monotonic() - known[0] < COMMAND_LIST_MAX_AGE_SECONDS:
            return known[1]

        async def operation(adapter: GameAdapter) -> CommandList:
            found = clean_commands(await adapter.list_commands())
            self._command_lists[adapter] = (time.monotonic(), found)
            return found

        try:
            return await self._manager.call(server_id, operation, seconds=ACTION_TIMEOUT_SECONDS)
        except ServerBusyError:
            raise ActionError(BUSY, status=503) from None
        except TimeoutError:
            raise ActionError(M("The server did not answer in time."), status=504) from None
        except AdapterError as exc:
            raise ActionError(i18n.message_of(exc) or type(exc).__name__, status=502) from exc
        except LookupError:
            raise ActionError(M("This server does not exist."), status=404) from None

    async def console(self, actor: Actor, server_id: int, command: str) -> str:
        """Run a raw console command and return what the server answered. Administrators
        only, and only when the console is switched on in the configuration."""
        if not self._console_enabled:
            raise ActionError(CONSOLE_OFF, status=403)
        command = command.strip()
        if not command or len(command) > MAX_COMMAND_LENGTH or not command.isprintable():
            raise ActionError(M("Enter one line of at most 500 printable characters."), status=400)

        async def operation(adapter: GameAdapter, _db: AsyncSession) -> str:
            answer = await adapter.console(command)
            return answer[:MAX_CONSOLE_OUTPUT]

        async with self._sessionmaker() as db:
            return await self._perform(
                actor,
                server_id,
                action="server.console",
                required_role=Role.ADMIN,
                capability=Capability.CONSOLE,
                detail={"command": audited_command(command)},
                operation=operation,
                db=db,
            )


def _storage(adapter: GameAdapter) -> RotationStorage:
    storage = adapter.rotation_storage
    assert storage is not None  # noqa: S101 - validate_adapter_class() has checked it
    return storage


def _running(state: ServerState | None) -> MapRef | None:
    """The map that runs, with its game type."""
    if state is None or state.status is None or state.status.map is None:
        return None
    return replace(state.status.map, game_type=state.status.game_type)


def clean_text(text: str, limit: int) -> str:
    """One line of printable text, at most ``limit`` characters."""
    kept = "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in text)
    return " ".join(kept.split())[:limit]


def clean_players(reported: Sequence[Player]) -> list[Player]:
    """Players as the server reported them, bounded and with printable names; entries
    without an id are dropped (they could not be kicked)."""
    players: list[Player] = []
    seen: set[str] = set()
    for item in reported[:MAX_PLAYERS]:
        if not item.id or item.id in seen or len(item.id) > MAX_PLAYER_TEXT:
            continue
        seen.add(item.id)
        players.append(
            Player(
                id=item.id,
                name=clean_text(item.name, MAX_PLAYER_TEXT) or "(no name)",
                score=item.score,
                ping=item.ping,
                team=clean_text(item.team, MAX_PLAYER_TEXT) if item.team else None,
                bot=item.bot,
                can_kick=item.can_kick,
                can_ban=item.can_ban,
            )
        )
    return players
