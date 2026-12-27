"""Stopping LANPilot while pages are open or requests are in progress."""

import asyncio
import contextlib
from collections.abc import AsyncIterator

import aiohttp
import pytest
from fastapi import FastAPI

from lanpilot.app import create_app
from lanpilot.config import Settings
from lanpilot.core.events import EventBus
from lanpilot.web import serve
from tests.conftest import PASSWORD, Prepare, UserFactory


@contextlib.asynccontextmanager
async def running(
    app: FastAPI, settings: Settings
) -> AsyncIterator[tuple[serve.Server, asyncio.Task[None], str]]:
    """A real server on a free port: the server, its task and its base URL."""
    server = serve.create_server(app, settings)
    server.config.port = 0
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:  # noqa: ASYNC110 - Uvicorn only has a flag
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield server, task, f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = server.force_exit = True
        await task


async def test_open_pages_do_not_delay_the_shutdown(
    settings: Settings, prepare_database: Prepare, make_user: UserFactory
) -> None:
    prepare_database(settings)
    await asyncio.to_thread(make_user, "alice")
    app = create_app(settings)
    headers = {"Host": "lanpilot.test", "Origin": settings.server.public_origin}

    async with (
        running(app, settings) as (server, task, url),
        aiohttp.ClientSession(headers=headers) as browser,
    ):
        async with browser.post(
            f"{url}/login",
            data={"username": "alice", "password": PASSWORD},
            allow_redirects=False,
        ) as response:
            assert response.status == 303
            cookie = response.headers["Set-Cookie"].split(";")[0]
        async with browser.get(f"{url}/events", headers={"Cookie": cookie}) as stream:
            assert stream.status == 200
            assert await stream.content.readline() == b"retry: 5000\n"

            server.should_exit = True
            async with asyncio.timeout(5):
                await task  # returns only after the application's own shutdown
                rest = await stream.content.read()

    # The stream ended properly, so the browser connects again instead of giving up.
    assert rest == b": connected\n\n"
    assert app.state.bus.subscriber_count == 0


async def test_a_request_that_takes_too_long_is_cancelled(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve, "SHUTDOWN_TIMEOUT_SECONDS", 1)
    started = asyncio.Event()
    cleaned_up = asyncio.Event()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        cleaned_up.set()

    app = FastAPI(lifespan=lifespan)
    app.state.bus = EventBus()

    @app.get("/stuck")
    async def stuck() -> None:
        started.set()
        await asyncio.sleep(3600)

    async with running(app, settings) as (server, task, url), aiohttp.ClientSession() as client:
        request = asyncio.create_task(client.get(f"{url}/stuck"))
        await asyncio.wait_for(started.wait(), 5)

        server.should_exit = True
        async with asyncio.timeout(5):
            await task

        with contextlib.suppress(aiohttp.ClientError):
            (await request).close()

    assert cleaned_up.is_set()


def test_a_failed_start_is_reported(settings: Settings) -> None:
    def fail() -> None:
        raise RuntimeError("cannot start")

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        fail()
        yield

    app = FastAPI(lifespan=lifespan)
    app.state.bus = EventBus()

    with pytest.raises(SystemExit) as exit_info:
        serve.run(app, settings)

    assert exit_info.value.code == 3
