"""Run refresh jobs inside E2B sandboxes. Off by default.

Why
---
The ledger refresh and the network-heavy collectors run on whichever machine
starts them, with that machine's credentials, files and network. An E2B
sandbox gives each run a fresh, disposable machine that can reach only the
hosts the job declares, sees only the files the job declares, and is shut
down on every path. Nothing a remote server returns can touch the host's
working tree except through the declared outputs, and those are checked here
before they are written.

How a run works
---------------
A job names one first-party module (``scripts.<name>``), the repository files
it needs, the hosts it may reach and the files it produces. The runner uploads
exactly those files, runs ``python3 -s -m <module>`` in the sandbox, reads the
declared outputs back and kills the sandbox. The caller gets an envelope in
the same shape as the shared LiquiLens E2B core (financial-evidence-skills,
``financial_evidence.e2b``): the job, a SHA-256 over the exact files and
command that ran, the hosts, the pinned packages, where it ran, both clocks,
and a receipt (path, SHA-256, size) for every file in and out.

Off by default
--------------
Nothing calls this module unless ``scripts/e2b_refresh.py`` is run. That
script runs locally unless ``--sandbox`` is given (or ``PALIMPSEST_E2B=1``)
and ``E2B_API_KEY`` is set. Without a key it falls back to the same job in a
local subprocess, labelled ``local-subprocess`` in the envelope: same files,
same command, no sandbox isolation.

The API key is read from the environment only. It is never written to a file,
a log line, an envelope, or the sandbox.

Accepting outputs
-----------------
A sandbox is isolated, not trusted. :func:`accept_outputs` writes an output
only when the job declares it, the local copy has not moved since it was
uploaded, a ``.json`` output parses as one JSON object, and a ``.jsonl``
output that already exists locally comes back as an append-only extension of
the local bytes. An output that comes back unchanged is not written and not
reported as written: both collectors exit 0 and write nothing when their
source gives them nothing. :func:`accept_ledger` adds the
sealed-ledger checks: the chain verifies, it extends the local chain, and it
adds exactly one seal for each uploaded reading, with that reading's local
digest, and nothing else.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from core import sealed_ledger

SCHEMA = "palimpsest.e2b-run.v1"
KEY_ENV = "E2B_API_KEY"
ENABLE_ENV = "PALIMPSEST_E2B"
TEMPLATE_ENV = "PALIMPSEST_E2B_TEMPLATE"
E2B_SDK_PIN = "e2b==2.67.1"
WORKDIR = "/home/user/palimpsest"
DEFAULT_TIMEOUT = 600
MAX_TIMEOUT = 3600
STARTUP_ALLOWANCE = 120  # a sandbox may live this many seconds longer than its job; then E2B ends it
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_BYTES = 256 * 1024 * 1024
CLOCK_SKEW = timedelta(minutes=10)

NAME = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
MODULE = re.compile(r"^scripts\.[a-z_][a-z0-9_]*$")
HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
RELATIVE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)*$")
ARGUMENT = re.compile(r"^[A-Za-z0-9_.:=/-]{1,200}$")
# Only exact pins: a sandbox run must be reproducible from its envelope.
PINNED = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[A-Za-z0-9.+!-]+$")
PACKAGE_HOSTS = ("pypi.org", "files.pythonhosted.org")
DIGEST = re.compile(r"[0-9a-f]{64}")
SEAL_FIELDS = ("seq", "ts", "source", "payload_sha256", "prev_hash", "entry_hash")
LIMITATIONS = (
    "A run of first-party code, not an independent measurement. The envelope records "
    "which files and command ran and which bytes came back. It is not signed, and it does "
    "not show that upstream data are complete or correct."
)
LOCAL_LIMITATION = " This run was local, without a sandbox: nothing held it to the listed hosts."


class SandboxError(RuntimeError):
    """The job did not finish cleanly. Never read as an empty answer."""


@dataclass(frozen=True)
class RefreshJob:
    """One first-party module, the files it needs, the hosts it may reach."""

    name: str
    module: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    hosts: tuple[str, ...] = ()
    optional_inputs: tuple[str, ...] = ()
    args: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()
    ok_exit_codes: tuple[int, ...] = (0,)
    timeout: int = DEFAULT_TIMEOUT
    description: str = ""

    def __post_init__(self) -> None:
        if not NAME.match(self.name):
            raise ValueError(f"job name must be lower-case letters, digits or _: {self.name!r}")
        if not MODULE.match(self.module):
            raise ValueError(f"module must be scripts.<identifier>: {self.module!r}")
        if not isinstance(self.timeout, int) or not 10 <= self.timeout <= MAX_TIMEOUT:
            raise ValueError(f"timeout must be 10 to {MAX_TIMEOUT} seconds")
        for host in self.hosts:
            if not HOST.match(host):
                raise ValueError(f"not a plain host name: {host!r}")
        for package in self.packages:
            if not PINNED.match(package):
                raise ValueError(f"packages must be exact pins like name==1.2.3: {package!r}")
        for argument in self.args:
            if not ARGUMENT.match(argument):
                raise ValueError(f"argument outside the closed character set: {argument!r}")
        for path in (*self.inputs, *self.optional_inputs, *self.outputs):
            _check_relative(path)
        for path in self.outputs:
            if not path.startswith("readings/"):
                raise ValueError(f"outputs must be under readings/: {path!r}")

    @property
    def argv(self) -> list[str]:
        return ["python3", "-s", "-m", self.module, *self.args]

    @property
    def egress(self) -> list[str]:
        """Hosts the sandbox may reach: the job's own, plus PyPI when it installs packages."""
        return sorted(set(self.hosts) | (set(PACKAGE_HOSTS) if self.packages else set()))


