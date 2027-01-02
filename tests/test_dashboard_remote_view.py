"""Read-only Control Center view over the owner's tailnet (tailscale serve, never public)."""
from __future__ import annotations

import http.client
import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from src.dashboard.app import DashboardServer, DashboardState
from src.dashboard.security import REMOTE_VIEW_FILE_ENV, _is_remote_view_request

TAILNET = "zeyirs-mac-mini.tailce31c7.ts.net"


def _request(port: int, method: str, path: str, headers: dict[str, str], body: str | None = None) -> int:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request(method, path, body=body, headers=headers)
    response = connection.getresponse()
    response.read()
    return response.status


@pytest.fixture
def remote_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "dashboard-remote-view.json"
    monkeypatch.setenv(REMOTE_VIEW_FILE_ENV, str(path))
    return path


def test_off_without_config_file(remote_file: Path) -> None:
    assert not _is_remote_view_request(TAILNET, "uzi@github")


def test_only_ts_net_names_are_accepted(remote_file: Path) -> None:
    remote_file.write_text(json.dumps({"hosts": ["tim-online.online", "evil.example", TAILNET]}))
    assert _is_remote_view_request(TAILNET, None)
    assert _is_remote_view_request(f"{TAILNET}:8765", None)
    assert _is_remote_view_request(TAILNET.upper(), None)
    assert not _is_remote_view_request("tim-online.online", None)
    assert not _is_remote_view_request("evil.example", None)
    assert not _is_remote_view_request(f"x@{TAILNET}", None)
    assert not _is_remote_view_request(f"{TAILNET} ", None)


def test_user_list_restricts_tailnet_members(remote_file: Path) -> None:
    remote_file.write_text(json.dumps({"hosts": [TAILNET], "users": ["Uzi@GitHub"]}))
    assert _is_remote_view_request(TAILNET, "uzi@github")
    assert not _is_remote_view_request(TAILNET, "chris@github")
    assert not _is_remote_view_request(TAILNET, None)


@pytest.mark.parametrize("content", ["not json", "[]", '{"hosts": "x.ts.net"}', '{"hosts": [1, null]}'])
def test_broken_config_stays_closed(remote_file: Path, content: str) -> None:
    remote_file.write_text(content)
    assert not _is_remote_view_request(TAILNET, None)


def test_server_serves_get_but_refuses_post_from_tailnet(remote_file: Path) -> None:
    server = DashboardServer(DashboardState(), port=0)
    server.start()
    try:
        port = server.server.server_address[1]
        tailnet = {"Host": TAILNET, "Tailscale-User-Login": "uzi@github"}
        assert _request(port, "GET", "/", tailnet) == 421  # off until the file exists
        remote_file.write_text(json.dumps({"hosts": [TAILNET], "users": ["uzi@github"]}))
        assert _request(port, "GET", "/", tailnet) == 200
        assert _request(port, "GET", "/system", tailnet) == 200
        assert _request(port, "GET", "/", {"Host": TAILNET, "Tailscale-User-Login": "chris@github"}) == 421
        assert _request(port, "GET", "/", {"Host": "example.com"}) == 421
        post = {**tailnet, "Content-Type": "application/x-www-form-urlencoded"}
        assert _request(port, "POST", "/journal/note", post, body="a=b") == 403
        assert _request(port, "POST", "/api/research/quick", {**tailnet, "Content-Type": "application/json"}, body='{"query":"x"}') == 403
        assert _request(port, "GET", "/", {"Host": f"127.0.0.1:{port}"}) == 200
    finally:
        server.stop()


class _MemorySocket:
    """One request in memory, so the real handler runs without opening a port."""

    def __init__(self, raw: bytes) -> None:
        self.raw, self.sent = raw, b""

    def makefile(self, *_args, **_kwargs) -> io.BytesIO:
        return io.BytesIO(self.raw)

    def sendall(self, data: bytes) -> None:
        self.sent += bytes(data)


@pytest.fixture
def dashboard(remote_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DashboardServer:
    monkeypatch.setattr("src.dashboard.server.ThreadingHTTPServer",
                        lambda _address, handler: SimpleNamespace(handler=handler, serve_forever=None))
    remote_file.write_text(json.dumps({"hosts": [TAILNET], "users": ["uzi@github"]}))
    state = DashboardState()
    state.trader_journal_path = tmp_path / "trader_journal.json"
    state.daily_prep_path = tmp_path / "daily_prep.json"
    return DashboardServer(state)


def _get(dashboard: DashboardServer, headers: dict[str, str]) -> int:
    return _in_memory(dashboard, "GET", "/api/trader-journal", headers)


def _save_day(dashboard: DashboardServer, headers: dict[str, str]) -> int:
    body = urlencode({"kind": "NO_TRADE_DAY", "token": dashboard.form_token})
    return _in_memory(dashboard, "POST", "/my-day/save", {**headers, "Content-Type": "application/x-www-form-urlencoded"}, body)


def _in_memory(dashboard: DashboardServer, method: str, path: str, headers: dict[str, str], body: str = "") -> int:
    lines = [f"{method} {path} HTTP/1.1", *(f"{key}: {value}" for key, value in headers.items()), f"Content-Length: {len(body)}"]
    connection = _MemorySocket(("\r\n".join(lines) + "\r\n\r\n" + body).encode())
    dashboard.server.handler(connection, ("127.0.0.1", 50000), dashboard.server)
    return int(connection.sent.split(b" ", 2)[1])


# The sender chooses Host; tailscale serve adds these headers, a browser on the Mac itself never does.
forwarded = pytest.mark.parametrize("proxy", [{"Tailscale-User-Login": "chris@github"}, {"Tailscale-User-Login": "uzi@github"},
                                              {"X-Forwarded-For": "100.64.0.9"}], ids=["stranger", "owner", "no-login"])
local_host = pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost", "[::1]:8765"])


@forwarded
@local_host
def test_forwarded_get_cannot_claim_to_be_local(dashboard: DashboardServer, host: str, proxy: dict[str, str]) -> None:
    assert _get(dashboard, {"Host": host, **proxy}) == 421


@forwarded
@local_host
def test_forwarded_post_cannot_claim_to_be_local(dashboard: DashboardServer, host: str, proxy: dict[str, str]) -> None:
    status = _save_day(dashboard, {"Host": host, **proxy})
    assert (status, dashboard.state.daily_prep_path.exists()) == (421, False)


def test_local_browser_still_reads_and_writes(dashboard: DashboardServer) -> None:
    local = {"Host": "127.0.0.1:8765"}
    assert _get(dashboard, local) == 200
    assert _save_day(dashboard, {**local, "Origin": "http://127.0.0.1:8765"}) == 303
    assert len(json.loads(dashboard.state.daily_prep_path.read_text())["entries"]) == 1


def test_allowed_tailnet_view_stays_read_only(dashboard: DashboardServer) -> None:
    tailnet = {"Host": TAILNET, "Tailscale-User-Login": "uzi@github", "X-Forwarded-For": "100.64.0.9"}
    assert _get(dashboard, tailnet) == 200
    assert _save_day(dashboard, tailnet) == 403
    assert not dashboard.state.daily_prep_path.exists()
