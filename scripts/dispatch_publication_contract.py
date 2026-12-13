"""Dispatch the contract gate for the exact commit a publisher put on main.

GitHub deliberately suppresses ordinary workflow events caused by ``GITHUB_TOKEN``
pushes.  Repository dispatch is an explicit exception, so scheduled publishers use
this helper after a successful compare-and-swap push.  The receiving workflow still
validates that the supplied commit is reachable from public main before reading it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.safe_fetch import FetchError, safe_fetch_response  # noqa: E402

GITHUB_API_HOST = "api.github.com"
DISPATCH_RESPONSE_MAX_BYTES = 4096
CONTRACT_EVENT_TYPE = "publication_contract"
GRAPH_DIRTY_EVENT_TYPE = "publication_graph_dirty"
CONTRACT_SCOPES = frozenset({"complete", "source"})
MAX_ATTEMPTS = 4
REQUEST_TIMEOUT_SECONDS = 20.0
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
REPOSITORY_RE = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?/[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?\Z"
)


class DispatchError(RuntimeError):
    """The exact publication commit could not be handed to the contract gate."""


def _validated_sha(value: str) -> str:
    if SHA_RE.fullmatch(value) is None:
        raise DispatchError(
            "publication SHA must be 40 lowercase hexadecimal characters"
        )
    return value


def _validated_repository(value: str) -> str:
    if REPOSITORY_RE.fullmatch(value) is None or ".." in value:
        raise DispatchError("GITHUB_REPOSITORY must be a safe owner/name pair")
    return value


def _validated_scope(value: str) -> str:
    if value not in CONTRACT_SCOPES:
        raise DispatchError("publication scope must be exactly 'source' or 'complete'")
    return value


def _actions_credentials(
    environ: Mapping[str, str],
) -> tuple[str, str] | None:
    """Return the Actions repository/token pair, or None for a human-origin push."""
    if environ.get("GITHUB_ACTIONS") != "true":
        return None
    repository = _validated_repository(environ.get("GITHUB_REPOSITORY", ""))
    token = environ.get("PALIMPSEST_ACTIONS_TOKEN", "")
    if not token or "\n" in token or "\r" in token:
        raise DispatchError("PALIMPSEST_ACTIONS_TOKEN is missing or malformed")
    return repository, token


def _retryable_status(status: int) -> bool:
    return status == 429 or 500 <= status <= 599


def _github_dispatch_policy(url: str) -> None:
    """Admit only the repository dispatch route on the GitHub API origin."""
    parts = urlsplit(url)
    path = parts.path.split("/")
    if (
        parts.scheme != "https"
        or parts.hostname != GITHUB_API_HOST
        or parts.port not in (None, 443)
        or parts.query
        or parts.fragment
        or len(path) != 5
        or path[0] != ""
        or path[1] != "repos"
        or path[4] != "dispatches"
        or REPOSITORY_RE.fullmatch(f"{path[2]}/{path[3]}") is None
    ):
        raise FetchError("the dispatch helper may only POST a repository dispatch")


class _DispatchResponse:
    """The response shape the dispatch loop reads, over one bounded response."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def read(self, limit: int) -> bytes:
        return self._body[:limit]

    def close(self) -> None:
        return None


def _safe_open(request: Request, *, timeout: float) -> _DispatchResponse:
    """Send the dispatch through core.safe_fetch: public pinned address, verified
    TLS, a bounded body and no redirect. A 3xx is returned as its status, so the
    token is never replayed to another location."""
    response = safe_fetch_response(
        request.full_url,
        method=request.get_method(),
        body=request.data,
        max_bytes=DISPATCH_RESPONSE_MAX_BYTES,
        timeout=timeout,
        max_redirects=0,
        headers=dict(request.header_items()),
        url_policy=_github_dispatch_policy,
        return_redirect_response=True,
    )
    return _DispatchResponse(response.status, response.body)


