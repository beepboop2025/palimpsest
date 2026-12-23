"""Compare private UCDP reacquisition with the reviewed annual aggregates offline.

The rights page also lists datasets Palimpsest does not use, so its bytes change
when one of those gains a file. A changed page is refused unless the caller names
an earlier approved page: then everything on the page except the entries of unused
datasets must still be identical, byte for byte, to that approved page.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

from collectors import ucdp_bulk as bulk
from core.ucdp_aggregate import (
    UCDPAggregateError,
    canonical_json_bytes,
    sha256_bytes,
    validate_public_bytes,
)
from scripts.ucdp_bulk_pull import (
    DEFAULT_REGISTRY,
    DEFAULT_REVIEW_LOCK,
    MAX_DERIVED_BYTES,
    ROOT,
    _offline_evidence,
    _read_bounded,
)


LOCK_PATH = "config/ucdp_acquisition_lock.json"
GIT_EXECUTABLE = "/usr/bin/git"
GIT_ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "LC_ALL": "C",
    "PATH": "/usr/bin:/bin",
}
GIT_TIMEOUT_SECONDS = 60
# The Download Center's own anchors for the three datasets the aggregate reads.
REVIEWED_ENTRIES = ("armedconflict", "actor", "orgviocy")
# Elements whose content a browser does not read as ordinary markup. Inside an
# entry they could hide where it ends, so an entry that holds one is refused.
_OPAQUE = frozenset(
    "iframe listing noembed noframes noscript plaintext script select style template textarea title xmp".split()
)


class _DatasetEntries(HTMLParser):
    """Exact source positions of each dataset entry's own element on the page."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.lines = [0, *(match.end() for match in re.finditer("\n", text))]
        self.depth = 0
        self.opened: tuple[int, int, list[str | None]] | None = None
        self.entries: list[tuple[int, int, str]] = []
        self.feed(text)
        self.close()
        if self.opened:
            raise bulk.UCDPBulkError("a rights page entry is never closed")

    def _position(self) -> int:
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        self.depth += tag == "div"
        if "dataset-entry" in classes:
            if tag != "div" or self.opened:
                raise bulk.UCDPBulkError("rights page entries are not in the reviewed form")
            self.opened = (self._position(), self.depth, [])
        elif self.opened and tag == "section":
            raise bulk.UCDPBulkError("a rights page entry is never closed")
        elif self.opened and tag in _OPAQUE:
            raise bulk.UCDPBulkError("rights page entries are not in the reviewed form")
        elif self.opened and "dataset-heading" in classes:
            self.opened[2].append(attributes.get("id"))

    def handle_endtag(self, tag: str) -> None:
        if self.opened and tag == "section":
            raise bulk.UCDPBulkError("a rights page entry is never closed")
        if tag != "div":
            return
        if self.opened and self.depth == self.opened[1]:
            start, _, anchors = self.opened
            if len(anchors) != 1 or not anchors[0]:
                raise bulk.UCDPBulkError("rights page entries have no single, unique anchor")
            self.entries.append((start, self.text.index(">", self._position()) + 1, anchors[0]))
            self.opened = None
        self.depth -= 1


def _split_page(page: bytes) -> tuple[list[str], dict[str, str]]:
    """The page's text around the unused datasets' entries, and those entries by anchor.

    Only an unused entry's own element is left out. Every other byte stays in the
    compared text, including anything that follows an entry in its section.
    """
    try:
        text = page.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise bulk.UCDPBulkError("rights page is not UTF-8") from exc
    entries = _DatasetEntries(text).entries
    anchors = [anchor for _, _, anchor in entries]
    if len(set(anchors)) != len(anchors):
        raise bulk.UCDPBulkError("rights page entries have no single, unique anchor")
    if [anchor for anchor in anchors if anchor in REVIEWED_ENTRIES] != list(REVIEWED_ENTRIES):
        raise bulk.UCDPBulkError("rights page does not list the three reviewed datasets once each")
    kept, unused, position = [], {}, 0
    for start, end, anchor in entries:
        if anchor not in REVIEWED_ENTRIES:
            unused[anchor] = text[start:end]
            kept.append(text[position:start])
            position = end
    return [*kept, text[position:]], unused


