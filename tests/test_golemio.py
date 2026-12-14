"""Tests for iot_project.golemio. No external network access."""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from typing import Any
from unittest import mock

import pytest
import requests
from requests.adapters import HTTPAdapter

from iot_project.config import Settings
from iot_project.golemio import GolemioClient, PaginationError

URL = "https://api.example.test/v2/sortedwastestations"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ignore any GOLEMIO_* / HTTP_* variables exported in the developer's shell."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        golemio_api_key="test-key",
        golemio_url=URL,
        golemio_page_limit=5,
    )


def features(n: int, start: int = 0) -> list[dict[str, Any]]:
    return [
        {"type": "Feature", "properties": {"id": start + i, "containers": []}} for i in range(n)
    ]


def response(status: int = 200, body: Any = None) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps(body if body is not None else {}).encode()
    r.url = URL
    return r


def page(n: int, start: int = 0) -> requests.Response:
    return response(body={"type": "FeatureCollection", "features": features(n, start)})


@pytest.fixture
def session() -> requests.Session:
    return requests.Session()


def offsets(get: mock.Mock) -> list[int]:
    return [c.kwargs["params"]["offset"] for c in get.call_args_list]


def fetch(settings: Settings, session: requests.Session, replies: Any) -> tuple[Any, mock.Mock]:
    """Run `fetch_all` with `session.get` answering from `replies`; return (result, get mock)."""
    with (
        mock.patch.object(session, "get", side_effect=replies) as get,
        GolemioClient(settings, session) as client,
    ):
        return client.fetch_all(), get


# --- pagination ---------------------------------------------------------------------


def test_paginates_until_short_page(settings: Settings, session: requests.Session) -> None:
    result, get = fetch(settings, session, [page(5), page(5, 5), page(3, 10)])

    assert [f.properties.id for f in result] == list(range(13))
    assert offsets(get) == [0, 5, 10]


def test_stops_at_empty_page_after_full_pages(
    settings: Settings, session: requests.Session
) -> None:
    result, get = fetch(settings, session, [page(5), page(5, 5), page(0)])

    assert len(result) == 10
    assert offsets(get) == [0, 5, 10]


def test_empty_first_page(settings: Settings, session: requests.Session) -> None:
    result, get = fetch(settings, session, [page(0)])

    assert result == []
    assert get.call_count == 1


def test_missing_features_key_is_empty_page(settings: Settings, session: requests.Session) -> None:
    result, _ = fetch(settings, session, [response(body={"type": "x"})])
    assert result == []


def test_request_parameters(settings: Settings, session: requests.Session) -> None:
    _, get = fetch(settings, session, [page(1)])

    args, kwargs = get.call_args
    assert args == (URL,)
    assert kwargs["params"] == {
        "latlng": "50.124935,14.457204",
        "range": 1000,
        "limit": 5,
        "offset": 0,
    }
    assert kwargs["timeout"] == (10.0, 120.0)
    assert session.headers["X-Access-Token"] == "test-key"
    assert session.headers["Accept"] == "application/json"


# --- max pages guard ----------------------------------------------------------------


@pytest.fixture
def two_page_settings() -> Settings:
    return Settings(
        _env_file=None,
        golemio_api_key="k",
        golemio_url=URL,
        golemio_page_limit=5,
        golemio_max_pages=2,
    )


def test_exactly_max_pages_is_fine(two_page_settings: Settings, session: requests.Session) -> None:
    result, get = fetch(two_page_settings, session, [page(5), page(5, 5), page(0)])
    assert len(result) == 10
    assert offsets(get) == [0, 5, 10]


def test_short_last_page_within_limit(
    two_page_settings: Settings, session: requests.Session
) -> None:
    result, get = fetch(two_page_settings, session, [page(5), page(2, 5)])
    assert len(result) == 7
    assert get.call_count == 2


def test_too_many_pages_raises(two_page_settings: Settings, session: requests.Session) -> None:
    with pytest.raises(PaginationError, match="More than 2 full pages"):
        fetch(two_page_settings, session, [page(5), page(5, 5), page(5, 10)])