@dataclass
class RunOutcome:
    """What a run returns: the envelope, the output bytes, and a bounded log."""

    envelope: dict[str, Any]
    outputs: dict[str, bytes] = field(default_factory=dict)
    log: str = ""


def _check_relative(path: str) -> None:
    if not RELATIVE.match(path) or any(part in {".", ".."} for part in path.split("/")):
        raise ValueError(f"not a plain repository-relative path: {path!r}")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_regular(path: Path) -> bytes:
    metadata = path.lstat()
    if not path.is_file() or path.is_symlink():
        raise SandboxError(f"input is not a regular file: {path.name}")
    if metadata.st_size > MAX_FILE_BYTES:
        raise SandboxError(f"input is larger than {MAX_FILE_BYTES} bytes: {path.name}")
    return path.read_bytes()


def collect_inputs(job: RefreshJob, root: Path, extra: tuple[str, ...] = ()) -> dict[str, bytes]:
    """The exact files a run uploads, keyed by repository-relative path."""
    files: dict[str, bytes] = {}
    for rel in job.inputs:
        target = root / rel
        if not target.exists():
            raise SandboxError(f"required input is missing: {rel}")
        files[rel] = _read_regular(target)
    for rel in (*job.optional_inputs, *extra):
        _check_relative(rel)
        target = root / rel
        if target.exists() or target.is_symlink():
            files[rel] = _read_regular(target)
    if sum(len(data) for data in files.values()) > MAX_UPLOAD_BYTES:
        raise SandboxError(f"inputs exceed {MAX_UPLOAD_BYTES} bytes")
    return dict(sorted(files.items()))


def code_sha256(job: RefreshJob, files: Mapping[str, bytes]) -> str:
    """SHA-256 over the command, the pins and every uploaded file's digest."""
    manifest = {
        "argv": job.argv,
        "packages": list(job.packages),
        "files": [[rel, _sha256(data)] for rel, data in sorted(files.items())],
    }
    return _sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _receipts(files: Mapping[str, bytes]) -> list[dict[str, Any]]:
    return [{"path": rel, "sha256": _sha256(data), "bytes": len(data)} for rel, data in sorted(files.items())]