def _approved_page_digest(commit: str) -> str:
    """The rights page an approved lock bound at this commit, read from Git and never from the caller."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise bulk.UCDPBulkError("name the approving commit by its full 40 character hash")
    try:
        found = subprocess.run(
            [GIT_EXECUTABLE, "--no-replace-objects", "show", f"{commit}:{LOCK_PATH}"],
            capture_output=True,
            check=False,
            cwd=ROOT,
            env=GIT_ENVIRONMENT,
            stdin=subprocess.DEVNULL,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise bulk.UCDPBulkError("the approving commit could not be read from Git") from exc
    if found.returncode:
        raise bulk.UCDPBulkError("the approving commit holds no acquisition lock")
    lock = json.loads(found.stdout)
    if lock.get("status") != "approved" or not lock.get("rights_decision"):
        raise bulk.UCDPBulkError("the lock at that commit was not approved")
    return lock["rights_decision"]["rights_page_snapshot_sha256"]


def _page_change(current: bytes, approved: bytes, commit: str) -> dict:
    """What differs from an approved page, or a refusal when anything we rely on does."""
    if sha256_bytes(approved) != _approved_page_digest(commit):
        raise bulk.UCDPBulkError("the earlier page is not the one approved at that commit")
    now, unused_now = _split_page(current)
    then, unused_then = _split_page(approved)
    if now != then or list(unused_now) != list(unused_then):
        raise bulk.UCDPBulkError(
            "rights terms, page text or a reviewed dataset entry changed and requires a new source assessment"
        )
    return {
        "approved_page_sha256": sha256_bytes(approved),
        "approved_in_commit": commit,
        "reviewed_entries_identical": list(REVIEWED_ENTRIES),
        "changed_unused_entries": {
            anchor: {
                name: sha256_bytes(entries[anchor].encode()) if anchor in entries else None
                for name, entries in (("approved_sha256", unused_then), ("current_sha256", unused_now))
            }
            for anchor in sorted(unused_now.keys() | unused_then.keys())
            if unused_now.get(anchor) != unused_then.get(anchor)
        },
        "rest_of_page_identical": True,
    }


def _compare_rows(current, previous, identity_fields, previous_digest):
    old_digest = sha256_bytes(canonical_json_bytes(previous))
    if previous_digest != old_digest or len(current) != len(previous):
        raise bulk.UCDPBulkError("reviewed aggregate digest or row count differs")
    fresh = [row.to_dict() for row in current]
    for original, candidate in zip(previous, fresh, strict=True):
        if original.keys() != candidate.keys() or any(
            original[key] != candidate[key] for key in original.keys() - identity_fields
        ):
            raise bulk.UCDPBulkError(
                "annual observations differ from the reviewed aggregate"
            )
    return sha256_bytes(canonical_json_bytes(fresh))


def compare(directory: Path, approved_page: bytes | None = None, approved_in: str | None = None) -> dict:
    registry = bulk.load_registry(DEFAULT_REGISTRY)
    lock = bulk.load_review_lock(DEFAULT_REVIEW_LOCK)
    decision = lock.rights_decision
    expected = lock.expected_public_aggregate
    if decision is None or expected is None:
        raise bulk.UCDPBulkError("comparison requires an existing approved baseline")
    old_bytes = _read_bounded(
        ROOT / "readings/ucdp-aggregate-latest.json",
        maximum_bytes=MAX_DERIVED_BYTES,
        label="reviewed aggregate",
    )
    old = validate_public_bytes(old_bytes, schema_path=bulk.DEFAULT_PUBLIC_SCHEMA)
    if (
        old["review_lock_sha256"] != lock.raw_sha256
        or old["registry_sha256"] != registry.raw_sha256
    ):
        raise bulk.UCDPBulkError("public aggregate, registry and baseline lock differ")

    archives, receipts, snapshot, rights = _offline_evidence(registry, directory)
    page_change = None
    if (sha256_bytes(snapshot), len(snapshot), rights.rights_page_url) != (
        decision.rights_page_snapshot_sha256,
        decision.rights_page_snapshot_bytes,
        decision.rights_page_url,
    ):
        if approved_page is None or approved_in is None or rights.rights_page_url != decision.rights_page_url:
            raise bulk.UCDPBulkError(
                "rights snapshot changed and requires a new source assessment"
            )
        page_change = _page_change(snapshot, approved_page, approved_in)
    retrievals = [r.retrieved_at for r in receipts.values()]
    if max(retrievals) - min(retrievals) > timedelta(
        seconds=lock.policy.maximum_cross_input_retrieval_skew_seconds
    ):
        raise bulk.UCDPBulkError("acquisition clocks exceed the reviewed skew")
    if rights.observed_at < max(retrievals):
        raise bulk.UCDPBulkError("rights snapshot predates the final acquisition")
    rows = {}
    pins = []
    for previous in lock.inputs:
        key = previous.input_id
        receipt = receipts[key]
        member = bulk.extract_member(archives[key], registry.inputs[key])
        if (
            receipt.archive_sha256,
            receipt.archive_bytes,
            member.sha256,
            len(member.raw),
            bulk._transport_policy_sha256(receipt),
        ) != (
            previous.archive_sha256,
            previous.archive_bytes,
            previous.member_sha256,
            previous.member_bytes,
            previous.transport_policy_sha256,
        ):
            raise bulk.UCDPBulkError(f"{key} content or acquisition policy differs")
        rows[key] = bulk._csv_rows(member.raw, spec=registry.inputs[key])
        pins.append(
            {
                **previous.to_dict(),
                "receipt_sha256": sha256_bytes(canonical_json_bytes(receipt.to_dict())),
            }
        )

    ids, ids_digest = bulk._parse_actor_registry(rows["actor_registry"])
    if (len(ids), ids_digest) != (
        expected.actor_registry_id_count,
        expected.actor_registry_ids_sha256,
    ):
        raise bulk.UCDPBulkError("actor registry coverage differs")
    conflicts = bulk._parse_conflicts(
        rows["armed_conflict"],
        registry=registry,
        actor_ids=ids,
        armed_receipt=receipts["armed_conflict"],
        actor_receipt=receipts["actor_registry"],
    )
    countries = bulk._parse_country_years(
        rows["organized_country_year"],
        registry=registry,
        receipt=receipts["organized_country_year"],
    )
    conflict_digest = _compare_rows(
        conflicts,
        old["conflict_years"],
        {"record_id", "armed_conflict_acquisition_id", "actor_registry_acquisition_id"},
        expected.conflict_years_sha256,
    )
    country_digest = _compare_rows(
        countries,
        old["country_years"],
        {"record_id", "country_year_acquisition_id"},
        expected.country_years_sha256,
    )
    rights_metadata = rights.to_dict()
    return {
        "status": "comparison_only",
        "dataset_version": lock.dataset_version,
        "baseline_lock_sha256": lock.raw_sha256,
        "baseline_aggregate_sha256": sha256_bytes(old_bytes),
        "inputs": pins,
        "rights_snapshot": {
            "observed_at": rights_metadata["observed_at"],
            "rights_page_url": rights.rights_page_url,
            "snapshot_bytes": len(snapshot),
            "snapshot_sha256": rights.snapshot_sha256,
            "receipt_sha256": sha256_bytes(canonical_json_bytes(rights_metadata)),
            **({"page_change": page_change} if page_change else {}),
        },
        "retrieved_at": {k: v.to_dict()["retrieved_at"] for k, v in receipts.items()},
        "counts": {"conflict_years": len(conflicts), "country_years": len(countries)},
        "expected_public_aggregate": bulk.UCDPExpectedPublicAggregate(
            len(ids),
            ids_digest,
            conflict_digest,
            country_digest,
        ).to_dict(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input-dir",
        type=Path,
        required=True,
        help="canonical private acquisition directory",
    )
    parser.add_argument(
        "--approved-page",
        type=Path,
        help="an earlier approved rights page to compare a changed page with",
    )
    parser.add_argument(
        "--approved-in",
        help="the commit whose approved lock bound that earlier page",
    )
    args = parser.parse_args()
    if (args.approved_page is None) != (args.approved_in is None):
        parser.error("--approved-page and --approved-in go together")
    try:
        approved = (
            _read_bounded(args.approved_page, maximum_bytes=MAX_DERIVED_BYTES, label="approved rights page")
            if args.approved_page
            else None
        )
        report = compare(args.input_dir, approved, args.approved_in)
    except (OSError, UCDPAggregateError, bulk.UCDPBulkError) as exc:
        print(f"UCDP comparison failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
