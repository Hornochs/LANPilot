"""Runs the web application with Uvicorn, and stops it without waiting for open pages."""

from __future__ import annotations

import contextlib
import socket
import sys

import uvicorn
from fastapi import FastAPI

from lanpilot.config import Settings

# How long requests in progress may take when LANPilot is stopped. A map change waits up to
# about eleven seconds for the game server; whatever takes longer is cancelled.
SHUTDOWN_TIMEOUT_SECONDS = 15


class Server(uvicorn.Server):
    """Ends the live-update streams before Uvicorn waits for open connections.

    Every open page holds such a stream, and it would never end by itself. Uvicorn runs the
    application's own shutdown only after all connections are closed, so that would be too late.
    """

    def __init__(self, config: uvicorn.Config, app: FastAPI) -> None:
        super().__init__(config)
        self._app = app

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._app.state.bus.close()
        await super().shutdown(sockets)


def create_server(app: FastAPI, settings: Settings) -> Server:
    proxies = settings.server.trusted_proxies
    config = uvicorn.Config(
        app,
        host=settings.server.bind,
        port=settings.server.port,
        proxy_headers=bool(proxies),
        forwarded_allow_ips=proxies,
        server_header=False,
        log_level=settings.log_level,
        # Keep the handler configured by the command line, so Uvicorn's lines are redacted too.
        log_config=None,
        timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_SECONDS,
    )
    return Server(config, app)


def run(app: FastAPI, settings: Settings) -> None:
    """Serve until a signal arrives. Exits with status 3 if the application cannot start."""
    server = create_server(app, settings)
    with contextlib.suppress(KeyboardInterrupt):  # Ctrl+C; the server has shut down by then
        server.run()
    if not server.started:
        sys.exit(3)
