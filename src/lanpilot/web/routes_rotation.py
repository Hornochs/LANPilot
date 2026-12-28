"""The page for the order of a server's maps, and the actions on it."""

from __future__ import annotations

import re
from collections.abc import Awaitable
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import RedirectResponse, Response

from lanpilot import i18n
from lanpilot.core import catalog, maps, rotation
from lanpilot.core.actions import ActionError
from lanpilot.core.adapters import Capability, MapRef, RotationFile, RotationStorage
from lanpilot.core.runtime import ServerState
from lanpilot.i18n import M
from lanpilot.web.deps import CsrfProtected, DbSession
from lanpilot.web.routes_servers import RequireOperator, _actions, _actor, _manager, _state
from lanpilot.web.templating import render

router = APIRouter(prefix="/servers/{server_id}/rotation")

SEPARATOR = "|"  # between map name and game type in the form's values
MAX_ENTRY_LENGTH = maps.MAX_KEY_LENGTH + maps.MAX_GAME_TYPE_LENGTH + len(SEPARATOR)
GameType = Annotated[str, Form(max_length=maps.MAX_GAME_TYPE_LENGTH)]


def entry_value(item: MapRef) -> str:
    return f"{item.key}{SEPARATOR}{item.game_type or ''}"


def read_entry(value: str) -> tuple[str, str]:
    key, found, game_type = value.rpartition(SEPARATOR)
    if not found or len(value) > MAX_ENTRY_LENGTH:
        raise ActionError(M("The form is not complete; reload the page."), status=400)
    return key, game_type


def _rotation_state(request: Request, server_id: int) -> ServerState:
    state = _state(request, server_id)
    if not state.can(Capability.ROTATION):
        raise HTTPException(status_code=404)
    return state


async def _page(
    request: Request,
    db: AsyncSession,
    server_id: int,
    *,
    error: str | None = None,
    status_code: int = 200,
) -> Response:
    actions = _actions(request)
    _rotation_state(request, server_id)
    unread = await actions.look_at_rotation(server_id)
    state = _rotation_state(request, server_id)
    current, kept = state.rotation, state.rotation_kept
    game_type = current.game_type if current is not None else ""
    offered = await actions.offered_maps(db, state, game_type)
    names = {rotation.identity(item): item.name for item in offered if item.name}
    known = catalog.load()

    def named(items: tuple[MapRef, ...]) -> list[MapRef]:
        """With the names of the map list, where the entries have none."""
        return [
            known.named(
                state.adapter_id,
                MapRef(item.key, item.name or names.get(rotation.identity(item)), item.game_type),
            )
            for item in items
        ]

    groups: dict[str, list[MapRef]] = {}
    for item in offered:
        groups.setdefault(item.game_type or "", []).append(item)
    on_server = rotation.cleaned(current.maps) if current is not None else ()
    runtime = _manager(request).get(server_id)
    adapter = runtime.adapter if runtime is not None else None
    file: RotationFile | None = None
    try:
        file = await actions.rotation_file(server_id, game_type)
    except ActionError as exc:
        error = error or i18n.message_of(exc)
    context = {
        "state": state,
        "game_type": game_type,
        "kept": kept,
        "entries": named(kept.maps if kept is not None else on_server),
        "on_server": named(on_server),
        "offered": offered,
        "offered_by_type": {kind: groups[kind] for kind in sorted(groups)},
        "game_types": list(dict.fromkeys(item.game_type for item in offered if item.game_type)),
        "running": state.status.game_type if state.status else None,
        "others": sorted(name for name in state.rotations_kept if name != game_type),
        "file": file,
        "has_original": kept is not None
        and bool(kept.own_source)
        and state.rotation_storage is not RotationStorage.STEERED,
        "hint": adapter.rotation_hint if adapter is not None else "",
        "entry_value": entry_value,
        "error": error,
        "unread": unread,
    }
    return render(request, "rotation.html", context, status_code=status_code)


async def _run(
    request: Request, db: AsyncSession, server_id: int, action: Awaitable[str], notice: str
) -> Response:
    _rotation_state(request, server_id)
    try:
        await action
    except ActionError as exc:
        if exc.status == 404:
            raise HTTPException(status_code=404) from None
        return await _page(
            request, db, server_id, error=i18n.message_of(exc), status_code=exc.status
        )
    root = request.app.state.settings.server.root_path
    return RedirectResponse(f"{root}/servers/{server_id}/rotation?notice={notice}", status_code=303)


@router.get("", name="server_rotation")
async def rotation_page(
    request: Request, db: DbSession, auth: RequireOperator, server_id: int
) -> Response:
    return await _page(request, db, server_id)


@router.post("", dependencies=[CsrfProtected])
async def set_rotation(
    request: Request,
    db: DbSession,
    auth: RequireOperator,
    server_id: int,
    game_type: GameType = "",
    entry: Annotated[list[str], Form(max_length=rotation.MAX_MAPS + 1)] = [],  # noqa: B006
) -> Response:
    async def action() -> str:
        wanted = [read_entry(value) for value in entry]
        return await _actions(request).set_rotation(
            _actor(request, auth), server_id, game_type, wanted
        )

    by_hand = _rotation_state(request, server_id).rotation_storage is RotationStorage.BY_HAND
    notice = "rotation_stored" if by_hand else "rotation_set"
    return await _run(request, db, server_id, action(), notice)


@router.post("/next", dependencies=[CsrfProtected])
async def play_next(
    request: Request,
    db: DbSession,
    auth: RequireOperator,
    server_id: int,
    play: Annotated[str, Form(max_length=MAX_ENTRY_LENGTH)],
    game_type: GameType = "",
) -> Response:
    async def action() -> str:
        key, entry_type = read_entry(play)
        return await _actions(request).play_next(
            _actor(request, auth), server_id, game_type, key, entry_type
        )

    return await _run(request, db, server_id, action(), "next_map_set")


@router.post("/adopt", dependencies=[CsrfProtected])
async def adopt_rotation(
    request: Request, db: DbSession, auth: RequireOperator, server_id: int, game_type: GameType = ""
) -> Response:
    action = _actions(request).adopt_rotation(_actor(request, auth), server_id, game_type)
    return await _run(request, db, server_id, action, "rotation_adopted")


@router.post("/release", dependencies=[CsrfProtected])
async def release_rotation(
    request: Request, db: DbSession, auth: RequireOperator, server_id: int, game_type: GameType = ""
) -> Response:
    action = _actions(request).release_rotation(_actor(request, auth), server_id, game_type)
    return await _run(request, db, server_id, action, "rotation_released")


@router.get("/file", name="server_rotation_file")
async def rotation_file(
    request: Request,
    auth: RequireOperator,
    server_id: int,
    game_type: str = "",
    original: bool = False,
) -> Response:
    state = _rotation_state(request, server_id)
    try:
        file = await _actions(request).rotation_file(server_id, game_type)
    except ActionError as exc:
        raise HTTPException(status_code=exc.status, detail=i18n.message_of(exc)) from None
    if file is None:
        raise HTTPException(status_code=404)
    text = file.text
    if original:
        kept = state.rotations_kept.get(game_type)
        if kept is None or not kept.own_source:
            raise HTTPException(status_code=404)
        text = kept.own_source
    name = re.sub(r"[^A-Za-z0-9._-]", "_", file.name)
    return Response(
        text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