def test_api_ignoring_offset_does_not_loop_forever(
    two_page_settings: Settings, session: requests.Session
) -> None:
    with (
        mock.patch.object(session, "get", side_effect=lambda *a, **k: page(5)) as get,
        GolemioClient(two_page_settings, session) as client,
        pytest.raises(PaginationError),
    ):
        client.fetch_all()
    assert get.call_count == 3


# --- errors -------------------------------------------------------------------------


def test_http_error_raises(settings: Settings, session: requests.Session) -> None:
    with pytest.raises(requests.HTTPError):
        fetch(settings, session, [response(401, {"error": "no"})])


def test_http_error_on_later_page_raises(settings: Settings, session: requests.Session) -> None:
    with pytest.raises(requests.HTTPError):
        fetch(settings, session, [page(5), response(500)])


def test_connection_error_propagates(settings: Settings, session: requests.Session) -> None:
    with pytest.raises(requests.ConnectionError):
        fetch(settings, session, requests.ConnectionError("down"))


# --- session setup and lifecycle ----------------------------------------------------


def test_retry_configuration(settings: Settings, session: requests.Session) -> None:
    GolemioClient(settings, session)
    for prefix in ("https://", "http://"):
        adapter = session.get_adapter(prefix + "x")
        assert isinstance(adapter, HTTPAdapter)
        retry = adapter.max_retries
        assert retry.total == 4
        assert retry.read == 1
        assert retry.backoff_factor == 2
        assert set(retry.status_forcelist or ()) == {429, 500, 502, 503, 504}
        assert retry.allowed_methods == frozenset({"GET"})


def test_context_manager_closes_session(settings: Settings, session: requests.Session) -> None:
    with mock.patch.object(session, "close") as close, GolemioClient(settings, session):
        pass
    close.assert_called_once()


def test_session_closed_on_error(settings: Settings, session: requests.Session) -> None:
    with (
        mock.patch.object(session, "close") as close,
        mock.patch.object(session, "get", side_effect=requests.ConnectionError),
        pytest.raises(requests.ConnectionError),
        GolemioClient(settings, session) as client,
    ):
        client.fetch_all()
    close.assert_called_once()


def test_creates_own_session(settings: Settings) -> None:
    with GolemioClient(settings) as client:
        assert isinstance(client._session, requests.Session)


# --- real retry behaviour against a local server ------------------------------------


@pytest.fixture
def flaky_server() -> Iterator[tuple[str, list[int]]]:
    """Answers 503 once, then a one-feature page. Records every status it sent."""
    sent: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status = 503 if not sent else 200
            sent.append(status)
            body = json.dumps({"features": features(1) if status == 200 else []}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v2/sortedwastestations", sent
    finally:
        server.shutdown()
        server.server_close()


def test_retries_transient_503(flaky_server: tuple[str, list[int]]) -> None:
    url, sent = flaky_server
    s = Settings(_env_file=None, golemio_api_key="k", golemio_url=url)
    session = requests.Session()
    session.trust_env = False  # don't route 127.0.0.1 through a proxy

    with GolemioClient(s, session) as client:
        result = client.fetch_all()

    assert sent == [503, 200]
    assert len(result) == 1


@pytest.fixture
def slow_server() -> Iterator[tuple[str, list[float]]]:
    """Never answers within the client's read timeout. Records each request's arrival."""
    arrivals: list[float] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            arrivals.append(time.monotonic())
            time.sleep(0.5)
            with contextlib.suppress(OSError):  # client has given up by now
                self.send_response(200)
                self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v2/sortedwastestations", arrivals
    finally:
        server.shutdown()
        server.server_close()


def test_read_timeout_retried_only_once(slow_server: tuple[str, list[float]]) -> None:
    url, arrivals = slow_server
    s = Settings(_env_file=None, golemio_api_key="k", golemio_url=url, http_read_timeout=0.1)
    session = requests.Session()
    session.trust_env = False

    with GolemioClient(s, session) as client, pytest.raises(requests.RequestException):
        client.fetch_all()

    assert len(arrivals) == 2  # first attempt + one retry, not 1 + 4
