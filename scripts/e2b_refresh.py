#!/usr/bin/env python3
"""Run the readings-ledger refresh or a network-heavy collector in an E2B sandbox.

Off by default. Without ``--sandbox`` (or ``PALIMPSEST_E2B=1``) every job runs
in a local subprocess, exactly as before but inside a private copy of its
declared inputs. With ``--sandbox`` and ``E2B_API_KEY`` set, the job runs in a
fresh E2B sandbox that can reach only the job's declared hosts; the sandbox is
killed on every path. Without a key the run falls back to the local
subprocess and says so on stderr.

Every run prints one envelope (schema ``palimpsest.e2b-run.v1``): the job, a
SHA-256 over the exact files and command, the hosts, where it ran, both
clocks, and a receipt for every file in and out. Outputs are written to the
working tree only after core.e2b_sandbox has checked them; a returned ledger
must verify, extend the local ledger, and seal exactly the host's bytes. The
local ledger is verified first on every refresh, also when nothing changed.

One command starts at most two sandboxes (the collector and, with --seal, the
ledger refresh). --dry-run prints how long each may live.

Usage
-----
    python -m scripts.e2b_refresh --list
    python -m scripts.e2b_refresh --job censored_planet --dry-run
    python -m scripts.e2b_refresh --job censored_planet --sandbox --seal
    python -m scripts.e2b_refresh --job readings_ledger_refresh --sandbox

Exit codes: 0 done, which includes a collector that abstained and changed
nothing (stderr says so); 1 the job failed, its outputs were refused or the
local ledger does not verify; 2 usage.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import e2b_sandbox as box  # noqa: E402
from core import sealed_ledger as led  # noqa: E402

LEDGER = "readings/readings-ledger.jsonl"
_FETCH = ("core/__init__.py", "core/safe_fetch.py", "collectors/__init__.py")

# Hosts are the endpoints the collector itself pins; tests hold the two in step.
JOBS: dict[str, box.RefreshJob] = {
    job.name: job
    for job in (
        box.RefreshJob(
            name="readings_ledger_refresh",
            module="scripts.seal_readings",
            inputs=("core/__init__.py", "core/sealed_ledger.py", "scripts/seal_readings.py", LEDGER),
            outputs=(LEDGER,),
            ok_exit_codes=(0, 2),
            timeout=300,
            description="Seal the readings whose bytes changed since their newest seal. No network.",
        ),
        box.RefreshJob(
            name="censored_planet",
            module="scripts.censored_planet_pull",
            hosts=("data.censoredplanet.org",),
            inputs=(*_FETCH, "collectors/censored_planet.py", "scripts/censored_planet_pull.py"),
            optional_inputs=("readings/censored-planet-latest.json", "readings/censored-planet-history.jsonl"),
            outputs=("readings/censored-planet-latest.json", "readings/censored-planet-history.jsonl"),
            timeout=900,
            description="Censored Planet CN interference, events and series (responses up to 16 MiB each).",
        ),
        box.RefreshJob(
            name="ooni_gfw",
            module="scripts.ooni_gfw_pull",
            hosts=("api.ooni.io",),
            inputs=(*_FETCH, "collectors/ooni_aggregation.py", "collectors/ooni_gfw.py", "scripts/ooni_gfw_pull.py"),
            optional_inputs=("readings/ooni-gfw-latest.json", "readings/ooni-gfw-history.jsonl"),
            outputs=("readings/ooni-gfw-latest.json", "readings/ooni-gfw-history.jsonl"),
            timeout=900,
            description="OONI aggregation API reading for China's Great Firewall.",
        ),
    )
}


def _seal_readings_module():
    from scripts import seal_readings

    return seal_readings


def drifted_readings(root: Path) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """source -> (repository-relative path, digest) for readings whose bytes
    differ from their newest seal, read from the host's own tree, and the
    sources whose file cannot be read."""
    seal = _seal_readings_module()
    readings = root / "readings"
    newest: dict[str, str] = {}
    ledger_path = root / LEDGER
    for entry in led.read_ledger(str(ledger_path)) if ledger_path.exists() else []:
        newest[entry.get("source")] = entry.get("payload_sha256")
    found: dict[str, tuple[str, str]] = {}
    for path in sorted(readings.glob("*-latest.json")):
        if path.name in seal._NOT_A_READING:
            continue
        found[path.name[: -len("-latest.json")]] = path
    for base, source in seal._SPECIAL.items():
        if (readings / base).exists():
            found[source] = readings / base
    out: dict[str, tuple[str, str]] = {}
    unreadable = []
    for source, path in sorted(found.items()):
        try:
            digest = led.payload_digest(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            unreadable.append(source)
            continue
        if newest.get(source) != digest:
            out[source] = (str(path.relative_to(root)), digest)
    return out, unreadable


def _run(job: box.RefreshJob, root: Path, sandbox: bool, extra: tuple[str, ...], factory=None) -> box.RunOutcome:
    if sandbox:
        return box.run_in_sandbox(job, root, extra_inputs=extra, sandbox_factory=factory)
    return box.run_local(job, root, extra_inputs=extra)


def refresh_ledger(root: Path, sandbox: bool, factory=None) -> dict | None:
    """Seal changed readings in the chosen runner; accept only a checked ledger."""
    job = JOBS["readings_ledger_refresh"]
    ledger_path = root / LEDGER
    # As in scripts.seal_readings, a broken chain fails even when there is nothing to seal.
    ok, problems = led.verify(led.read_ledger(str(ledger_path)) if ledger_path.exists() else [])
    if not ok:
        raise box.SandboxError(f"{LEDGER} does not verify, so nothing was sealed: " + "; ".join(problems[:3]))
    drift, unreadable = drifted_readings(root)
    if unreadable:
        print(f"cannot be read, so not sealed: {', '.join(unreadable)}", file=sys.stderr)
    if not drift:
        return None
    local = ledger_path.read_bytes() if ledger_path.exists() else b""
    outcome = _run(job, root, sandbox, tuple(path for path, _ in drift.values()), factory)
    if outcome.log and outcome.envelope["result"]["exit_code"] != 0:
        print(outcome.log, file=sys.stderr)
    box.check_exit(job, outcome)
    new = box.accept_ledger(root, LEDGER, outcome, local_bytes=local,
                            uploaded_digests={source: digest for source, (_, digest) in drift.items()})
    outcome.envelope["result"]["sealed_sources"] = [entry["source"] for entry in new]
    outcome.envelope["result"]["unreadable_sources"] = unreadable
    return outcome.envelope


def run(name: str, root: Path, *, sandbox: bool, seal: bool, factory=None) -> list[dict]:
    if name == "readings_ledger_refresh":
        envelope = refresh_ledger(root, sandbox, factory)
        return [envelope] if envelope else []
    job = JOBS[name]
    outcome = _run(job, root, sandbox, (), factory)
    if outcome.log:
        print(outcome.log, file=sys.stderr)
    written = box.accept_outputs(job, root, outcome)
    outcome.envelope["result"]["written"] = written
    if not written:
        print(f"{name}: no output changed; the collector abstained or found nothing new", file=sys.stderr)
    envelopes = [outcome.envelope]
    if seal:
        sealed = refresh_ledger(root, sandbox, factory)
        if sealed:
            envelopes.append(sealed)
    return envelopes


def plan(name: str, root: Path) -> dict:
    job = JOBS[name]
    extra = tuple(path for path, _ in drifted_readings(root)[0].values()) if name == "readings_ledger_refresh" else ()
    files = box.collect_inputs(job, root, extra)
    return {
        "job": job.name,
        "description": job.description,
        "argv": job.argv,
        "hosts": list(job.hosts),
        "egress": job.egress,
        "sandbox_seconds_at_most": job.timeout + box.STARTUP_ALLOWANCE,
        "code_sha256": box.code_sha256(job, files),
        "files_in": [{"path": rel, "bytes": len(data)} for rel, data in files.items()],
        "outputs": list(job.outputs),
    }


def main(argv: list[str] | None = None, *, factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--job", choices=sorted(JOBS))
    parser.add_argument("--list", action="store_true", help="list the jobs and exit")
    parser.add_argument("--sandbox", action="store_true",
                        help=f"run in E2B (needs {box.KEY_ENV}); also on when {box.ENABLE_ENV}=1")
    parser.add_argument("--seal", action="store_true", help="refresh the readings ledger after a collector")
    parser.add_argument("--dry-run", action="store_true", help="print the files, hosts and command; run nothing")
    parser.add_argument("--receipt-dir", type=Path, help="also write each envelope to this directory")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    root = args.root.resolve()
    if args.list:
        for job in JOBS.values():
            print(f"{job.name:26} hosts={','.join(job.hosts) or 'none'}  {job.description}")
        return 0
    if not args.job:
        print("choose a job with --job (see --list)", file=sys.stderr)
        return 2
    if args.dry_run:
        print(json.dumps(plan(args.job, root), indent=1))
        return 0
    sandbox = args.sandbox or box.enabled()
    if sandbox and factory is None and not box.has_key():
        print(f"{box.KEY_ENV} is not set: running locally, without sandbox isolation", file=sys.stderr)
        sandbox = False
    try:
        envelopes = run(args.job, root, sandbox=sandbox, seal=args.seal, factory=factory)
    except (box.SandboxError, led.LedgerFormatError, OSError) as exc:
        print(f"{args.job}: {exc}", file=sys.stderr)
        return 1
    if not envelopes:
        print("nothing to seal: every readable reading matches its newest seal", file=sys.stderr)
    for envelope in envelopes:
        text = json.dumps(envelope, indent=1, sort_keys=False)
        print(text)
        if args.receipt_dir:
            args.receipt_dir.mkdir(parents=True, exist_ok=True)
            stamp = envelope["started_utc"].replace(":", "").replace("+0000", "Z")
            (args.receipt_dir / f"{envelope['job']}-{stamp}.json").write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