def envelope(
    job: RefreshJob,
    files: Mapping[str, bytes],
    outputs: Mapping[str, bytes],
    *,
    exit_code: int,
    executed_in: str,
    started: str,
    sandbox_id: str | None = None,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "job": job.name,
        "code_sha256": code_sha256(job, files),
        "params": {"module": job.module, "args": list(job.args)},
        "hosts": list(job.hosts),
        "packages": list(job.packages),
        "executed_in": executed_in,
        "sandbox_id": sandbox_id,
        "started_utc": started,
        "finished_utc": _now(),
        "result": {
            "exit_code": exit_code,
            "files_in": _receipts(files),
            "outputs": _receipts(outputs),
            "missing_outputs": [rel for rel in job.outputs if rel not in outputs],
        },
        "limitations": LIMITATIONS + (LOCAL_LIMITATION if executed_in == "local-subprocess" else ""),
    }


def _tail(*texts: str | None, limit: int = 4000) -> str:
    joined = "\n".join(text for text in texts if text)
    return joined[-limit:]


def has_key(env: Mapping[str, str] | None = None) -> bool:
    return bool((env if env is not None else os.environ).get(KEY_ENV))


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether the operator turned the sandbox path on by environment."""
    return (env if env is not None else os.environ).get(ENABLE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def default_factory(job: RefreshJob, digest: str):
    try:
        from e2b import Sandbox
    except ImportError as exc:
        raise SandboxError(f"install the E2B SDK: pip install {E2B_SDK_PIN}") from exc
    network = (
        {"allow_out": job.egress, "deny_out": ["0.0.0.0/0"]}
        if job.egress
        else {"deny_out": ["0.0.0.0/0"]}
    )
    options: dict[str, Any] = {
        "timeout": job.timeout + STARTUP_ALLOWANCE,
        "metadata": {"job": job.name, "code_sha256": digest[:16]},
        "network": network,
    }
    template = os.environ.get(TEMPLATE_ENV, "").strip()
    if template:
        options["template"] = template
    return Sandbox.create(**options)


def _command_result(run: Callable[[], Any]) -> tuple[int, str]:
    """Run one sandbox command; a non-zero exit is a result, not a crash."""
    try:
        outcome = run()
    except Exception as exc:  # the SDK raises CommandExitException on a non-zero exit
        code = getattr(exc, "exit_code", None)
        if not isinstance(code, int):
            raise
        return code, _tail(getattr(exc, "stdout", ""), getattr(exc, "stderr", ""))
    return int(getattr(outcome, "exit_code", 0) or 0), _tail(
        getattr(outcome, "stdout", ""), getattr(outcome, "stderr", "")
    )


def _read_output(sandbox: Any, rel: str) -> bytes | None:
    try:
        data = sandbox.files.read(f"{WORKDIR}/{rel}", format="bytes")
    except Exception as exc:
        # Only a missing file means the job wrote nothing; a missing sandbox is a failure.
        if type(exc).__name__ in {"FileNotFoundException", "NotFoundException"}:
            return None
        raise
    data = bytes(data)
    if len(data) > MAX_FILE_BYTES:
        raise SandboxError(f"output is larger than {MAX_FILE_BYTES} bytes: {rel}")
    return data


def run_in_sandbox(
    job: RefreshJob,
    root: Path,
    *,
    extra_inputs: tuple[str, ...] = (),
    sandbox_factory: Callable[[RefreshJob, str], Any] | None = None,
) -> RunOutcome:
    """Run a job in a fresh E2B sandbox. The sandbox is killed on every path."""
    if sandbox_factory is None and not has_key():
        raise SandboxError(f"set {KEY_ENV} to your E2B API key to run in a sandbox")
    files = collect_inputs(job, root, extra_inputs)
    digest = code_sha256(job, files)
    started = _now()
    sandbox = (sandbox_factory or default_factory)(job, digest)
    try:
        for rel, data in files.items():
            sandbox.files.write(f"{WORKDIR}/{rel}", data)
        log = ""
        if job.packages:
            command = "python3 -m pip install --quiet --disable-pip-version-check " + " ".join(
                shlex.quote(package) for package in job.packages
            )
            code, log = _command_result(lambda: sandbox.commands.run(command, cwd=WORKDIR, timeout=600))
            if code != 0:
                raise SandboxError(f"package install failed with exit code {code}")
        command = shlex.join(job.argv)
        exit_code, log = _command_result(
            lambda: sandbox.commands.run(command, cwd=WORKDIR, envs={"PYTHONDONTWRITEBYTECODE": "1"},
                                         timeout=job.timeout)
        )
        outputs = {rel: data for rel in job.outputs if (data := _read_output(sandbox, rel)) is not None}
    finally:
        sandbox.kill()
    return RunOutcome(
        envelope(job, files, outputs, exit_code=exit_code, executed_in="e2b-sandbox",
                 started=started, sandbox_id=getattr(sandbox, "sandbox_id", None)),
        outputs,
        log,
    )


def run_local(
    job: RefreshJob,
    root: Path,
    *,
    extra_inputs: tuple[str, ...] = (),
    python: str | None = None,
) -> RunOutcome:
    """Run the same files and command in a local subprocess (fallback, offline tests).

    This gives no sandbox isolation: the job reaches whatever this machine can
    reach. It does keep the job inside a private copy of its declared inputs.
    """
    if job.packages:
        raise SandboxError("a local run cannot install packages; install them first or use --sandbox")
    files = collect_inputs(job, root, extra_inputs)
    started = _now()
    with tempfile.TemporaryDirectory(prefix="palimpsest-job-") as folder:
        work = Path(folder)
        for rel, data in files.items():
            target = work / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TZ") if key in os.environ}
        env.update(PYTHONDONTWRITEBYTECODE="1", HOME=folder)
        argv = [python or sys.executable, *job.argv[1:]]
        try:
            done = subprocess.run(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=job.timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise SandboxError(f"job ran longer than {job.timeout} s") from exc
        outputs = {}
        for rel in job.outputs:
            target = work / rel
            if target.is_file() and not target.is_symlink():
                outputs[rel] = _read_regular(target)
    return RunOutcome(
        envelope(job, files, outputs, exit_code=done.returncode, executed_in="local-subprocess",
                 started=started),
        outputs,
        _tail(done.stdout, done.stderr),
    )


def check_exit(job: RefreshJob, outcome: RunOutcome) -> None:
    code = outcome.envelope["result"]["exit_code"]
    if code not in job.ok_exit_codes:
        raise SandboxError(f"{job.name} exited with code {code}")


def _check_output(rel: str, data: bytes, local: bytes | None) -> None:
    if rel.endswith(".json"):
        try:
            value = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SandboxError(f"{rel} is not valid JSON") from exc
        if not isinstance(value, dict):
            raise SandboxError(f"{rel} is not a JSON object")
    if rel.endswith(".jsonl"):
        if local is not None and not data.startswith(local):
            raise SandboxError(f"{rel} does not extend the local file: append-only outputs may not rewrite history")
        for number, line in enumerate(data.decode("utf-8").splitlines(), start=1):
            if line.strip():
                try:
                    json.loads(line)
                except ValueError as exc:
                    raise SandboxError(f"{rel} line {number} is not valid JSON") from exc


def accept_outputs(job: RefreshJob, root: Path, outcome: RunOutcome) -> list[str]:
    """Check every output, then write the changed ones and return their paths. Nothing is written if any check fails."""
    check_exit(job, outcome)
    checked: list[tuple[Path, bytes]] = []
    receipts = {item["path"]: item["sha256"] for item in outcome.envelope["result"]["outputs"]}
    uploaded = {item["path"]: item["sha256"] for item in outcome.envelope["result"]["files_in"]}
    for rel, data in sorted(outcome.outputs.items()):
        if rel not in job.outputs:
            raise SandboxError(f"undeclared output: {rel}")
        if receipts.get(rel) != _sha256(data):
            raise SandboxError(f"output does not match its receipt: {rel}")
        target = root / rel
        local = _read_regular(target) if target.exists() or target.is_symlink() else None
        if (None if local is None else _sha256(local)) != uploaded.get(rel):
            raise SandboxError(f"{rel} changed on this machine during the run; run the job again")
        _check_output(rel, data, local)
        if data != local:
            checked.append((target, data))
    written = []
    for target, data in checked:
        sealed_ledger.atomic_replace_bytes(target, data)
        written.append(str(target.relative_to(root)))
    return written


def _parse_ledger(raw: bytes) -> list[dict]:
    """Parse ledger bytes with the ledger's own strict reader."""
    with tempfile.TemporaryDirectory(prefix="palimpsest-ledger-") as folder:
        path = Path(folder) / "ledger.jsonl"
        path.write_bytes(raw)
        try:
            return sealed_ledger.read_ledger(str(path))
        except sealed_ledger.LedgerFormatError as exc:
            raise SandboxError(f"the returned ledger does not parse: {exc}") from exc


