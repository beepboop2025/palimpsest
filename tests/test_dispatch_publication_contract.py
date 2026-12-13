from __future__ import annotations

import json
import subprocess
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

import core.safe_fetch as safe_fetch
from scripts import dispatch_publication_contract


class _Response:
    def __init__(self, status: int = 204) -> None:
        self.status = status
        self.closed = False

    def read(self, _limit: int) -> bytes:
        return b""

    def close(self) -> None:
        self.closed = True


def test_complete_dispatch_posts_one_exact_scoped_contract() -> None:
    revision = "a" * 40
    response = _Response()
    requests: list[tuple[object, float]] = []

    def opener(request: object, *, timeout: float) -> _Response:
        requests.append((request, timeout))
        return response

    dispatch_publication_contract.dispatch(
        revision,
        scope="complete",
        repository="beepboop2025/palimpsest",
        token="secret-token",
        opener=opener,
    )

    assert len(requests) == 1
    request, timeout = requests[0]
    assert request.full_url == (
        "https://api.github.com/repos/beepboop2025/palimpsest/dispatches"
    )
    assert request.method == "POST"
    assert timeout == dispatch_publication_contract.REQUEST_TIMEOUT_SECONDS
    assert request.get_header("Authorization") == "Bearer secret-token"
    assert json.loads(request.data) == {
        "event_type": "publication_contract",
        "client_payload": {"sha": revision, "scope": "complete"},
    }
    assert response.closed is True


def test_source_dispatch_requests_exact_contract_then_idempotent_graph_closure() -> (
    None
):
    revision = "d" * 40
    requests: list[object] = []

    def opener(request: object, *, timeout: float) -> _Response:
        assert timeout == dispatch_publication_contract.REQUEST_TIMEOUT_SECONDS
        requests.append(request)
        return _Response()

    dispatch_publication_contract.dispatch(
        revision,
        scope="source",
        repository="beepboop2025/palimpsest",
        token="secret-token",
        opener=opener,
    )

    assert [json.loads(request.data) for request in requests] == [
        {
            "event_type": "publication_contract",
            "client_payload": {"sha": revision, "scope": "source"},
        },
        {
            "event_type": "publication_graph_dirty",
            "client_payload": {"sha": revision},
        },
    ]


@pytest.mark.parametrize(
    ("revision", "repository"),
    [
        ("A" * 40, "beepboop2025/palimpsest"),
        ("a" * 39, "beepboop2025/palimpsest"),
        ("a" * 40, "../palimpsest"),
        ("a" * 40, "beepboop2025/palimpsest/extra"),
    ],
)
def test_dispatch_rejects_unsafe_identity_before_opening_a_request(
    revision: str,
    repository: str,
) -> None:
    def opener(_request: object, *, timeout: float) -> _Response:
        raise AssertionError(f"request unexpectedly opened with timeout {timeout}")

    with pytest.raises(dispatch_publication_contract.DispatchError):
        dispatch_publication_contract.dispatch(
            revision,
            scope="complete",
            repository=repository,
            token="secret-token",
            opener=opener,
        )


def test_dispatch_retries_transient_transport_failures_with_a_bound() -> None:
    outcomes: list[object] = [
        URLError("temporary"),
        HTTPError("https://api.github.com", 503, "unavailable", {}, None),
        _Response(),
    ]
    delays: list[float] = []

    def opener(_request: object, *, timeout: float) -> _Response:
        assert timeout == dispatch_publication_contract.REQUEST_TIMEOUT_SECONDS
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    dispatch_publication_contract.dispatch(
        "b" * 40,
        scope="complete",
        repository="beepboop2025/palimpsest",
        token="secret-token",
        opener=opener,
        sleeper=delays.append,
    )

    assert delays == [2.0, 4.0]
    assert outcomes == []


def test_dispatch_current_head_requires_the_payload_to_match_head(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "config", "user.name", "Palimpsest tests"],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "tests@palimpsest.info"],
        cwd=tmp_path,
        check=True,
    )
    (tmp_path / "reading.json").write_text("{}\n", encoding="utf-8")
    subprocess.run(["git", "add", "reading.json"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "reading"], cwd=tmp_path, check=True)

    with pytest.raises(
        dispatch_publication_contract.DispatchError,
        match="does not match",
    ):
        dispatch_publication_contract.dispatch_current_head(
            "c" * 40,
            scope="complete",
            repo=tmp_path,
            environ={},
        )


def test_dispatch_rejects_an_open_ended_scope_before_opening_a_request() -> None:
    def opener(_request: object, *, timeout: float) -> _Response:
        raise AssertionError(f"request unexpectedly opened with timeout {timeout}")

    with pytest.raises(
        dispatch_publication_contract.DispatchError,
        match="exactly 'source' or 'complete'",
    ):
        dispatch_publication_contract.dispatch(
            "e" * 40,
            scope="partial",
            repository="beepboop2025/palimpsest",
            token="secret-token",
            opener=opener,
        )


def test_actions_environment_requires_explicit_narrow_token() -> None:
    with pytest.raises(
        dispatch_publication_contract.DispatchError,
        match="PALIMPSEST_ACTIONS_TOKEN",
    ):
        dispatch_publication_contract._actions_credentials(  # noqa: SLF001
            {
                "GITHUB_ACTIONS": "true",
                "GITHUB_REPOSITORY": "beepboop2025/palimpsest",
            }
        )


