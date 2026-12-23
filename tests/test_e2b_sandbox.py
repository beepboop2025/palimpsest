"""The E2B path for the ledger refresh and the heavy collectors, offline.

No test here reaches E2B or the network. A fake sandbox runs the uploaded
files with the real interpreter in a private folder, so the ledger refresh is
exercised end to end; collector runs are simulated by a fake that writes
chosen outputs, so the acceptance checks see real bytes.
"""
from __future__ import annotations

import ast
import io
import json
import shutil
import subprocess as _subprocess
import sys
import tempfile
import types
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

import pytest

from collectors import censored_planet, ooni_aggregation
from core import e2b_sandbox as box
from core import sealed_ledger as led
from scripts import e2b_refresh as cli

REPO = Path(__file__).resolve().parent.parent
LEDGER = cli.LEDGER


class FakeCommandExit(Exception):
    def __init__(self, exit_code: int, stdout: str = "", stderr: str = ""):
        super().__init__(f"exit {exit_code}")
        self.exit_code, self.stdout, self.stderr = exit_code, stdout, stderr


class FileNotFoundException(Exception):
    """Named like the SDK's exception for a missing file."""


def _execute(folder: Path, command: str):
    """Run an uploaded command for real, with this interpreter, in the fake sandbox's folder."""
    argv = [sys.executable if part == "python3" else part for part in command.split(" ")]
    done = _subprocess.run(argv, cwd=folder, capture_output=True, text=True, timeout=60,
                           env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
    if done.returncode:
        raise FakeCommandExit(done.returncode, done.stdout, done.stderr)
    return types.SimpleNamespace(exit_code=0, stdout=done.stdout, stderr=done.stderr)


class FakeSandbox:
    """Files and commands like the E2B SDK; commands run locally in a private folder."""

    def __init__(self, job, digest, *, script=None, fail_with=None):
        self.job, self.digest, self.script, self.fail_with = job, digest, script, fail_with
        self.folder = Path(tempfile.mkdtemp(prefix="fake-e2b-"))
        self.sandbox_id = "sbx-test-0001"
        self.killed = False
        self.written: list[str] = []
        self.uploads: dict[str, bytes] = {}
        self.commands_run: list[tuple[str, str]] = []
        self.files = types.SimpleNamespace(write=self._write, read=self._read)
        self.commands = types.SimpleNamespace(run=self._run)

    def _local(self, path: str) -> Path:
        assert path.startswith(box.WORKDIR + "/")
        return self.folder / path[len(box.WORKDIR) + 1:]

    def _write(self, path, data):
        target = self._local(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        self.written.append(path)
        self.uploads[path] = bytes(data)

    def _read(self, path, format="text"):
        target = self._local(path)
        if not target.exists():
            raise FileNotFoundException(path)
        return target.read_bytes() if format == "bytes" else target.read_text()

    def _run(self, command, cwd=None, envs=None, timeout=None):
        self.commands_run.append((command, cwd))
        if self.fail_with is not None:
            raise self.fail_with
        if self.script is not None:
            return self.script(self.folder)
        return _execute(self.folder, command)

    def kill(self):
        self.killed = True
        shutil.rmtree(self.folder, ignore_errors=True)


class Factory:
    def __init__(self, **options):
        self.options = options
        self.made: list[FakeSandbox] = []

    def __call__(self, job, digest):
        sandbox = FakeSandbox(job, digest, **self.options)
        self.made.append(sandbox)
        return sandbox


def _tree(tmp_path: Path) -> Path:
    """A minimal checkout: the real sealing code, two readings, one old seal."""
    root = tmp_path / "repo"
    for rel in ("core/__init__.py", "core/sealed_ledger.py", "scripts/seal_readings.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, root / rel)
    readings = root / "readings"
    readings.mkdir()
    (readings / "alpha-latest.json").write_text(json.dumps({"value": 1}), encoding="utf-8")
    led.append_seal(str(root / LEDGER), "alpha", {"value": 0})
    (readings / "beta-latest.json").write_text(json.dumps({"value": 2}), encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# Jobs are closed and declared
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("change", [
    {"hosts": ("https://example.org",)},
    {"packages": ("requests",)},
    {"inputs": ("../secret",)},
    {"outputs": ("core/sealed_ledger.py",)},
    {"args": ("--x; rm -rf /",)},
    {"module": "os.system"},
    {"timeout": 5},
])
def test_jobs_refuse_anything_outside_the_closed_shape(change):
    base = dict(name="demo_job", module="scripts.demo", inputs=("core/__init__.py",),
                outputs=("readings/demo-latest.json",))
    with pytest.raises(ValueError):
        box.RefreshJob(**{**base, **change})


def _first_party_imports(module_path: Path) -> set[str]:
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return {name for name in names if name.split(".")[0] in {"core", "collectors", "processors", "scripts"}}


@pytest.mark.parametrize("name", sorted(cli.JOBS))
def test_each_job_uploads_every_first_party_module_it_imports(name):
    job = cli.JOBS[name]
    uploaded = set(job.inputs)
    pending = [job.module.replace(".", "/") + ".py"]
    seen = set()
    while pending:
        rel = pending.pop()
        if rel in seen:
            continue
        seen.add(rel)
        assert rel in uploaded, f"{name} imports {rel} without uploading it"
        for module in _first_party_imports(REPO / rel):
            candidate = module.replace(".", "/") + ".py"
            if (REPO / candidate).is_file():
                pending.append(candidate)
                package = candidate.split("/")[0] + "/__init__.py"
                if (REPO / package).is_file():
                    assert package in uploaded, f"{name} needs {package}"


def test_declared_hosts_are_the_hosts_the_collectors_pin():
    from urllib.parse import urlsplit

    assert cli.JOBS["censored_planet"].hosts == (urlsplit(censored_planet.ENDPOINT).hostname,)
    pinned = {urlsplit(value).hostname for value in vars(ooni_aggregation).values()
              if isinstance(value, str) and value.startswith("https://")}
    assert set(cli.JOBS["ooni_gfw"].hosts) == pinned
    assert cli.JOBS["readings_ledger_refresh"].hosts == ()
    assert cli.JOBS["readings_ledger_refresh"].egress == []


def test_the_sdk_is_asked_for_one_job_and_a_closed_network(monkeypatch):
    calls = {}

    class Sandbox:
        @classmethod
        def create(cls, **kwargs):
            calls.update(kwargs)
            return "sandbox"

    monkeypatch.setitem(sys.modules, "e2b", types.SimpleNamespace(Sandbox=Sandbox))
    monkeypatch.setenv(box.KEY_ENV, "e2b_secret_key_for_test")
    monkeypatch.delenv(box.TEMPLATE_ENV, raising=False)
    job = cli.JOBS["censored_planet"]
    assert box.default_factory(job, "ab" * 32) == "sandbox"
    assert calls["network"] == {"allow_out": ["data.censoredplanet.org"], "deny_out": ["0.0.0.0/0"]}
    assert calls["metadata"] == {"job": "censored_planet", "code_sha256": "ab" * 8}
    assert calls["timeout"] == 1020  # seconds a sandbox may live, which is what bounds its cost
    assert "e2b_secret_key_for_test" not in json.dumps(calls)
    calls.clear()
    box.default_factory(cli.JOBS["readings_ledger_refresh"], "cd" * 32)
    assert calls["network"] == {"deny_out": ["0.0.0.0/0"]}
    assert calls["timeout"] == 420


# ---------------------------------------------------------------------------
# The ledger refresh, end to end
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["sandbox", "local"])
def test_ledger_refresh_seals_exactly_the_changed_readings(tmp_path, monkeypatch, mode):
    monkeypatch.setenv(box.KEY_ENV, "e2b_secret_key_for_test")
    root = _tree(tmp_path)
    before = (root / LEDGER).read_bytes()
    factory = Factory()
    envelope = cli.refresh_ledger(root, mode == "sandbox", factory if mode == "sandbox" else None)

    entries = led.read_ledger(str(root / LEDGER))
    assert led.verify(entries)[0]
    assert (root / LEDGER).read_bytes().startswith(before)
    assert sorted(envelope["result"]["sealed_sources"]) == ["alpha", "beta"]
    assert {entry["source"]: entry["payload_sha256"] for entry in entries[1:]} == {
        "alpha": led.payload_digest({"value": 1}), "beta": led.payload_digest({"value": 2}),
    }
    assert envelope["schema"] == box.SCHEMA and envelope["job"] == "readings_ledger_refresh"
    assert envelope["executed_in"] == ("e2b-sandbox" if mode == "sandbox" else "local-subprocess")
    assert {item["path"] for item in envelope["result"]["files_in"]} == {
        "core/__init__.py", "core/sealed_ledger.py", "scripts/seal_readings.py", LEDGER,
        "readings/alpha-latest.json", "readings/beta-latest.json",
    }
    assert "e2b_secret_key_for_test" not in json.dumps(envelope)
    if mode == "sandbox":
        sandbox = factory.made[0]
        assert sandbox.killed and envelope["sandbox_id"] == "sbx-test-0001"
        assert sandbox.commands_run == [("python3 -s -m scripts.seal_readings", box.WORKDIR)]
    assert cli.refresh_ledger(root, mode == "sandbox", factory if mode == "sandbox" else None) is None


def _rewrite_history(folder: Path):
    ledger = folder / LEDGER
    ledger.unlink()
    led.append_seal(str(ledger), "alpha", {"value": 99})
    return types.SimpleNamespace(exit_code=0, stdout="", stderr="")


def _seal_other_bytes(folder: Path):
    led.append_seal(str(folder / LEDGER), "beta", {"value": "not what the host has"})
    return types.SimpleNamespace(exit_code=0, stdout="", stderr="")


def _break_chain(folder: Path):
    with open(folder / LEDGER, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"seq": 1, "ts": "x", "source": "beta", "payload_sha256": "0" * 64,
                                 "prev_hash": "0" * 64, "entry_hash": "0" * 64}) + "\n")
    return types.SimpleNamespace(exit_code=0, stdout="", stderr="")


def _seal_nothing(folder: Path):
    return types.SimpleNamespace(exit_code=0, stdout="", stderr="")


def _seal_one_of_two(folder: Path):
    led.append_seal(str(folder / LEDGER), "alpha", {"value": 1})
    return types.SimpleNamespace(exit_code=2, stdout="", stderr="beta could not be read")


@pytest.mark.parametrize(("script", "message"), [
    (_rewrite_history, "does not extend"),
    (_seal_other_bytes, "does not match the host"),
    (_break_chain, "does not verify"),
    (_seal_nothing, "did not seal alpha, beta"),
    (_seal_one_of_two, "did not seal beta"),
])
def test_a_returned_ledger_that_fails_a_check_is_refused_and_nothing_is_written(tmp_path, monkeypatch,
                                                                                 script, message):
    root = _tree(tmp_path)
    before = (root / LEDGER).read_bytes()
    factory = Factory(script=script)
    with pytest.raises(box.SandboxError, match=message):
        cli.refresh_ledger(root, True, factory)
    assert (root / LEDGER).read_bytes() == before
    assert factory.made[0].killed


def _add_entry(folder: Path, source, digest, *, ts=None, **extra):
    """Append an entry whose hash is right for whatever it says, so the chain still verifies."""
    ledger = folder / LEDGER
    last = led.read_ledger(str(ledger))[-1]
    seq, ts = last["seq"] + 1, ts or datetime.now(timezone.utc).isoformat()
    entry = {"seq": seq, "ts": ts, "source": source, "payload_sha256": digest, "prev_hash": last["entry_hash"],
             "entry_hash": led._entry_hash(seq, ts, source, digest, last["entry_hash"]), **extra}
    with open(ledger, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")
    assert led.verify(led.read_ledger(str(ledger)))[0]


ALPHA, BETA = led.payload_digest({"value": 1}), led.payload_digest({"value": 2})


@pytest.mark.parametrize(("added", "message"), [
    ([("alpha", ALPHA, {}), ("beta", BETA, {}), ("gamma", None, {})], "'gamma', which was not uploaded"),
    ([("alpha", ALPHA, {}), ("beta", BETA, {}), ("gamma", "0" * 64, {})], "'gamma', which was not uploaded"),
    ([("alpha", ALPHA, {}), ("beta", BETA, {}), (["gamma"], None, {})], "which was not uploaded"),
    ([("alpha", ALPHA, {}), ("beta", BETA, {}), ("beta", BETA, {})], "sealed beta more than once"),
    ([("alpha", ALPHA, {}), ("beta", None, {})], "'beta' has a malformed digest"),
    ([("alpha", ALPHA, {}), ("beta", BETA.upper(), {})], "'beta' has a malformed digest"),
    ([("alpha", ALPHA, {}), ("beta", BETA, {"note": "not covered by the hash"})], "more than its seals"),
    ([("alpha", ALPHA, {}), ("beta", BETA, {"ts": "yesterday"})], "'beta' is timed outside the run"),
    ([("alpha", ALPHA, {}), ("beta", BETA, {"ts": "2026-12-23T00:00:00"})], "'beta' is timed outside the run"),
])
def test_a_ledger_that_verifies_is_still_refused_unless_it_adds_one_plain_seal_per_reading(tmp_path, added, message):
    root = _tree(tmp_path)
    before = (root / LEDGER).read_bytes()

    def script(folder: Path):
        for source, digest, more in added:
            _add_entry(folder, source, digest, **more)
        return types.SimpleNamespace(exit_code=0, stdout="", stderr="")

    with pytest.raises(box.SandboxError, match=message):
        cli.refresh_ledger(root, True, Factory(script=script))
    assert (root / LEDGER).read_bytes() == before


@pytest.mark.parametrize("digest", ["A" * 64, "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "\n", "", None, 7])
def test_a_malformed_digest_is_refused_whatever_the_caller_expects(tmp_path, digest):
    root = _tree(tmp_path)
    before = (root / LEDGER).read_bytes()
    _add_entry(root, "alpha", digest)
    data = (root / LEDGER).read_bytes()
    (root / LEDGER).write_bytes(before)
    now = datetime.now(timezone.utc).isoformat()
    outcome = box.RunOutcome({"started_utc": now, "finished_utc": now}, {LEDGER: data})
    with pytest.raises(box.SandboxError, match="malformed digest"):
        box.accept_ledger(root, LEDGER, outcome, local_bytes=before, uploaded_digests={"alpha": digest})
    assert (root / LEDGER).read_bytes() == before


def test_a_local_ledger_that_moved_during_the_run_is_not_overwritten(tmp_path):
    root = _tree(tmp_path)

    def concurrent_writer(folder: Path):
        led.append_seal(str(root / LEDGER), "gamma", {"value": 3})
        return _execute(folder, "python3 -s -m scripts.seal_readings")

    with pytest.raises(box.SandboxError, match="changed during the run"):
        cli.refresh_ledger(root, True, Factory(script=concurrent_writer))
    assert [entry["source"] for entry in led.read_ledger(str(root / LEDGER))] == ["alpha", "gamma"]


def _sealed_tree(tmp_path: Path) -> Path:
    """The same checkout once every reading has been sealed, so nothing is left to do."""
    root = _tree(tmp_path)
    cli.refresh_ledger(root, False)
    assert cli.refresh_ledger(root, False) is None
    return root


def test_a_broken_local_chain_fails_even_when_no_reading_changed(tmp_path):
    root = _sealed_tree(tmp_path)
    lines = (root / LEDGER).read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["payload_sha256"] = "0" * 64  # an old seal, so every newest seal still matches its reading
    (root / LEDGER).write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n", encoding="utf-8")
    code, out, err = _main(["--job", "readings_ledger_refresh", "--root", str(root)])
    assert (code, out) == (1, "")
    assert "does not verify" in err and "matches its newest seal" not in err


def test_a_reading_that_cannot_be_read_is_named_not_skipped(tmp_path):
    root = _sealed_tree(tmp_path)
    (root / "readings/gamma-latest.json").write_text('{"value": ', encoding="utf-8")
    code, out, err = _main(["--job", "readings_ledger_refresh", "--root", str(root)])
    assert (code, out) == (0, "")
    assert "gamma" in err and "every reading matches" not in err
    (root / "readings/alpha-latest.json").write_text(json.dumps({"value": 5}), encoding="utf-8")
    envelope = cli.refresh_ledger(root, True, Factory())
    assert envelope["result"]["sealed_sources"] == ["alpha"]
    assert envelope["result"]["unreadable_sources"] == ["gamma"]


# ---------------------------------------------------------------------------
# Collector outputs
# ---------------------------------------------------------------------------


def _collector_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    job = cli.JOBS["censored_planet"]
    for rel in job.inputs:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, root / rel)
    (root / "readings").mkdir()
    (root / "readings/censored-planet-history.jsonl").write_text('{"n_events": 1}\n', encoding="utf-8")
    return root


def _writes(**files):
    def script(folder: Path):
        for rel, text in files.items():
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_text(text, encoding="utf-8")
        return types.SimpleNamespace(exit_code=0, stdout="ok", stderr="")
    return script


LATEST = "readings/censored-planet-latest.json"
HISTORY = "readings/censored-planet-history.jsonl"


def test_collector_outputs_are_received_checked_and_written(tmp_path):
    root = _collector_tree(tmp_path)
    factory = Factory(script=_writes(**{LATEST: '{"n_events": 2}', HISTORY: '{"n_events": 1}\n{"n_events": 2}\n'}))
    [envelope] = cli.run("censored_planet", root, sandbox=True, seal=False, factory=factory)

    assert json.loads((root / LATEST).read_text()) == {"n_events": 2}
    assert (root / HISTORY).read_text().count("\n") == 2
    assert sorted(envelope["result"]["written"]) == [HISTORY, LATEST]
    assert envelope["hosts"] == ["data.censoredplanet.org"]
    assert envelope["result"]["missing_outputs"] == []
    assert len(envelope["code_sha256"]) == 64
    sandbox = factory.made[0]
    assert sandbox.killed
    assert sorted(path[len(box.WORKDIR) + 1:] for path in sandbox.written) == sorted(
        [*cli.JOBS["censored_planet"].inputs, HISTORY])


def test_a_collector_that_abstains_is_not_reported_as_having_written(tmp_path):
    """Both collectors exit 0 and write nothing when the source gives them nothing, for example when it is blocked."""
    root = _collector_tree(tmp_path)
    (root / LATEST).write_text('{"n_events": 1}', encoding="utf-8")
    before = {rel: (root / rel).read_bytes() for rel in (LATEST, HISTORY)}
    code, out, err = _main(["--job", "censored_planet", "--sandbox", "--root", str(root)], factory=Factory(script=_writes()))
    assert code == 0
    assert json.loads(out)["result"]["written"] == []
    assert "no output changed" in err
    assert {rel: (root / rel).read_bytes() for rel in before} == before


def test_a_local_reading_that_moved_during_the_run_is_not_overwritten(tmp_path):
    root = _collector_tree(tmp_path)
    (root / LATEST).write_text('{"n_events": 1}', encoding="utf-8")

    def concurrent_writer(folder: Path):
        (root / LATEST).write_text('{"n_events": 3}', encoding="utf-8")
        return _writes(**{LATEST: '{"n_events": 2}'})(folder)

    with pytest.raises(box.SandboxError, match="changed on this machine during the run"):
        cli.run("censored_planet", root, sandbox=True, seal=False, factory=Factory(script=concurrent_writer))
    assert json.loads((root / LATEST).read_text()) == {"n_events": 3}


def test_a_sandbox_that_is_gone_is_not_a_job_that_wrote_nothing(tmp_path):
    class SandboxNotFoundException(Exception):
        """Named like the SDK's exception for a sandbox that no longer exists."""

    root = _collector_tree(tmp_path)
    factory = Factory(script=_writes(**{LATEST: "{}"}))

    def vanished(job, digest):
        sandbox = factory(job, digest)
        sandbox.files.read = lambda path, format="text": (_ for _ in ()).throw(SandboxNotFoundException(path))
        return sandbox

    with pytest.raises(SandboxNotFoundException):
        cli.run("censored_planet", root, sandbox=True, seal=False, factory=vanished)
    assert factory.made[0].killed


def test_an_envelope_says_when_nothing_limited_the_hosts(tmp_path):
    root = _tree(tmp_path)
    local = cli.refresh_ledger(root, False)["limitations"]
    assert "without a sandbox" in local
    (root / "readings/alpha-latest.json").write_text(json.dumps({"value": 7}), encoding="utf-8")
    boxed = cli.refresh_ledger(root, True, Factory())["limitations"]
    assert "without a sandbox" not in boxed
    for text in (local, boxed):
        assert "not signed" in text and "proves" not in text


@pytest.mark.parametrize(("files", "message"), [
    ({LATEST: "[1, 2]"}, "not a JSON object"),
    ({LATEST: "{not json"}, "not valid JSON"),
    ({LATEST: "{}", HISTORY: '{"rewritten": true}\n'}, "does not extend"),
])
def test_bad_collector_outputs_are_refused_before_anything_is_written(tmp_path, files, message):
    root = _collector_tree(tmp_path)
    before = (root / HISTORY).read_bytes()
    with pytest.raises(box.SandboxError, match=message):
        cli.run("censored_planet", root, sandbox=True, seal=False, factory=Factory(script=_writes(**files)))
    assert not (root / LATEST).exists()
    assert (root / HISTORY).read_bytes() == before


def test_an_undeclared_or_tampered_output_is_refused(tmp_path):
    root = _collector_tree(tmp_path)
    job = cli.JOBS["censored_planet"]
    outcome = box.run_in_sandbox(job, root, sandbox_factory=Factory(script=_writes(**{LATEST: "{}"})))
    outcome.outputs["readings/other-latest.json"] = b"{}"
    with pytest.raises(box.SandboxError, match="undeclared output"):
        box.accept_outputs(job, root, outcome)
    del outcome.outputs["readings/other-latest.json"]
    outcome.outputs[LATEST] = b'{"changed": true}'
    with pytest.raises(box.SandboxError, match="does not match its receipt"):
        box.accept_outputs(job, root, outcome)


def test_a_failed_command_is_a_failure_and_the_sandbox_is_still_killed(tmp_path):
    root = _collector_tree(tmp_path)
    factory = Factory(fail_with=FakeCommandExit(1, "", "Traceback: boom"))
    with pytest.raises(box.SandboxError, match="exited with code 1"):
        cli.run("censored_planet", root, sandbox=True, seal=False, factory=factory)
    assert factory.made[0].killed
    factory = Factory(fail_with=RuntimeError("connection lost"))
    with pytest.raises(RuntimeError):
        box.run_in_sandbox(cli.JOBS["censored_planet"], root, sandbox_factory=factory)
    assert factory.made[0].killed


def test_sandbox_runs_need_a_key_and_never_upload_it(tmp_path, monkeypatch):
    root = _collector_tree(tmp_path)
    monkeypatch.delenv(box.KEY_ENV, raising=False)
    with pytest.raises(box.SandboxError, match=box.KEY_ENV):
        box.run_in_sandbox(cli.JOBS["censored_planet"], root)
    monkeypatch.setenv(box.KEY_ENV, "e2b_secret_key_for_test")
    factory = Factory(script=_writes(**{LATEST: "{}"}))
    outcome = box.run_in_sandbox(cli.JOBS["censored_planet"], root, sandbox_factory=factory)
    sandbox = factory.made[0]
    assert sandbox.uploads and all(b"e2b_secret_key_for_test" not in data for data in sandbox.uploads.values())
    assert all("e2b_secret_key_for_test" not in command for command, _ in sandbox.commands_run)
    assert "e2b_secret_key_for_test" not in json.dumps(outcome.envelope)


# ---------------------------------------------------------------------------
# The command line: off by default, honest fallback
# ---------------------------------------------------------------------------


def _main(argv, factory=None):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv, factory=factory)
    return code, out.getvalue(), err.getvalue()


def test_sandbox_without_a_key_falls_back_to_a_labelled_local_run(tmp_path, monkeypatch):
    monkeypatch.delenv(box.KEY_ENV, raising=False)
    monkeypatch.delenv(box.ENABLE_ENV, raising=False)
    root = _tree(tmp_path)
    code, out, err = _main(["--job", "readings_ledger_refresh", "--sandbox", "--root", str(root)])
    assert code == 0, err
    assert "running locally, without sandbox isolation" in err
    assert json.loads(out)["executed_in"] == "local-subprocess"


def test_the_sandbox_is_off_unless_asked_for(monkeypatch):
    monkeypatch.delenv(box.ENABLE_ENV, raising=False)
    assert not box.enabled()
    monkeypatch.setenv(box.ENABLE_ENV, "1")
    assert box.enabled()


def test_dry_run_lists_files_hosts_and_command_without_running(tmp_path):
    root = _collector_tree(tmp_path)
    code, out, _ = _main(["--job", "censored_planet", "--dry-run", "--root", str(root)])
    plan = json.loads(out)
    assert code == 0
    assert plan["argv"] == ["python3", "-s", "-m", "scripts.censored_planet_pull"]
    assert plan["egress"] == ["data.censoredplanet.org"]
    assert plan["sandbox_seconds_at_most"] == cli.JOBS["censored_planet"].timeout + box.STARTUP_ALLOWANCE
    assert not (root / LATEST).exists()


def test_receipts_are_written_and_usage_errors_exit_two(tmp_path):
    root = _tree(tmp_path)
    receipts = tmp_path / "receipts"
    code, _, err = _main(["--job", "readings_ledger_refresh", "--sandbox", "--receipt-dir", str(receipts),
                          "--root", str(root)], factory=Factory())
    assert code == 0, err
    [receipt] = receipts.glob("readings_ledger_refresh-*.json")
    assert json.loads(receipt.read_text())["executed_in"] == "e2b-sandbox"
    assert _main(["--job", "no_such_job"])[0] == 2
    assert _main([])[0] == 2
    code, out, _ = _main(["--list"])
    assert code == 0 and "censored_planet" in out and "readings_ledger_refresh" in out