def accept_ledger(
    root: Path,
    ledger_rel: str,
    outcome: RunOutcome,
    *,
    local_bytes: bytes,
    uploaded_digests: Mapping[str, str],
) -> list[dict]:
    """Accept a ledger the sandbox extended, after checking it against the host.

    ``uploaded_digests`` maps each uploaded reading's source name to the
    digest the host computed from its own copy. Returns the new entries.
    """
    data = outcome.outputs.get(ledger_rel)
    if data is None:
        raise SandboxError("the run returned no ledger")
    if not data.startswith(local_bytes):
        raise SandboxError("the returned ledger does not extend the local ledger")
    entries = _parse_ledger(data)
    ok, problems = sealed_ledger.verify(entries)
    if not ok:
        raise SandboxError("the returned ledger does not verify: " + "; ".join(problems[:3]))
    new = entries[len(_parse_ledger(local_bytes)):]
    started = datetime.fromisoformat(outcome.envelope["started_utc"]) - CLOCK_SKEW
    finished = datetime.fromisoformat(outcome.envelope["finished_utc"]) + CLOCK_SKEW
    for entry in new:
        source, digest = entry["source"], entry["payload_sha256"]
        # verify() only recomputes the hash of what an entry says, so an unknown source or a null digest passes it.
        if not isinstance(source, str) or source not in uploaded_digests:
            raise SandboxError(f"the ledger seals {source!r}, which was not uploaded")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise SandboxError(f"seal for {source!r} has a malformed digest")
        if digest != uploaded_digests[source]:
            raise SandboxError(f"seal for {source!r} does not match the host's copy of that reading")
        try:
            on_time = started <= datetime.fromisoformat(entry["ts"]) <= finished
        except (TypeError, ValueError):  # not a time, or a time without its zone
            on_time = False
        if not on_time:
            raise SandboxError(f"seal for {source!r} is timed outside the run")
    # The host could read every reading it uploaded, so each one has to come back sealed, once.
    sealed = sorted(entry["source"] for entry in new)
    if sealed != sorted(uploaded_digests):
        unsealed = sorted(set(uploaded_digests) - set(sealed))
        repeated = sorted({source for source in sealed if sealed.count(source) > 1})
        raise SandboxError(f"the run did not seal {', '.join(unsealed)}" if unsealed
                           else f"the run sealed {', '.join(repeated)} more than once")
    # The hash covers these fields and nothing else, so any other text in a line would be published unsealed.
    lines = (json.dumps({key: entry[key] for key in SEAL_FIELDS}, ensure_ascii=False) + "\n" for entry in new)
    if data != local_bytes + "".join(lines).encode("utf-8"):
        raise SandboxError("the returned ledger holds more than its seals")
    target = root / ledger_rel
    with sealed_ledger.ledger_lock(target):
        current = _read_regular(target) if target.exists() else b""
        if current != local_bytes:
            raise SandboxError("the local ledger changed during the run; run the refresh again")
        sealed_ledger.atomic_replace_bytes(target, data)
    return new