# The default opener sends the dispatch through core.safe_fetch. Only DNS and the
# socket dial are replaced, so the real policy, address checks and header rules run.
GITHUB_API_IP = "140.82.112.6"


class _WireResponse:
    def __init__(self, status: int, *, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self.headers = dict(headers or {})
        self.closed = False

    def getheader(self, name: str, default: str | None = None) -> str | None:
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return default

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self.headers.items())

    def read(self, _limit: int) -> bytes:
        return b""

    def close(self) -> None:
        self.closed = True


class _WireConn:
    def __init__(self, response: _WireResponse) -> None:
        self.response = response
        self.requested: tuple[object, ...] | None = None
        self.closed = False

    def request(self, method, path, body=None, headers=None) -> None:
        self.requested = (method, path, body, dict(headers or {}))

    def getresponse(self) -> _WireResponse:
        return self.response

    def close(self) -> None:
        self.closed = True


def _wire(monkeypatch, statuses: list[int], *, address: str = GITHUB_API_IP):
    def getaddrinfo(host, *_args, **_kwargs):
        assert host == "api.github.com", host
        return [(2, 1, 6, "", (address, 0))]

    dials: list[tuple[str, str, int, _WireConn]] = []

    def connect(scheme, host, ip, port, timeout, ctx):
        status = statuses.pop(0)
        headers = {"Location": "https://example.org/elsewhere"} if 300 <= status < 400 else {}
        conn = _WireConn(_WireResponse(status, headers=headers))
        dials.append((host, ip, port, conn))
        return conn

    monkeypatch.setattr(safe_fetch.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(safe_fetch, "_connect", connect)
    return dials


def test_default_opener_posts_through_the_hardened_transport(monkeypatch) -> None:
    dials = _wire(monkeypatch, [204])

    dispatch_publication_contract.dispatch(
        "c" * 40,
        scope="complete",
        repository="beepboop2025/palimpsest",
        token="secret-token",
    )

    assert len(dials) == 1
    host, ip, port, conn = dials[0]
    assert (host, ip, port) == ("api.github.com", GITHUB_API_IP, 443)
    method, path, body, headers = conn.requested
    assert (method, path) == ("POST", "/repos/beepboop2025/palimpsest/dispatches")
    assert json.loads(body) == {
        "event_type": "publication_contract",
        "client_payload": {"sha": "c" * 40, "scope": "complete"},
    }
    assert headers["Authorization"] == "Bearer secret-token"
    assert conn.closed


def test_default_opener_never_replays_the_token_through_a_redirect(monkeypatch) -> None:
    dials = _wire(monkeypatch, [307])
    delays: list[float] = []

    with pytest.raises(dispatch_publication_contract.DispatchError, match="HTTP 307"):
        dispatch_publication_contract.dispatch(
            "d" * 40,
            scope="complete",
            repository="beepboop2025/palimpsest",
            token="secret-token",
            sleeper=delays.append,
        )

    # A 3xx is final: one request, to GitHub only, and no retry.
    assert [(host, ip) for host, ip, _port, _conn in dials] == [
        ("api.github.com", GITHUB_API_IP)
    ]
    assert delays == []


def test_default_opener_retries_transient_statuses_with_a_bound(monkeypatch) -> None:
    dials = _wire(monkeypatch, [503, 429, 204])
    delays: list[float] = []

    dispatch_publication_contract.dispatch(
        "e" * 40,
        scope="complete",
        repository="beepboop2025/palimpsest",
        token="secret-token",
        sleeper=delays.append,
    )

    assert len(dials) == 3
    assert delays == [2.0, 4.0]


def test_default_opener_treats_a_non_public_answer_as_a_failed_attempt(
    monkeypatch,
) -> None:
    dials = _wire(monkeypatch, [204, 204, 204, 204], address="10.1.2.3")
    delays: list[float] = []

    with pytest.raises(
        dispatch_publication_contract.DispatchError, match="BlockedAddressError"
    ):
        dispatch_publication_contract.dispatch(
            "f" * 40,
            scope="complete",
            repository="beepboop2025/palimpsest",
            token="secret-token",
            sleeper=delays.append,
        )

    assert dials == []
    assert delays == [2.0, 4.0, 6.0]


@pytest.mark.parametrize("url", [
    "https://example.org/repos/beepboop2025/palimpsest/dispatches",
    "http://api.github.com/repos/beepboop2025/palimpsest/dispatches",
    "https://api.github.com/repos/beepboop2025/palimpsest/dispatches?x=1",
    "https://api.github.com/repos/beepboop2025/palimpsest/actions/runs",
    "https://api.github.com:8443/repos/beepboop2025/palimpsest/dispatches",
])
def test_dispatch_policy_admits_only_the_repository_dispatch_route(url: str) -> None:
    with pytest.raises(safe_fetch.FetchError):
        dispatch_publication_contract._github_dispatch_policy(url)  # noqa: SLF001


def test_dispatch_policy_admits_the_route_it_builds() -> None:
    dispatch_publication_contract._github_dispatch_policy(  # noqa: SLF001
        "https://api.github.com/repos/beepboop2025/palimpsest/dispatches"
    )

