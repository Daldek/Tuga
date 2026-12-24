"""The client against servers on loopback, down to the bytes they get (AGI-6.13)."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tuga import TugaError
from tuga.client import (
    Address,
    Answer,
    ServiceClient,
    SourceUnavailable,
    connect,
    replay,
)

OLD, NEW, OTHER = "a" * 64, "b" * 64, "c" * 64

Handler = Callable[[bytes, asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@asynccontextmanager
async def serving(handler: Handler) -> AsyncIterator[str]:
    """Serve one request per connection with `handler`, which gets its head."""

    async def answer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await handler(await reader.readuntil(b"\r\n\r\n"), reader, writer)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()


def _whole(body: bytes, *headers: str, status: str = "200 OK") -> bytes:
    head = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *headers]
    return "\r\n".join([*head, "Connection: close", "", ""]).encode() + body


def _always(answer: bytes, heads: list[bytes] | None = None) -> Handler:
    async def handler(head: bytes, reader: Any, writer: Any) -> None:
        if heads is not None:
            heads.append(head)
        writer.write(answer)
        await writer.drain()

    return handler


def _client(url: str, **settings: Any) -> ServiceClient:
    return ServiceClient("gamma", Address("gamma", "gamma", url), **settings)


def _run[T](main: Coroutine[Any, Any, T]) -> T:
    async def bounded() -> T:
        async with asyncio.timeout(10):
            return await main

    return asyncio.run(bounded())


def _settings(tmp_path: Path, url: str, keys: str | None) -> Path:
    text = f'[nogat.services.gamma-two]\ntool = "gamma"\nurl = "{url}"\n'
    (tmp_path / "nogat.toml").write_text(text, encoding="utf-8")
    if keys is not None:
        path = tmp_path / "keys" / "gamma-front.key"
        path.parent.mkdir()
        path.write_text(keys, encoding="utf-8")
        path.chmod(0o600)
    return tmp_path


def _unavailable(caught: pytest.ExceptionInfo[SourceUnavailable], reason: str) -> None:
    error = caught.value
    assert error.code == "source_unavailable"
    assert error.details == {"reason": reason, "service": "gamma"}
    assert "gamma" in error.message
    assert "127.0.0.1" not in error.message


# --- the service that does not answer -------------------------------------------------


def test_a_stopped_service_is_unavailable() -> None:
    async def main() -> None:
        async with serving(_always(b"")) as url:
            pass  # and stopped
        async with _client(url) as client:
            await client.request("GET", "x")

    with pytest.raises(SourceUnavailable) as caught:
        _run(main())
    _unavailable(caught, "connection_failed")


@pytest.mark.parametrize(
    "start", [b"", b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nab"]
)
def test_a_service_that_hangs_is_unavailable_in_time(start: bytes) -> None:
    async def handler(head: bytes, reader: Any, writer: Any) -> None:
        writer.write(start)
        await reader.read()

    async def main() -> None:
        async with serving(handler) as url, _client(url, timeout=0.2) as client:
            await client.request("GET", "x")

    began = time.monotonic()
    with pytest.raises(SourceUnavailable) as caught:
        _run(main())
    _unavailable(caught, "timeout")
    assert time.monotonic() - began < 5


def test_a_drip_of_bytes_does_not_prolong_a_call() -> None:
    async def handler(head: bytes, reader: Any, writer: Any) -> None:
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 9999\r\n\r\n")
        while True:
            writer.write(b".")
            await writer.drain()
            await asyncio.sleep(0.02)

    async def main() -> None:
        async with serving(handler) as url, _client(url) as client:
            await client.request("GET", "x", timeout=0.3)

    with pytest.raises(SourceUnavailable) as caught:
        _run(main())
    _unavailable(caught, "timeout")


def test_an_answer_that_breaks_off_is_no_answer() -> None:
    cut = b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nab"

    async def main() -> None:
        async with serving(_always(cut)) as url, _client(url) as client:
            await client.request("GET", "x")

    with pytest.raises(SourceUnavailable) as caught:
        _run(main())
    _unavailable(caught, "connection_failed")


def test_a_service_the_table_lacks_is_unavailable_when_called(tmp_path: Path) -> None:
    client = connect("gamma", caller="delta", environ={}, directory=tmp_path)
    with pytest.raises(SourceUnavailable) as caught:
        _run(client.request("GET", "x"))
    _unavailable(caught, "service_not_configured")


# --- what a service gets and what its caller gets -------------------------------------


def test_a_request_holds_the_callers_headers_and_key_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    heads: list[bytes] = []

    async def main() -> str:
        async with serving(_always(_whole(b"{}"), heads)) as url:
            keys = f"delta {OLD}\nlatarnik {OTHER}\ndelta {NEW}\n"
            directory = _settings(tmp_path, f"{url}/base", keys)
            async with connect(
                "gamma-two", caller="delta", environ={}, directory=directory
            ) as client:
                sent = {
                    "Host": "public.example",
                    "Accept": "text/csv",
                    "AUTHORIZATION": "Basic cGVyc29u",
                }
                await client.request("GET", "/ogcapi/a%2Fb?q=%C5%82", headers=sent)
                await client.request("POST", "precip/idf", json={"p": "ł"})
            return url

    url = _run(main())
    first, second = [head.decode().split("\r\n")[:-2] for head in heads]
    assert first[0] == "GET /base/ogcapi/a%2Fb?q=%C5%82 HTTP/1.1"
    assert sorted(line.lower() for line in first[1:]) == [
        "accept: text/csv",
        f"authorization: bearer {NEW}",
        "host: public.example",
    ]
    assert second[0] == "POST /base/api/v1/precip/idf HTTP/1.1"
    assert sorted(line.lower() for line in second[1:]) == [
        f"authorization: bearer {NEW}",
        "content-length: 11",
        "content-type: application/json",
        f"host: {url.removeprefix('http://')}",
    ]
    assert NEW not in caplog.text


def test_without_a_key_file_no_key_is_sent(tmp_path: Path) -> None:
    heads: list[bytes] = []

    async def main() -> None:
        async with serving(_always(_whole(b""), heads)) as url:
            directory = _settings(tmp_path, url, None)
            async with connect(
                "gamma-two", caller="delta", environ={}, directory=directory
            ) as client:
                await client.request("GET", "x", headers=[("authorization", "no")])

    _run(main())
    assert b"authorization" not in heads[0].lower()


def test_a_key_file_without_the_caller_stops_it(tmp_path: Path) -> None:
    directory = _settings(tmp_path, "http://h.example", f"latarnik {OTHER}\n")
    with pytest.raises(TugaError) as caught:
        connect("gamma-two", caller="delta", environ={}, directory=directory)
    assert caught.value.details["reason"] == "client_not_named"


def test_a_problem_a_redirect_and_a_cookie_reach_the_caller_as_they_came() -> None:
    problem = json.dumps({"code": "forbidden"}).encode()
    kind = "Content-Type: application/problem+json"
    heads: list[bytes] = []

    async def main() -> tuple[Answer, Answer]:
        refused = _whole(problem, kind, status="403 Forbidden")
        moved = _whole(b"", "Location: jobs/1", "Set-Cookie: a=b", status="302 Found")
        async with serving(_always(refused)) as url, _client(url) as client:
            first = await client.request("GET", "x")
        async with serving(_always(moved, heads)) as url, _client(url) as client:
            second = await client.request("GET", "x")
            await client.request("GET", "x")
        return first, second

    first, second = _run(main())
    assert (first.status, first.json()) == (403, {"code": "forbidden"})
    assert first.header("Content-Type") == "application/problem+json"
    assert first.header("connection") is None
    assert (second.status, second.header("location")) == (302, "jobs/1")
    assert len(heads) == 2
    assert b"cookie" not in heads[1].lower()


def test_a_packed_body_is_not_unpacked() -> None:
    packed = gzip.compress(b"abc")

    async def main() -> Answer:
        answer = _whole(packed, "Content-Encoding: gzip")
        async with serving(_always(answer)) as url, _client(url) as client:
            return await client.request("GET", "x")

    assert _run(main()).body == packed


@pytest.mark.parametrize(
    "path",
    ["../admin", "/api/v1/..", "/a/%2E%2e/b", "/a/./b", "/a b", "/ł", "/a#b", ""],
)
def test_a_path_that_could_become_another_is_refused(path: str) -> None:
    async def main() -> None:
        async with _client("http://127.0.0.1:9") as client:
            await client.request("GET", path or "/a\r\nX: y")

    with pytest.raises(ValueError, match="URL"):
        _run(main())


# --- bodies on their way --------------------------------------------------------------


def test_a_slow_body_passes_as_it_comes_however_long_it_takes() -> None:
    arrived = asyncio.Event()

    async def handler(head: bytes, reader: Any, writer: Any) -> None:
        assert b"transfer-encoding: chunked" in head.lower()
        await reader.readuntil(b"first\r\n")
        arrived.set()
        rest = await reader.readuntil(b"0\r\n\r\n")
        writer.write(_whole(b"ok" if b"second" in rest else b"no"))
        await writer.drain()

    async def body() -> AsyncIterator[bytes]:
        yield b"first"
        await arrived.wait()  # held back until its end, this would never come
        await asyncio.sleep(0.4)  # longer than the service has to answer
        yield b"second"

    async def main() -> bytes:
        async with (
            serving(handler) as url,
            _client(url, timeout=0.2) as client,
            client.stream("POST", "x", content=body()) as answer,
        ):
            return b"".join([chunk async for chunk in answer.chunks()])

    assert _run(main()) == b"ok"


def test_the_time_to_answer_runs_from_the_end_of_a_body() -> None:
    async def handler(head: bytes, reader: Any, writer: Any) -> None:
        await reader.read()

    async def body() -> AsyncIterator[bytes]:
        yield b"all"

    async def main() -> None:
        async with (
            serving(handler) as url,
            _client(url, timeout=0.2) as client,
            client.stream("POST", "x", content=body()),
        ):
            pass

    with pytest.raises(SourceUnavailable) as caught:
        _run(main())
    _unavailable(caught, "timeout")


def test_an_error_of_the_callers_body_is_the_callers() -> None:
    async def handler(head: bytes, reader: Any, writer: Any) -> None:
        await reader.read()

    async def body() -> AsyncIterator[bytes]:
        yield b"some"
        raise TimeoutError("the person went away")

    async def main() -> None:
        async with (
            serving(handler) as url,
            _client(url) as client,
            client.stream("POST", "x", content=body()),
        ):
            pass

    with pytest.raises(TimeoutError, match="went away"):
        _run(main())


def _events(kind: str, seen: asyncio.Event, silence: float) -> Handler:
    async def handler(head: bytes, reader: Any, writer: Any) -> None:
        writer.write(
            f"HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\n"
            "Transfer-Encoding: chunked\r\n\r\n7\r\ndata: 1\r\n".encode()
        )
        await writer.drain()
        await seen.wait()
        await asyncio.sleep(silence)
        writer.write(b"7\r\ndata: 2\r\n0\r\n\r\n")
        await writer.drain()

    return handler


def _heard(kind: str, silence: float) -> list[bytes]:
    async def main() -> list[bytes]:
        seen = asyncio.Event()
        got = []
        async with (
            serving(_events(kind, seen, silence)) as url,
            _client(url, timeout=0.2, idle_timeout=0.1) as client,
            client.stream("GET", "jobs/1/events") as answer,
        ):
            assert answer.header("transfer-encoding") is None
            async for chunk in answer.chunks():
                got.append(chunk)
                seen.set()  # the second event waits for the first to be read
        return got

    return _run(main())


def test_events_pass_one_by_one_and_may_be_silent() -> None:
    kind = "text/event-stream; charset=utf-8"
    assert _heard(kind, silence=0.3) == [b"data: 1", b"data: 2"]


def test_another_body_that_stands_still_is_given_up() -> None:
    assert _heard("text/csv", silence=0) == [b"data: 1", b"data: 2"]
    with pytest.raises(SourceUnavailable) as caught:
        _heard("text/csv", silence=0.5)
    _unavailable(caught, "timeout")


# --- recorded answers -----------------------------------------------------------------


def test_a_recorded_answer_replays_without_a_service(tmp_path: Path) -> None:
    file = tmp_path / "gamma.json"
    states = iter(["running", "succeeded"])

    async def handler(head: bytes, reader: Any, writer: Any) -> None:
        if head.startswith(b"POST"):
            body = _whole(await reader.read(2), "Set-Cookie: secret=1", "X-Kept: yes")
        elif b"/jobs/" in head:
            body = _whole(json.dumps({"state": next(states)}).encode())
        else:
            body = _whole(b"\xff\x00", "ETag: x", status="404 Not Found")
        writer.write(body)
        await writer.drain()

    async def calls(client: ServiceClient) -> list[Answer]:
        async with client:
            return [
                await client.request("POST", "echo", content=b"\xc5\x82"),
                await client.request("GET", "jobs/1"),
                await client.request("GET", "jobs/1"),
                await client.request("GET", "/raw?x=1"),
            ]

    async def record() -> list[Answer]:
        async with serving(handler) as url:
            directory = _settings(tmp_path, url, f"delta {NEW}\n")
            return await calls(
                connect(
                    "gamma-two",
                    caller="delta",
                    environ={},
                    directory=directory,
                    record=file,
                )
            )

    recorded = _run(record())
    text = file.read_text(encoding="utf-8")
    assert not [word for word in (NEW, "secret", "127.0.0.1") if word in text]

    replayed = _run(calls(replay("gamma-two", file)))
    assert [a.body for a in replayed] == [a.body for a in recorded]
    assert [a.status for a in replayed] == [200, 200, 200, 404]
    assert [a.json()["state"] for a in replayed[1:3]] == ["running", "succeeded"]
    assert replayed[0].header("x-kept") == "yes"
    assert replayed[3].header("etag") == "x"


def test_a_request_that_was_not_recorded_is_an_error_of_the_test(
    tmp_path: Path,
) -> None:
    file = tmp_path / "gamma.json"
    file.write_text('{"schema": "tuga-recorded/1", "calls": []}', encoding="utf-8")
    with pytest.raises(LookupError, match="GET /api/v1/x"):
        _run(replay("gamma", file).request("GET", "x"))
    file.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="tuga-recorded/1"):
        replay("gamma", file)


def test_without_its_extra_the_client_names_it() -> None:
    code = (
        "import sys; sys.modules['httpx'] = None\n"
        "import tuga\n"
        "try: import tuga.client\n"
        "except tuga.TugaError as error: print(error.code, error.message)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert done.stdout.startswith("missing_dependency ")
    assert "tuga[client]" in done.stdout
