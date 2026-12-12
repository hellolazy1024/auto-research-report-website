"""Original download FD ownership across HTTP setup, abandonment and disconnect."""

import asyncio
import errno
import gc
import os
from urllib.parse import urlencode

import pytest
import test_local_files as harness
from fastapi import HTTPException
from starlette.requests import ClientDisconnect, Request

from research_workbench.local_files import api

env, files, no_network = harness.env, harness.files, harness.no_network
OWNER = harness.OWNER


@pytest.fixture
def download(files, env, monkeypatch):
    file = harness.ready(files)
    raw_open, raw_close = os.open, os.close
    opened, closed = [], []

    def opening(path, *args, **kwargs):
        fd = raw_open(path, *args, **kwargs)
        if isinstance(path, str) and path == file["fileId"] + ".raw":
            opened.append((fd, os.fstat(fd)))
        return fd

    def closing(fd):
        if any(fd == number for number, _ in opened):
            closed.append(fd)
        return raw_close(fd)

    monkeypatch.setattr(api.os, "open", opening)
    monkeypatch.setattr(api.os, "close", closing)
    for group in files[0].app.routes:
        for route in getattr(getattr(group, "original_router", None), "routes", [group]):
            if getattr(route, "name", "") == "original":
                endpoint = route.endpoint
    assert endpoint

    def request(range_value=None):
        headers = [
            (k.lower().encode(), v.encode()) for k, v in harness.harness.headers(env).items()
        ]
        if range_value is not None:
            headers.append((b"range", range_value.encode("utf-8")))
        return Request(
            dict(
                type="http",
                method="GET",
                path="/original",
                scheme="https",
                server=("workbench.sage.org.ai", 443),
                query_string=urlencode(dict(sessionId=files[-1])).encode(),
                app=files[0].app,
                headers=headers,
                asgi={"spec_version": "2.4"},
            )
        )

    async def make(range_value=None):
        return await endpoint(file["fileId"], request(range_value), env.members[OWNER])

    try:
        yield make, opened, closed
    finally:
        # A pre-fix failure must not leak the deliberately exposed FD into the
        # rest of the test process, and must never close a reused unrelated FD.
        for fd, old in opened:
            try:
                current = os.fstat(fd)
            except OSError:
                continue
            if (current.st_dev, current.st_ino) == (old.st_dev, old.st_ino):
                raw_close(fd)


def assert_closed(opened):
    assert len(opened) == 1
    with pytest.raises(OSError) as error:
        os.fstat(opened[0][0])
    assert error.value.errno == errno.EBADF


@pytest.mark.parametrize(
    "range_value",
    [
        "bytes=-",
        "bytes=10-1",
        "items=0-1",
        "bytes=0-1,3-4",
        "bytes=" + "9" * 5000 + "-",
        "bytes=-" + "9" * 5000,
        "bytes=0-" + "9" * 5000,
        "bytes=١-٢",
    ],
)
def test_invalid_range_closes_original_even_if_integer_conversion_would_fail(download, range_value):
    make, opened, closed = download

    async def exercise():
        with pytest.raises(HTTPException) as error:
            await make(range_value)
        assert error.value.status_code == 416

    asyncio.run(exercise())
    assert_closed(opened)
    assert closed.count(opened[0][0]) == 1


def test_response_construction_failure_closes_original(download, monkeypatch):
    make, opened, closed = download

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic response construction failure")

    name = "FileStreamingResponse" if hasattr(api, "FileStreamingResponse") else "StreamingResponse"
    monkeypatch.setattr(api, name, broken)
    with pytest.raises(RuntimeError, match="construction"):
        asyncio.run(make())
    assert_closed(opened)
    assert closed.count(opened[0][0]) == 1


@pytest.mark.parametrize("failure", ["headers", "body", "cancelled"])
def test_asgi_disconnect_always_closes_even_before_first_iteration(download, failure):
    make, opened, closed = download

    async def exercise():
        response = await make()

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            if failure == "cancelled":
                raise asyncio.CancelledError()
            if message["type"] == (
                "http.response.start" if failure == "headers" else "http.response.body"
            ):
                raise OSError("client disconnected")

        with pytest.raises(asyncio.CancelledError if failure == "cancelled" else ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert_closed(opened)
        if response.background:
            await response.background()

    asyncio.run(exercise())
    assert closed.count(opened[0][0]) == 1


def test_unstarted_discarded_response_releases_original(download):
    make, opened, closed = download

    async def exercise():
        response = await make()
        del response
        gc.collect()
        await asyncio.sleep(0)
        assert_closed(opened)

    asyncio.run(exercise())
    assert closed.count(opened[0][0]) == 1


@pytest.mark.parametrize(
    "range_value", [None, "bytes=2-8", "bytes=-5", "bytes=0-99999999999999999999"]
)
def test_valid_stream_and_repeated_cleanup_preserve_exact_bytes(download, range_value):
    make, opened, closed = download
    raw = harness.SAMPLE.encode()
    expected = (
        raw[2:9] if range_value == "bytes=2-8" else raw[-5:] if range_value == "bytes=-5" else raw
    )

    async def exercise():
        response = await make(range_value)
        body = b"".join([chunk async for chunk in response.body_iterator])
        assert body == expected and response.status_code == (200 if range_value is None else 206)
        assert_closed(opened)
        assert response.background is not None
        await response.background()
        response.close()
        response.close()

    asyncio.run(exercise())
    assert closed.count(opened[0][0]) == 1