def _dispatch_event(
    event_type: str,
    payload: Mapping[str, str],
    *,
    repository: str,
    token: str,
    attempts: int = MAX_ATTEMPTS,
    opener: Callable[..., object] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> None:
    """Create one closed-protocol repository event, with bounded retries."""
    if event_type not in {CONTRACT_EVENT_TYPE, GRAPH_DIRTY_EVENT_TYPE}:
        raise DispatchError("repository dispatch event type is outside the protocol")
    expected_keys = {"sha", "scope"} if event_type == CONTRACT_EVENT_TYPE else {"sha"}
    if set(payload) != expected_keys:
        raise DispatchError(f"{event_type} payload does not match its closed schema")
    normalized_payload = {"sha": _validated_sha(payload["sha"])}
    if event_type == CONTRACT_EVENT_TYPE:
        normalized_payload["scope"] = _validated_scope(payload["scope"])
    repository = _validated_repository(repository)
    if not token or "\n" in token or "\r" in token:
        raise DispatchError("dispatch token is missing or malformed")
    if attempts < 1 or attempts > MAX_ATTEMPTS:
        raise DispatchError("dispatch attempt count is outside the reviewed bound")

    body = json.dumps(
        {
            "event_type": event_type,
            "client_payload": normalized_payload,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    request = Request(
        f"https://api.github.com/repos/{repository}/dispatches",
        data=body,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    open_request = opener or _safe_open
    last_detail = "request was not attempted"
    for attempt in range(1, attempts + 1):
        retryable = False
        try:
            response = open_request(request, timeout=REQUEST_TIMEOUT_SECONDS)
            try:
                status = int(getattr(response, "status"))
                response.read(4096)
            finally:
                response.close()
            if status == 204:
                print(f"dispatched {event_type} for {normalized_payload['sha']}")
                return
            retryable = _retryable_status(status)
            last_detail = f"GitHub returned HTTP {status}"
        except HTTPError as error:
            retryable = _retryable_status(error.code)
            last_detail = f"GitHub returned HTTP {error.code}"
        except (OSError, URLError, FetchError) as error:
            retryable = True
            last_detail = f"GitHub request failed: {type(error).__name__}"

        if not retryable or attempt == attempts:
            break
        delay = float(attempt * 2)
        print(
            f"contract dispatch attempt {attempt} failed; retrying in {delay:g}s",
            file=sys.stderr,
        )
        sleeper(delay)

    raise DispatchError(
        f"{event_type} dispatch failed after {attempt} attempt(s): {last_detail}"
    )


def dispatch(
    revision: str,
    *,
    scope: str,
    repository: str,
    token: str,
    attempts: int = MAX_ATTEMPTS,
    opener: Callable[..., object] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> None:
    """Dispatch the exact scoped contract and, for source commits, graph closure."""
    revision = _validated_sha(revision)
    scope = _validated_scope(scope)
    common = {
        "repository": repository,
        "token": token,
        "attempts": attempts,
        "opener": opener,
        "sleeper": sleeper,
    }
    _dispatch_event(
        CONTRACT_EVENT_TYPE,
        {"sha": revision, "scope": scope},
        **common,
    )
    if scope == "source":
        _dispatch_event(
            GRAPH_DIRTY_EVENT_TYPE,
            {"sha": revision},
            **common,
        )


def _head(repo: Path) -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=False,
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        raise DispatchError("could not resolve the publication checkout HEAD")
    return _validated_sha(completed.stdout.strip())


def dispatch_current_head(
    revision: str,
    *,
    scope: str,
    repo: Path = ROOT,
    environ: Mapping[str, str] = os.environ,
) -> bool:
    """Dispatch an Actions publication, or defer to a human push's normal event."""
    revision = _validated_sha(revision)
    scope = _validated_scope(scope)
    if _head(repo) != revision:
        raise DispatchError("publication SHA does not match the checkout HEAD")
    credentials = _actions_credentials(environ)
    if credentials is None:
        print("outside GitHub Actions; the ordinary push event owns the contract gate")
        return False
    repository, token = credentials
    dispatch(revision, scope=scope, repository=repository, token=token)
    return True


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", nargs="?")
    parser.add_argument(
        "--scope",
        choices=sorted(CONTRACT_SCOPES),
        help="closed publication contract scope (required when dispatching)",
    )
    parser.add_argument(
        "--check-environment",
        action="store_true",
        help="validate the Actions dispatch authority without sending an event",
    )
    return parser.parse_args()


def main() -> int:
    arguments = _arguments()
    try:
        if arguments.check_environment:
            if arguments.revision is not None:
                raise DispatchError("--check-environment does not accept a SHA")
            _actions_credentials(os.environ)
            return 0
        if arguments.revision is None:
            raise DispatchError("a publication SHA is required")
        if arguments.scope is None:
            raise DispatchError("--scope is required for a publication dispatch")
        dispatch_current_head(arguments.revision, scope=arguments.scope)
    except (DispatchError, OSError, ValueError) as error:
        print(f"contract dispatch refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
