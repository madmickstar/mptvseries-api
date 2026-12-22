"""Windows uses the selector loop, so a client reset does not traceback or leak the socket."""

import asyncio

import uvicorn

from mptvseries_api.cli import event_loop_for


async def _app(scope: object, receive: object, send: object) -> None:
    pass


def test_windows_gets_the_selector_loop() -> None:
    config = uvicorn.Config(_app, loop=event_loop_for("win32"))
    assert config.get_loop_factory() is asyncio.SelectorEventLoop


def test_other_platforms_keep_the_uvicorn_default() -> None:
    assert event_loop_for("linux") == "auto"
