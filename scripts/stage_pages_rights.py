#!/usr/bin/env python3
"""Fail closed when a Pages edition contains rights-denied China values.

The repository's Pages job publishes an exact ``git archive``.  Some legacy
China artifacts predate the source-policy registry and contain CFETS values or
derivatives even though the current policy denies value publication.  This
staging gate operates only on the temporary Pages tree: it replaces affected
same-path endpoints with explicit restricted metadata, writes one native
publication-status document, and then recursively proves that no denied value
shape remains in the public China surfaces.

This is deliberately not an Evidence Carrier.  A restricted status has no
observation payload, value clock, source hash, or authority claim to transport.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import csv
import gzip
import hashlib
import html
import io
import json
import os
import re
import tempfile
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from core import china_situation as china_situation_model
from core import instrument_analysis as instrument_analysis_model
from core import newswire as newswire_model
from core.china_econ_export import SourcePolicy, load_source_policy
from core.econ_ledger import MAX_LEDGER_BYTES
from scripts import share_cards, site_nav


ROOT = Path(__file__).resolve().parents[1]
POLICY_RELATIVE_PATH = Path("config/china_econ_source_policy.json")
BINARY_ALLOWLIST_RELATIVE_PATH = Path("config/pages_public_binary_allowlist.json")
SHARE_CARD_MANIFEST_RELATIVE_PATH = share_cards.MANIFEST_PATH
STATUS_RELATIVE_PATH = Path("readings/china-publication-rights-latest.json")
DATAPACKAGE_RELATIVE_PATH = Path("datapackage.json")
STATUS_SCHEMA = "palimpsest-restricted-publication.v1"
STATUS_SCHEMA_PATH = "protocol/restricted-publication-v1.schema.json"
FRESHNESS_ATTESTATION_RELATIVE_PATH = Path(
    "readings/publication-freshness-attestation-latest.json"
)
FRESHNESS_ATTESTATION_SCHEMA = "palimpsest.publication-freshness-attestation.v1"
FRESHNESS_ATTESTATION_SCHEMA_PATH = (
    "protocol/publication-freshness-attestation-v1.schema.json"
)
NEWSWIRE_RELATIVE_PATH = Path("readings/newswire-latest.json")
CHINA_SITUATION_RELATIVE_PATH = Path("readings/china-situation-latest.json")
NEWSWIRE_SCHEMA = "palimpsest-newswire.v1"
CHINA_SITUATION_SCHEMA = "palimpsest-china-situation.v1"
ENDPOINT_STATUS_SCHEMA = "palimpsest-restricted-publication-endpoint.v1"
ENDPOINT_STATUS_SCHEMA_PATH = "protocol/restricted-publication-endpoint-v1.schema.json"
RELEASE_RECEIPT_SCHEMA = "palimpsest.pages-rights-release-receipt.v3"
PUBLIC_TREE_PROOF_SCHEMA = "palimpsest.pages-rights-public-tree-proof.v1"
MAX_PUBLIC_FILE_BYTES = 64 * 1024 * 1024
# The host publication checkout carries the full private copy of the China econ
# observation ledger until this gate restricts it, so that one file keeps its
# writer's cap (core.econ_ledger.MAX_LEDGER_BYTES).  Every other staged file
# keeps the public cap.
CHINA_ECON_LEDGER_NAME = "china-econ-observations.jsonl"
MAX_DECODED_BYTES = 16 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 256
MAX_DECODE_DEPTH = 3
MAX_ENCODED_TOKENS = 4096
MAX_BASE64_CANDIDATE_STRINGS = 100_000
MAX_BASE64_TOKEN_DECODED_BYTES = 8 * 1024 * 1024
MAX_DELIMITED_FIELDS = 256
MAX_DELIMITED_HEADER_CHARS = 64 * 1024
MAX_QUARANTINED_PATHS = 50_000
PUBLICATION_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
CHINA_ANALYSIS_JSON_FEED_RELATIVE_PATH = Path("news/china/analysis/feed.json")
CHINA_ANALYSIS_RSS_FEED_RELATIVE_PATH = Path("news/china/analysis/feed.xml")
CHINA_ANALYSIS_AVAILABILITY_ID = (
    "palimpsest-news:china-censorship-analysis:availability"
)
CHINA_ANALYSIS_AVAILABILITY_KIND = "china_censorship_analysis_availability"
CHINA_ANALYSIS_AVAILABILITY_DISPOSITION = "rights-restricted-availability-v1"
CHINA_ANALYSIS_AVAILABILITY_TITLE = (
    "[Palimpsest availability] China censorship analysis: public finding unavailable"
)
CHINA_ANALYSIS_AVAILABILITY_DESCRIPTION = (
    "Availability updates for Palimpsest's China censorship analysis. No current "
    "cross-instrument finding is published while required public values are "
    "restricted."
)
CHINA_ANALYSIS_AVAILABILITY_SUMMARY = (
    "No current cross-instrument finding is published because the active source "
    "policy does not allow the required public values."
)
CHINA_ANALYSIS_AVAILABILITY_MEANING = (
    "This is not a zero, normal, safe, unchanged, or directional reading. Publisher "
    "source reports remain available separately and are not treated as Palimpsest "
    "measurements."
)
CHINA_ANALYSIS_AVAILABILITY_RSS_DESCRIPTION = (
    "Palimpsest availability notice. "
    + CHINA_ANALYSIS_AVAILABILITY_SUMMARY
    + " "
    + CHINA_ANALYSIS_AVAILABILITY_MEANING
    + " Evidence: "
    + "https://palimpsest.info/readings/china-publication-rights-latest.json"
)

# These endpoints either carry CFETS values directly, derive a signal from
# them, or advertise a value API that the current policy does not permit.
# Automatic recursive detection below catches additional generated surfaces.
# The four derived-signal histories are listed by path. Their rows carry
# data-darkness results keyed as "data_darkness" (forecast scores, flag states,
# coverage verdicts) or folded into the merged board e-value, which the
# hyphenated instrument detection cannot see.
ALWAYS_RESTRICT = frozenset(
    {
        "china-economy-api/index.html",
        "china/generated-manifest.json",
        "china/index.html",
        "china/money-markets/index.html",
        "china/sources/index.html",
        "readings/board-alarm-history.jsonl",
        "readings/board-alarm-latest.json",
        "readings/china-econ-forecast-latest.json",
        "readings/china-econ-history.jsonl",
        "readings/china-econ-latest.json",
        "readings/china-econ-observations-latest.json",
        "readings/china-econ-observations.jsonl",
        "readings/china-economic-pulse-latest.json",
        "readings/china-index-latest.json",
        "readings/china-situation-latest.json",
        "readings/coverage-guard-history.jsonl",
        "readings/coverage-guard-latest.json",
        "readings/cross-layer-latest.json",
        "readings/cny-fix-gap-history.jsonl",
        "readings/cny-fix-gap-latest.json",
        "readings/editorial-readiness-latest.json",
        "readings/event-flags-history.jsonl",
        "readings/event-flags-latest.json",
        "readings/forecast-ledger-history.jsonl",
        "readings/forecast-ledger-latest.json",
        "readings/catalog.json",
        "readings/investigations-latest.json",
        "readings/newswire-latest.json",
        "readings/osint-china-latest.json",
        "readings/index.html",
    }
)

FRESHNESS_ATTESTATION_LIMITATIONS = (
    "Metadata only; quarantined source artifacts are not republished here.",
    "No source values, observations, or per-record identifiers are included.",
    "This attestation conveys no observation or publication authority.",
    "Unavailable or restricted evidence is not a directional signal.",
)

DIRECT_VALUE_KEYS = frozenset(
    {
        "fdr001",
        "fdr007",
        "fdr014",
        "fr001",
        "fr007",
        "fr014",
        "shibor_on",
        "shibor_1w",
        "shibor_2w",
        "shibor_1m",
        "shibor_3m",
        "shibor_6m",
        "shibor_9m",
        "shibor_1y",
        "usdcny_parity",
    }
)
VALUE_FIELDS = frozenset(
    {
        "value",
        "previous_value",
        "current_value",
        "origin_value",
        "point",
        "lower",
        "upper",
        "gap",
        "gap_pct",
        "darkness_index",
        "days_since",
        "days_past_promise",
        "staleness_ratio",
        "score",
        "signal",
        "composite",
        "direction",
    }
)
# Canonical closure of public signals whose values may transitively depend on a
# rights-denied China value family.  Every public representation is bound to
# this identity table so a no-value notice for one signal cannot be relabelled
# as another signal merely by changing a tag, route, or RSS field.
DERIVED_AVAILABILITY_IDENTITIES: dict[str, dict[str, Any]] = {
    "board-alarm": {
        "label": "Board alarm",
        "slug": "board-alarm",
        "filename": "board-alarm-latest.json",
        "section": "command",
        "section_title": "The Board",
        "order": 1,
        "type": "analysis",
        "priority": "lead",
        "related_signal_ids": ["event-flags", "coverage-guard", "vantage-fusion"],
    },
    "event-flags": {
        "label": "Event flags",
        "slug": "event-flags",
        "filename": "event-flags-latest.json",
        "section": "command",
        "section_title": "The Board",
        "order": 2,
        "type": "methodology",
        "priority": "high",
        "related_signal_ids": ["board-alarm", "forecast-ledger", "coverage-guard"],
    },
    "coverage-guard": {
        "label": "Coverage guard",
        "slug": "coverage-guard",
        "filename": "coverage-guard-latest.json",
        "section": "command",
        "section_title": "The Board",
        "order": 3,
        "type": "methodology",
        "priority": "high",
        "related_signal_ids": ["board-alarm", "event-flags", "ddti"],
    },
    "forecast-ledger": {
        "label": "Forecast ledger",
        "slug": "forecast-ledger",
        "filename": "forecast-ledger-latest.json",
        "section": "command",
        "section_title": "The Board",
        "order": 4,
        "type": "methodology",
        "priority": "standard",
        "related_signal_ids": ["event-flags", "cross-layer"],
    },
    "cross-layer": {
        "label": "Cross-layer comparison",
        "slug": "cross-layer-lead-lag",
        "filename": "cross-layer-latest.json",
        "section": "command",
        "section_title": "The Board",
        "order": 5,
        "type": "methodology",
        "priority": "background",
        "related_signal_ids": ["forecast-ledger", "board-alarm"],
    },
    "china-econ": {
        "label": "China money-market benchmarks",
        "slug": "china-money-market-benchmarks",
        "filename": "china-econ-latest.json",
        "section": "economy",
        "section_title": "Economic Undertext",
        "order": 1,
        "type": "measurement",
        "priority": "standard",
        "related_signal_ids": [
            "cny-fix-gap",
            "stock-connect",
            "data-darkness",
            "believability",
        ],
    },
    "cny-fix-gap": {
        "label": "Yuan-fix comparison",
        "slug": "cny-fix-gap",
        "filename": "cny-fix-gap-latest.json",
        "section": "economy",
        "section_title": "Economic Undertext",
        "order": 2,
        "type": "measurement",
        "priority": "high",
        "related_signal_ids": ["china-econ", "stock-connect", "data-darkness"],
    },
    "data-darkness": {
        "label": "Official-data availability",
        "slug": "official-data-darkness",
        "filename": "data-darkness-latest.json",
        "section": "economy",
        "section_title": "Economic Undertext",
        "order": 4,
        "type": "analysis",
        "priority": "high",
        "related_signal_ids": ["china-econ", "cny-fix-gap", "believability"],
    },
}
DERIVED_INSTRUMENTS = frozenset(DERIVED_AVAILABILITY_IDENTITIES)
SIGNAL_ID_FIELDS = frozenset({"signal_id", "signal_ids"})
LINEAGE_FIELDS = frozenset(
    {
        "source_id",
        "source_ids",
        "source",
        "sources",
        "independence_group",
        "independence_groups",
        "upstream_group",
        "upstream_groups",
        "upstream_source",
        "upstream_sources",
    }
)
SAFE_RESTRICTED_METADATA_NUMBER_FIELDS = frozenset(
    {
        "allowed_records",
        "bytes",
        "input_records",
        "published_records",
        "quarantined_artifacts",
        "restricted_records",
    }
)
NUMERIC_TEXT = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
HTML_LINEAGE = re.compile(
    r"(?:cfets_benchmarks|\bcfets\b|cn[.-]cfets|chinamoney|shibor|"
    r"\bfdr(?:001|007|014)\b|\bfr(?:001|007|014)\b|usdcny[_ -]parity)",
    re.IGNORECASE,
)
HTML_VALUE_SHAPE = re.compile(
    r"(?:class=[\"'][^\"']*(?:cn-num|metric-card__value)[^\"']*[\"']|"
    r"[\"'](?:value|current_value|usdcny_parity)[\"']\s*:)",
    re.IGNORECASE,
)
HTML_NEWSROOM_METRIC_CLASS = re.compile(
    r"class=[\"'][^\"']*(?:nw-card__metric|nw-metric-block|"
    r"nw-metric-card__value)[^\"']*[\"']",
    re.IGNORECASE,
)
HTML_NEWSROOM_AVAILABILITY_CLASS = re.compile(
    r"class=[\"'][^\"']*nw-card__availability[^\"']*[\"']",
    re.IGNORECASE,
)
HTML_NEWSROOM_CARD_CLASS = re.compile(
    r"class=[\"'](?:[^\"']*\s)?nw-card(?:\s[^\"']*)?[\"']",
    re.IGNORECASE,
)
HTML_NEWSROOM_AVAILABILITY_MARKER = re.compile(
    r"data-claim-type\s*=\s*[\"']availability[\"']",
    re.IGNORECASE,
)
HTML_NEWSROOM_AVAILABILITY_KIND = re.compile(
    r"data-palimpsest-kind\s*=\s*[\"']instrument-avail(?:ability|abilty)[\"']",
    re.IGNORECASE,
)
HTML_NEWSROOM_AVAILABILITY_DISPOSITION = re.compile(
    r"data-publication-disposition\s*=\s*[\"']"
    r"rights-restricted-availability-v1[\"']",
    re.IGNORECASE,
)
HTML_NEWSROOM_SIGNAL = re.compile(
    r"data-signal-id\s*=\s*[\"'](?P<signal>[a-z0-9-]+)[\"']",
    re.IGNORECASE,
)
HTML_NEWSROOM_BLOCK = re.compile(
    r"<(?P<tag>article|section)\b[^>]*>.*?</(?P=tag)\s*>",
    re.IGNORECASE | re.DOTALL,
)
HTML_NEWSROOM_CARD = re.compile(
    r"<article\b[^>]*>.*?</article\s*>", re.IGNORECASE | re.DOTALL
)
RSS_ITEM = re.compile(r"<item\b[^>]*>.*?</item\s*>", re.IGNORECASE | re.DOTALL)
RSS_MEASUREMENT_MARKER = re.compile(
    r"(?:\[Palimpsest measurement\]|Item\s+type\s*:\s*Palimpsest\s+measurement)",
    re.IGNORECASE,
)
RSS_AVAILABILITY_MARKER = re.compile(
    r"(?:\[Palimpsest availability\]|Item\s+type\s*:\s*Palimpsest\s+availability)",
    re.IGNORECASE,
)
HTML_NEWSROOM_METRIC_BYTES = (
    b"nw-card__metric",
    b"nw-metric-block",
    b"nw-metric-card__value",
)
HTML_NEWSROOM_AVAILABILITY_BYTES = (
    b"nw-card__availability",
    b"data-claim-type",
    b"data-palimpsest-kind",
    b"data-publication-disposition",
    b"data-signal-id",
    b"public value unavailable",
)
RSS_REPRESENTATION_BYTES = (
    b"Palimpsest measurement",
    b"palimpsest measurement",
    b"Palimpsest availability",
    b"palimpsest availability",
    b"palimpsest:kind",
    b"palimpsest:signal",
    b"palimpsest:publicationdisposition",
    b"palimpsest:valuestate",
)
AVAILABILITY_REPRESENTATION_BYTES = (
    *HTML_NEWSROOM_AVAILABILITY_BYTES,
    b"palimpsest availability",
    b"instrument_availab",
    b"rights-restricted-",
    b"public_value_unavailab",
)
PUBLIC_RIGHTS_EVIDENCE_URL = (
    "https://palimpsest.info/readings/china-publication-rights-latest.json"
)
AVAILABILITY_VALUE_TEXT = re.compile(
    r"(?:cfets|chinamoney|fdr(?:001|007|014)|fr(?:001|007|014)|"
    r"shibor(?:_on|_(?:1w|2w|1m|3m|6m|9m|1y))?|usdcny(?:_parity)?)"
    r"[^\n<>]{0,64}?[+-]?\d",
    re.IGNORECASE,
)
PALIMPSEST_RSS_NAMESPACE = "https://palimpsest.info/ns/publication/1.0"
TEXT_DIRECT_VALUE_SHAPE = re.compile(
    r"[\"'](?:fdr001|fdr007|fdr014|fr001|fr007|fr014|"
    r"shibor_(?:on|1w|2w|1m|3m|6m|9m|1y)|usdcny_parity)[\"']\s*"
    r"(?::|=)\s*[\"']?[+-]?(?:\d+(?:\.\d*)?|\.\d+)",
    re.IGNORECASE,
)
TEXT_DENIED_MAPPING_VALUE = re.compile(
    r"[\"'](?:cfets_benchmarks|chinamoney)[\"']\s*:\s*"
    r"[\"']?[+-]?(?:\d+(?:\.\d*)?|\.\d+)",
    re.IGNORECASE,
)
DELIMITED_LINEAGE_FIELDS = frozenset(
    {
        "field",
        "instrument_id",
        "series_id",
        *LINEAGE_FIELDS,
    }
)
BASE64_VALUE = rb"([A-Za-z0-9+/_-]{24,}={0,2})"
BASE64_DATA_URI = re.compile(rb";base64," + BASE64_VALUE, re.IGNORECASE)
BASE64_FIELD = re.compile(
    rb"[\"'](?:base64|encoded|payload)[\"']\s*[:=]\s*[\"']" + BASE64_VALUE,
    re.IGNORECASE,
)
BASE64_QUOTED = re.compile(rb"[\"']" + BASE64_VALUE + rb"[\"']")
BASE64_WHOLE = re.compile(rb"^\s*" + BASE64_VALUE + rb"\s*$")
SCANNED_SUFFIXES = frozenset(
    {
        ".cfg",
        ".csv",
        ".html",
        ".ini",
        ".js",
        ".json",
        ".jsonl",
        ".md",
        ".mjs",
        ".py",
        ".toml",
        ".tsv",
        ".txt",
        ".xml",
        ".yaml",
        ".yml",
    }
)
DIRECT_KEY_BYTES = re.compile(
    b"|".join(re.escape(key.encode("ascii")) for key in sorted(DIRECT_VALUE_KEYS)),
    re.IGNORECASE,
)
VALUE_FIELD_BYTES = re.compile(
    b"|".join(re.escape(key.encode("ascii")) for key in sorted(VALUE_FIELDS)),
    re.IGNORECASE,
)
DELIMITED_LINEAGE_BYTES = re.compile(
    b"|".join(
        re.escape(key.encode("ascii")) for key in sorted(DELIMITED_LINEAGE_FIELDS)
    ),
    re.IGNORECASE,
)
DERIVED_INSTRUMENT_TOKEN = re.compile(
    r"(?<![a-z0-9_-])(?:"
    + "|".join(re.escape(key) for key in sorted(DERIVED_INSTRUMENTS))
    + r")(?![a-z0-9_-])",
    re.IGNORECASE,
)
DERIVED_INSTRUMENT_BYTES = re.compile(
    rb"(?<![a-z0-9_-])(?:"
    + b"|".join(re.escape(key.encode("ascii")) for key in sorted(DERIVED_INSTRUMENTS))
    + rb")(?![a-z0-9_-])",
    re.IGNORECASE,
)
DERIVED_PUBLIC_ROUTE = re.compile(
    r"/(?:"
    r"news/(?:board-alarm|event-flags|coverage-guard|forecast-ledger|"
    r"cross-layer-lead-lag|china-money-market-benchmarks|cny-fix-gap|"
    r"official-data-darkness)/"
    r"|readings/(?:board-alarm|event-flags|coverage-guard|forecast-ledger|"
    r"cross-layer|china-econ|cny-fix-gap|data-darkness)-latest\.json"
    r")",
    re.IGNORECASE,
)
ENCODED_SHAPE_BYTES = re.compile(
    rb";base64,|base64|encoded|payload|%(?:[0-9a-f]{2})|"
    rb"&#(?:x[0-9a-f]+|[0-9]+);",
    re.IGNORECASE,
)
_UNSET = object()


class PagesRightsError(ValueError):
    """The staged Pages tree cannot be proven free of denied values."""


_RIGHTS_SCAN_CONTEXT: tuple[
    Path,
    frozenset[str],
    frozenset[str],
    re.Pattern[bytes],
    Mapping[str, tuple[str, int]],
    Mapping[str, bytes],
    frozenset[str],
] | None = None


def _initialize_rights_scan_worker(
    root_text: str,
    denied_source_ids: frozenset[str],
    allowed_source_ids: frozenset[str],
    lineage_pattern: re.Pattern[bytes],
    binary_allowlist: Mapping[str, tuple[str, int]],
    generated_share_cards: Mapping[str, bytes],
    invalid_analysis_feeds: frozenset[str],
) -> None:
    global _RIGHTS_SCAN_CONTEXT
    _RIGHTS_SCAN_CONTEXT = (
        Path(root_text).resolve(strict=True),
        denied_source_ids,
        allowed_source_ids,
        lineage_pattern,
        binary_allowlist,
        generated_share_cards,
        invalid_analysis_feeds,
    )


def _canonical_json(value: Mapping[str, Any], *, jsonl: bool = False) -> bytes:
    if jsonl:
        return (
            json.dumps(
                value,
                allow_nan=False,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
    return (
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")


def _atomic_write(path: Path, payload: bytes, *, durable: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            if durable:
                os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _within_root(root: Path, path: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def _scan_cap(path: Path) -> int:
    """Return the byte cap for one staged file."""

    if path.name == CHINA_ECON_LEDGER_NAME and path.parent.name == "readings":
        return MAX_LEDGER_BYTES
    return MAX_PUBLIC_FILE_BYTES


def _read_bounded(path: Path) -> bytes:
    if path.is_symlink():
        raise PagesRightsError(f"refusing symbolic link in staged Pages tree: {path}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise PagesRightsError(f"cannot inspect staged file {path}: {exc}") from exc
    if size > _scan_cap(path):
        raise PagesRightsError(
            f"staged public file exceeds scan cap: {path} ({size} bytes)"
        )
    try:
        return path.read_bytes()
    except OSError as exc:
        raise PagesRightsError(f"cannot read staged file {path}: {exc}") from exc


def _load_binary_allowlist(root: Path) -> dict[str, tuple[str, int]]:
    path = root / BINARY_ALLOWLIST_RELATIVE_PATH
    if not path.is_file() or not _within_root(root, path):
        return {}
    raw = _read_bounded(path)
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PagesRightsError("public binary allowlist is invalid JSON") from exc
    if raw != _canonical_json(document):
        raise PagesRightsError("public binary allowlist is not canonical JSON")
    if not isinstance(document, dict) or set(document) != {"schema_version", "files"}:
        raise PagesRightsError("public binary allowlist has an invalid shape")
    if document["schema_version"] != "palimpsest.pages-public-binary-allowlist.v1":
        raise PagesRightsError("public binary allowlist has an unsupported schema")
    rows = document["files"]
    if not isinstance(rows, list) or rows != sorted(
        rows, key=lambda row: row.get("path", "")
    ):
        raise PagesRightsError("public binary allowlist is not path-sorted")
    allowed: dict[str, tuple[str, int]] = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"bytes", "path", "sha256"}:
            raise PagesRightsError("public binary allowlist row has an invalid shape")
        relative = row["path"]
        digest = row["sha256"]
        size = row["bytes"]
        if (
            not isinstance(relative, str)
            or not relative
            or Path(relative).is_absolute()
            or ".." in Path(relative).parts
            or relative in allowed
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or type(size) is not int
            or size <= 0
        ):
            raise PagesRightsError("public binary allowlist row identity is invalid")
        allowed[relative] = (digest, size)
    return allowed


# OpenTimestamps proofs of the anchors roots file. scripts/anchor_roots.py
# publishes them on purpose so anyone can run `ots verify` against Bitcoin
# rather than trusting Palimpsest. They are binary, so the gate accepts one
# only at its exact path, only as a strict whole-file OpenTimestamps proof whose
# pending attestations name one of the listed calendars, only when its file
# digest is the SHA-256 of the roots text staged beside it (which this gate
# scans as public text like any other file), and only when the proof bytes
# carry no denied lineage marker or value key at all. Every other shape stays
# an opaque artifact and is refused.
ANCHOR_PROOF_RELATIVE_PATTERN = re.compile(
    r"readings/anchors/roots-[0-9]{8}T[0-9]{6}Z\.txt\.ots"
)
_OTS_HEADER = (
    b"\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94"
    + b"\x01"  # major version 1
    + b"\x08"  # the stamped file is identified by its SHA-256
)
_OTS_MAX_PROOF_BYTES = 16 * 1024
_OTS_MAX_ARGUMENT_BYTES = 1024
_OTS_MAX_DEPTH = 256
_OTS_MAX_NODES = 2048
_OTS_MAX_ATTESTATIONS = 16
_OTS_UNARY_OPS = frozenset({0x02, 0x03, 0x08, 0x67})  # SHA-1, RIPEMD-160, SHA-256, KECCAK-256
_OTS_ARGUMENT_OPS = frozenset({0xF0, 0xF1})  # append, prepend
_OTS_PENDING_TAG = bytes.fromhex("83dfe30d2ef90c8e")
_OTS_BITCOIN_TAG = bytes.fromhex("0588960d73d71901")
# The calendars the standard client's pools hand pending proofs to. A new
# calendar is a reviewed change to this list, never an inference.
_OTS_CALENDAR_URIS = frozenset(
    {
        b"https://alice.btc.calendar.opentimestamps.org",
        b"https://bob.btc.calendar.opentimestamps.org",
        b"https://finney.calendar.eternitywall.com",
        b"https://btc.calendar.catallaxy.com",
    }
)


class _OtsProofError(ValueError):
    """The bytes are not a well-formed OpenTimestamps proof."""


class _OtsReader:
    def __init__(self, raw: bytes, offset: int = 0) -> None:
        self.raw = raw
        self.offset = offset
        self.nodes = 0
        self.attestations = 0

    def take(self, size: int) -> bytes:
        end = self.offset + size
        if end > len(self.raw):
            raise _OtsProofError("truncated proof")
        chunk = self.raw[self.offset:end]
        self.offset = end
        return chunk

    def byte(self) -> int:
        return self.take(1)[0]

    def varuint(self) -> int:
        value = 0
        for shift in range(0, 64, 7):
            current = self.byte()
            value |= (current & 0x7F) << shift
            if not current & 0x80:
                return value
        raise _OtsProofError("varuint is too long")

    def varbytes(self, limit: int) -> bytes:
        size = self.varuint()
        if size > limit:
            raise _OtsProofError("length exceeds its bound")
        return self.take(size)

    def finished(self) -> bool:
        return self.offset == len(self.raw)


def _parse_ots_attestation(reader: _OtsReader) -> None:
    reader.attestations += 1
    if reader.attestations > _OTS_MAX_ATTESTATIONS:
        raise _OtsProofError("proof has too many attestations")
    tag = reader.take(8)
    payload = _OtsReader(reader.varbytes(1024))
    if tag == _OTS_PENDING_TAG:
        if payload.varbytes(1000) not in _OTS_CALENDAR_URIS:
            raise _OtsProofError("pending attestation names an unlisted calendar")
    elif tag == _OTS_BITCOIN_TAG:
        payload.varuint()
    else:
        raise _OtsProofError("unsupported attestation")
    if not payload.finished():
        raise _OtsProofError("attestation payload has trailing bytes")


def _parse_ots_timestamp(reader: _OtsReader, depth: int) -> None:
    if depth > _OTS_MAX_DEPTH:
        raise _OtsProofError("proof is nested too deeply")

    def branch(tag: int) -> None:
        reader.nodes += 1
        if reader.nodes > _OTS_MAX_NODES:
            raise _OtsProofError("proof has too many nodes")
        if tag == 0x00:
            _parse_ots_attestation(reader)
        elif tag in _OTS_UNARY_OPS:
            _parse_ots_timestamp(reader, depth + 1)
        elif tag in _OTS_ARGUMENT_OPS:
            if not reader.varbytes(_OTS_MAX_ARGUMENT_BYTES):
                raise _OtsProofError("operation argument is empty")
            _parse_ots_timestamp(reader, depth + 1)
        else:
            raise _OtsProofError("unsupported operation")

    tag = reader.byte()
    while tag == 0xFF:
        branch(reader.byte())
        tag = reader.byte()
    branch(tag)


# Value-field tokens of five bytes or more. A proof is mostly random hash
# bytes, where a three-byte token such as "gap" turns up by chance about once
# in two thousand proofs and would block publication for no reason.
_ANCHOR_PROOF_VALUE_FIELD_BYTES = re.compile(
    b"|".join(
        re.escape(key.encode("ascii")) for key in sorted(VALUE_FIELDS) if len(key) >= 5
    ),
    re.IGNORECASE,
)


def _anchor_proof_carries_denied_marker(
    raw: bytes, lineage_pattern: re.Pattern[bytes]
) -> bool:
    """A proof is hashes, nonces and calendar URIs: any one marker refuses it.

    This is stricter than the generic binary rule, which needs a lineage
    marker and a value key together.
    """

    lowered = raw.lower().replace(b"\x00", b"")
    return (
        lineage_pattern.search(lowered) is not None
        or DIRECT_KEY_BYTES.search(lowered) is not None
        or _ANCHOR_PROOF_VALUE_FIELD_BYTES.search(lowered) is not None
        or DERIVED_INSTRUMENT_BYTES.search(lowered) is not None
    )


def _is_anchor_timestamp_proof(
    root: Path, path: Path, raw: bytes, *, lineage_pattern: re.Pattern[bytes]
) -> bool:
    """Accept a published OpenTimestamps proof of the staged anchors roots text."""

    relative = path.relative_to(root).as_posix()
    if ANCHOR_PROOF_RELATIVE_PATTERN.fullmatch(relative) is None:
        return False
    if len(raw) > _OTS_MAX_PROOF_BYTES or not raw.startswith(_OTS_HEADER):
        return False
    if _anchor_proof_carries_denied_marker(raw, lineage_pattern):
        return False
    sibling = path.with_suffix("")
    if sibling.is_symlink() or not sibling.is_file() or not _within_root(root, sibling):
        return False
    start = len(_OTS_HEADER)
    if raw[start:start + 32] != hashlib.sha256(_read_bounded(sibling)).digest():
        return False
    reader = _OtsReader(raw, start + 32)
    try:
        _parse_ots_timestamp(reader, 0)
    except (_OtsProofError, RecursionError):
        return False
    return reader.finished()


def _is_reviewed_binary(
    root: Path,
    path: Path,
    raw: bytes,
    *,
    allowed: Mapping[str, tuple[str, int]],
) -> bool:
    relative = path.relative_to(root).as_posix()
    expected = allowed.get(relative)
    return expected == (hashlib.sha256(raw).hexdigest(), len(raw))


def _share_card_target_path(root: Path, spec: Mapping[str, Any]) -> Path:
    """Map one validated public card target to an in-root semantic scan path."""

    target = urlsplit(spec["target_url"])
    if (
        target.scheme != "https"
        or target.netloc != "palimpsest.info"
        or not target.path.startswith("/")
    ):
        raise PagesRightsError("generated share card has an invalid public target")
    decoded = unquote(target.path)
    relative = Path(decoded.removeprefix("/"))
    if not relative.parts or decoded.endswith("/"):
        relative /= "index.html"
    path = root / relative
    if not _within_root(root, path):
        raise PagesRightsError("generated share card target escaped the staged root")
    return path


def _load_generated_share_cards(
    root: Path,
    *,
    denied_source_ids: frozenset[str],
    allowed_source_ids: frozenset[str],
    lineage_pattern: re.Pattern[bytes],
) -> dict[str, bytes]:
    """Reproduce and rights-check each dynamic card as one semantic unit."""

    manifest_path = root / SHARE_CARD_MANIFEST_RELATIVE_PATH
    if not manifest_path.is_file() or not _within_root(root, manifest_path):
        return {}
    raw = _read_bounded(manifest_path)
    try:
        rows = share_cards.parse_manifest(raw, workers=4)
    except share_cards.ShareCardError as exc:
        raise PagesRightsError(f"invalid generated share-card manifest: {exc}") from exc
    generated: dict[str, bytes] = {}
    for row, card in rows:
        relative = row["path"]
        target_path = _share_card_target_path(root, card.spec)
        if _contains_denied_payload(
            root,
            target_path,
            _canonical_json(card.spec),
            denied_source_ids=denied_source_ids,
            allowed_source_ids=allowed_source_ids,
            lineage_pattern=lineage_pattern,
        ):
            raise PagesRightsError(
                "generated share card contains a denied value: " + relative
            )
        path = root / relative
        if not path.is_file() or not _within_root(root, path):
            raise PagesRightsError(
                f"generated share-card manifest names a missing file: {relative}"
            )
        card_raw = _read_bounded(path)
        if card_raw != card.png:
            raise PagesRightsError(
                f"generated share card does not reproduce from its spec: {relative}"
            )
        generated[relative] = card.png
    return generated


def _is_generated_share_card(
    root: Path,
    path: Path,
    raw: bytes,
    *,
    generated: Mapping[str, bytes],
) -> bool:
    relative = path.relative_to(root).as_posix()
    return generated.get(relative) == raw


def _public_candidates(root: Path) -> list[Path]:
    """Return every regular artifact published by the exact Pages archive.

    The Pages job archives the whole repository, so a curated directory list is
    not a safe publication boundary.  Test fixtures, revision history, and new
    nested surfaces are publicly addressable too and must pass the same gate.
    """

    candidates: set[Path] = set()
    for path in root.rglob("*"):
        if path.is_file():
            if not _within_root(root, path):
                raise PagesRightsError(f"public scan escaped staged root: {path}")
            candidates.add(path)
    return sorted(candidates, key=lambda path: path.relative_to(root).as_posix())


def _strict_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON value: {value}")


def _strict_json_loads(value: str) -> Any:
    return json.loads(
        value,
        object_pairs_hook=_strict_json_object,
        parse_constant=_reject_json_constant,
    )


def _json_documents(path: Path, raw: bytes) -> list[Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PagesRightsError(f"non-UTF-8 public artifact: {path}") from exc
    try:
        if path.suffix.lower() == ".jsonl":
            return [
                _strict_json_loads(line) for line in text.splitlines() if line.strip()
            ]
        return [_strict_json_loads(text)]
    except (ValueError, RecursionError) as exc:
        raise PagesRightsError(f"invalid public JSON artifact {path}: {exc}") from exc


def _datapackage_resources(
    root: Path,
) -> tuple[Path, dict[str, Any], list[dict[str, Any]]] | None:
    """Load local Frictionless-style resources from the staged package."""

    package_path = root / DATAPACKAGE_RELATIVE_PATH
    if not package_path.exists():
        return None
    if not package_path.is_file() or not _within_root(root, package_path):
        raise PagesRightsError("staged datapackage is not a regular in-root file")
    documents = _json_documents(package_path, _read_bounded(package_path))
    if len(documents) != 1 or not isinstance(documents[0], dict):
        raise PagesRightsError("staged datapackage must contain one JSON object")
    document = documents[0]
    resources = document.get("resources")
    if not isinstance(resources, list):
        raise PagesRightsError("staged datapackage resources must be a list")
    seen: set[str] = set()
    for resource in resources:
        if not isinstance(resource, dict):
            raise PagesRightsError("staged datapackage resource is not an object")
        relative = resource.get("path")
        if (
            not isinstance(relative, str)
            or not relative
            or Path(relative).is_absolute()
            or ".." in Path(relative).parts
            or relative in seen
        ):
            raise PagesRightsError("staged datapackage resource path is invalid")
        seen.add(relative)
        target = root / relative
        if not _within_root(root, target):
            raise PagesRightsError(
                f"staged datapackage resource escaped root: {relative}"
            )
        if target.resolve(strict=False) == package_path.resolve(strict=False):
            raise PagesRightsError("staged datapackage cannot inventory itself")
        if target.exists() and not target.is_file():
            raise PagesRightsError(
                f"staged datapackage resource is not a regular file: {relative}"
            )
    return package_path, document, resources


def _datapackage_bytes(document: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(document, allow_nan=False, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")


def _reconcile_datapackage_sizes(root: Path) -> None:
    """Bind every existing resource to its final post-quarantine byte size."""

    loaded = _datapackage_resources(root)
    if loaded is None:
        return
    package_path, document, resources = loaded
    for resource in resources:
        target = root / resource["path"]
        if target.is_file():
            resource["bytes"] = len(_read_bounded(target))
    _atomic_write(package_path, _datapackage_bytes(document), durable=False)


def _verify_datapackage_sizes(root: Path) -> None:
    loaded = _datapackage_resources(root)
    if loaded is None:
        return
    _package_path, _document, resources = loaded
    for resource in resources:
        target = root / resource["path"]
        if not target.is_file():
            continue
        expected = resource.get("bytes")
        actual = len(_read_bounded(target))
        if type(expected) is not int or expected != actual:
            raise PagesRightsError(
                "staged datapackage resource byte size drifted: " + resource["path"]
            )


def _is_number(value: Any) -> bool:
    return type(value) in {int, float}


def _is_value_scalar(value: Any) -> bool:
    return _is_number(value) or (
        isinstance(value, str) and NUMERIC_TEXT.fullmatch(value.strip()) is not None
    )


def _normalize_evaluated_at(evaluated_at: datetime | None) -> datetime:
    if evaluated_at is None:
        raise PagesRightsError("rights evaluation clock must be explicit")
    value = evaluated_at
    if value.tzinfo is None or value.utcoffset() is None:
        raise PagesRightsError("rights evaluation clock must be timezone-aware")
    normalized = value.astimezone(UTC)
    if normalized.microsecond:
        raise PagesRightsError("rights evaluation clock must use whole UTC seconds")
    return normalized


def _clock_text(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_clock(value: Any, *, path: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise PagesRightsError(f"{path} must be an explicit UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
    except ValueError as exc:
        raise PagesRightsError(f"{path} is not a valid timestamp") from exc
    return _normalize_evaluated_at(parsed)


def _canonical_artifact_bytes(value: Mapping[str, Any]) -> bytes:
    """Return the compact canonical bytes used by publication lineage hashes."""

    return (
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _validate_pre_quarantine_source_contract(
    relative_path: Path,
    document: Mapping[str, Any],
) -> None:
    try:
        if relative_path == NEWSWIRE_RELATIVE_PATH:
            newswire_model.validate_newswire_document(document)
        elif relative_path == CHINA_SITUATION_RELATIVE_PATH:
            china_situation_model.validate_china_situation(document)
        else:  # pragma: no cover - every caller is an explicit freshness input
            raise PagesRightsError(
                "unsupported pre-quarantine freshness input: "
                + relative_path.as_posix()
            )
    except (
        newswire_model.NewswireError,
        china_situation_model.ChinaSituationError,
    ) as exc:
        raise PagesRightsError(
            "pre-quarantine freshness input fails its source contract: "
            + relative_path.as_posix()
        ) from exc


def _load_pre_quarantine_artifact(
    root: Path,
    relative_path: Path,
    *,
    expected_schema: str,
) -> tuple[dict[str, str], dict[str, Any]]:
    path = root / relative_path
    if not path.is_file() or not _within_root(root, path):
        raise PagesRightsError(
            "staged Pages tree lacks pre-quarantine freshness input: "
            + relative_path.as_posix()
        )
    documents = _json_documents(path, _read_bounded(path))
    if len(documents) != 1 or not isinstance(documents[0], dict):
        raise PagesRightsError(
            "pre-quarantine freshness input must be one JSON object: "
            + relative_path.as_posix()
        )
    document = documents[0]
    if document.get("schema_version") != expected_schema:
        raise PagesRightsError(
            "pre-quarantine freshness input has an unsupported schema: "
            + relative_path.as_posix()
        )
    _validate_pre_quarantine_source_contract(relative_path, document)
    generated_at = _parse_clock(
        document.get("generated_at"),
        path=f"{relative_path.as_posix()}.generated_at",
    )
    generated_text = _clock_text(generated_at)
    if document.get("generated_at") != generated_text:
        raise PagesRightsError(
            "pre-quarantine freshness input clock is not canonical: "
            + relative_path.as_posix()
        )
    canonical = _canonical_artifact_bytes(document)
    return (
        {
            "path": relative_path.as_posix(),
            "schema_version": expected_schema,
            "generated_at": generated_text,
            "canonical_sha256": hashlib.sha256(canonical).hexdigest(),
        },
        document,
    )


def _capture_pre_quarantine_freshness(root: Path) -> dict[str, dict[str, Any]]:
    newswire, _newswire_document = _load_pre_quarantine_artifact(
        root,
        NEWSWIRE_RELATIVE_PATH,
        expected_schema=NEWSWIRE_SCHEMA,
    )
    situation, situation_document = _load_pre_quarantine_artifact(
        root,
        CHINA_SITUATION_RELATIVE_PATH,
        expected_schema=CHINA_SITUATION_SCHEMA,
    )
    inputs = situation_document.get("inputs")
    if not isinstance(inputs, dict):
        raise PagesRightsError(
            "pre-quarantine China situation lacks its newswire input identity"
        )
    if (
        inputs.get("newswire_generated_at") != newswire["generated_at"]
        or inputs.get("newswire_sha256") != newswire["canonical_sha256"]
    ):
        raise PagesRightsError(
            "pre-quarantine China situation does not bind the exact newswire input"
        )
    situation["inputs"] = {
        "newswire_generated_at": newswire["generated_at"],
        "newswire_canonical_sha256": newswire["canonical_sha256"],
    }
    return {"newswire": newswire, "china_situation": situation}


def _validated_attested_artifacts(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict) or set(value) != {
        "newswire",
        "china_situation",
    }:
        raise PagesRightsError("publication-freshness artifacts have an invalid shape")
    expected = {
        "newswire": (NEWSWIRE_RELATIVE_PATH.as_posix(), NEWSWIRE_SCHEMA),
        "china_situation": (
            CHINA_SITUATION_RELATIVE_PATH.as_posix(),
            CHINA_SITUATION_SCHEMA,
        ),
    }
    validated: dict[str, dict[str, Any]] = {}
    for name in ("newswire", "china_situation"):
        row = value.get(name)
        required = {"path", "schema_version", "generated_at", "canonical_sha256"}
        if name == "china_situation":
            required.add("inputs")
        if not isinstance(row, dict) or set(row) != required:
            raise PagesRightsError(
                f"publication-freshness {name} identity has an invalid shape"
            )
        expected_path, expected_schema = expected[name]
        generated = _parse_clock(
            row.get("generated_at"), path=f"artifacts.{name}.generated_at"
        )
        digest = row.get("canonical_sha256")
        if (
            row.get("path") != expected_path
            or row.get("schema_version") != expected_schema
            or row.get("generated_at") != _clock_text(generated)
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        ):
            raise PagesRightsError(f"publication-freshness {name} identity is invalid")
        validated[name] = dict(row)
    newswire = validated["newswire"]
    situation_inputs = validated["china_situation"].get("inputs")
    if not isinstance(situation_inputs, dict) or set(situation_inputs) != {
        "newswire_generated_at",
        "newswire_canonical_sha256",
    }:
        raise PagesRightsError(
            "publication-freshness China situation inputs have an invalid shape"
        )
    if situation_inputs != {
        "newswire_generated_at": newswire["generated_at"],
        "newswire_canonical_sha256": newswire["canonical_sha256"],
    }:
        raise PagesRightsError(
            "publication-freshness China situation input identity has drifted"
        )
    return validated


def build_publication_freshness_attestation(
    *,
    publication_sha: str,
    evaluated_at: datetime,
    artifacts: Mapping[str, Any],
    rights_status_sha256: str,
    rights_status_bytes: int,
) -> dict[str, Any]:
    """Build an aggregate-only identity for inputs removed by quarantine."""

    revision = _validated_publication_sha(publication_sha)
    clock = _normalize_evaluated_at(evaluated_at)
    snapshots = _validated_attested_artifacts(dict(artifacts))
    newswire_at = _parse_clock(
        snapshots["newswire"]["generated_at"],
        path="artifacts.newswire.generated_at",
    )
    situation_at = _parse_clock(
        snapshots["china_situation"]["generated_at"],
        path="artifacts.china_situation.generated_at",
    )
    if newswire_at > situation_at:
        raise PagesRightsError(
            "publication-freshness causal clock violation: newswire generated_at "
            "exceeds China situation generated_at"
        )
    if situation_at > clock:
        raise PagesRightsError(
            "publication-freshness causal clock violation: China situation "
            "generated_at exceeds the rights evaluation clock"
        )
    if (
        not isinstance(rights_status_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", rights_status_sha256) is None
        or type(rights_status_bytes) is not int
        or rights_status_bytes <= 0
    ):
        raise PagesRightsError("publication-freshness rights identity is invalid")
    return {
        "schema_version": FRESHNESS_ATTESTATION_SCHEMA,
        "publication_sha": revision,
        "attested_at": _clock_text(clock),
        "mode": "rights-suppressed",
        "publication_allowed": False,
        "artifacts": snapshots,
        "rights_status": {
            "path": STATUS_RELATIVE_PATH.as_posix(),
            "sha256": rights_status_sha256,
            "bytes": rights_status_bytes,
        },
        "limitations": list(FRESHNESS_ATTESTATION_LIMITATIONS),
    }


def _verify_publication_freshness_attestation(
    *,
    root: Path,
    publication_sha: str,
    evaluated_at: datetime,
    rights_status_raw: bytes,
) -> dict[str, Any]:
    path = root / FRESHNESS_ATTESTATION_RELATIVE_PATH
    if not path.is_file() or not _within_root(root, path):
        raise PagesRightsError(
            "staged Pages tree lacks publication-freshness attestation"
        )
    raw = _read_bounded(path)
    documents = _json_documents(path, raw)
    if len(documents) != 1 or not isinstance(documents[0], dict):
        raise PagesRightsError("publication-freshness attestation must be one object")
    attestation = documents[0]
    expected = build_publication_freshness_attestation(
        publication_sha=publication_sha,
        evaluated_at=evaluated_at,
        artifacts=attestation.get("artifacts", {}),
        rights_status_sha256=hashlib.sha256(rights_status_raw).hexdigest(),
        rights_status_bytes=len(rights_status_raw),
    )
    if attestation != expected or raw != _canonical_json(expected):
        raise PagesRightsError(
            "publication-freshness attestation is not the exact deterministic stub"
        )
    return attestation


def _validated_publication_sha(value: Any) -> str:
    if not isinstance(value, str) or PUBLICATION_SHA_RE.fullmatch(value) is None:
        raise PagesRightsError(
            "publication SHA must be 40 lowercase hexadecimal characters"
        )
    return value


def _effective_decision(decision: Any, *, evaluated_at: datetime) -> str:
    if decision is None:
        return "unknown"
    if evaluated_at < decision.reviewed_at_value:
        return "not_yet_effective"
    if evaluated_at >= decision.expires_at_value:
        return "expired"
    return "allow" if decision.values_allowed else "deny"


def _policy_scope_path(root: Path, path: Path) -> bool:
    relative = path.relative_to(root).as_posix()
    return (
        relative.startswith(("china/", "china-economy-api/", "news/economy/"))
        or relative.startswith("news/analysis/china-economic")
        or relative.startswith(
            (
                "readings/china",
                "readings/cny-",
                "readings/data-darkness",
                "readings/machine-investigations",
                "readings/osint-china",
                "readings/reading-analysis",
            )
        )
    )


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for child in value:
            if isinstance(child, str):
                yield child


def _is_derived_signal(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in DERIVED_INSTRUMENTS


def _mapping_signal_ids(value: Mapping[str, Any]) -> Iterable[str]:
    """Yield explicit signal identities without treating topic tags as lineage.

    JSON Feed tags are signal identity only for Palimpsest's own measurement
    items.  A publisher source report may legitimately carry an economic topic
    tag, and must not borrow the rights state of a Palimpsest instrument.
    """

    instrument_id = value.get("instrument_id")
    if isinstance(instrument_id, str):
        yield instrument_id
    for field in SIGNAL_ID_FIELDS:
        yield from _strings(value.get(field))
    metadata = value.get("_palimpsest")
    if (
        isinstance(metadata, Mapping)
        and metadata.get("kind")
        in {"instrument_measurement", "instrument_availability"}
    ):
        yield from _strings(value.get("tags"))


def _numeric_paths(value: Any, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    paths: set[tuple[str, ...]] = set()
    if _is_number(value):
        paths.add(prefix)
    elif isinstance(value, Mapping):
        for key, child in value.items():
            paths.update(_numeric_paths(child, (*prefix, str(key))))
    elif isinstance(value, list):
        for child in value:
            paths.update(_numeric_paths(child, (*prefix, "[]")))
    return paths


def _contract_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _contract_id(prefix: str, value: Any, length: int) -> str:
    return f"{prefix}-{hashlib.sha256(_contract_json_bytes(value)).hexdigest()[:length]}"


def _availability_claim(signal_id: str) -> str:
    identity = DERIVED_AVAILABILITY_IDENTITIES[signal_id]
    return (
        f"No current finding is published for {identity['label']} because public value "
        "publication is restricted by the active source policy."
    )


def _availability_metric() -> dict[str, Any]:
    return {
        "label": None,
        "value": None,
        "unit": None,
        "denominator": {"label": None, "value": None},
    }


def _valid_contract_clock(value: Any) -> bool:
    try:
        parsed = _parse_clock(value, path="availability contract clock")
    except PagesRightsError:
        return False
    return _clock_text(parsed) == value


def _expected_china_analysis_availability_json_feed(
    generated_at: str,
) -> dict[str, Any]:
    return {
        "version": "https://jsonfeed.org/version/1.1",
        "title": "Palimpsest China Censorship Analysis",
        "home_page_url": "https://palimpsest.info/news/china/analysis/",
        "feed_url": "https://palimpsest.info/news/china/analysis/feed.json",
        "description": CHINA_ANALYSIS_AVAILABILITY_DESCRIPTION,
        "items": [
            {
                "id": CHINA_ANALYSIS_AVAILABILITY_ID,
                "url": "https://palimpsest.info/news/china/analysis/",
                "title": CHINA_ANALYSIS_AVAILABILITY_TITLE,
                "summary": CHINA_ANALYSIS_AVAILABILITY_SUMMARY,
                "content_text": "\n\n".join(
                    [
                        "ITEM TYPE: PALIMPSEST AVAILABILITY",
                        "Availability: " + CHINA_ANALYSIS_AVAILABILITY_SUMMARY,
                        "What this means: " + CHINA_ANALYSIS_AVAILABILITY_MEANING,
                        "Evidence: " + PUBLIC_RIGHTS_EVIDENCE_URL,
                    ]
                ),
                "date_published": generated_at,
                "date_modified": generated_at,
                "authors": [
                    {
                        "name": "Palimpsest China Desk",
                        "url": "https://palimpsest.info/news/china/analysis/",
                    }
                ],
                "tags": [
                    "palimpsest-availability",
                    "China",
                    "censorship",
                    "rights-restricted",
                ],
                "attachments": [
                    {
                        "url": PUBLIC_RIGHTS_EVIDENCE_URL,
                        "mime_type": "application/json",
                        "title": "china-publication-rights-latest.json",
                    }
                ],
                "_palimpsest": {
                    "kind": CHINA_ANALYSIS_AVAILABILITY_KIND,
                    "publication_disposition": (
                        CHINA_ANALYSIS_AVAILABILITY_DISPOSITION
                    ),
                    "value_state": "withheld",
                    "verification_status": "public_finding_unavailable",
                },
            }
        ],
        "language": "en",
    }


def _expected_china_analysis_availability_json_bytes(generated_at: str) -> bytes:
    return (
        json.dumps(
            _expected_china_analysis_availability_json_feed(generated_at),
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _expected_china_analysis_availability_rss(generated_at: str) -> bytes:
    parsed = _parse_clock(generated_at, path="China-analysis availability feed clock")
    rss_clock = format_datetime(parsed, usegmt=True)
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" xmlns:palimpsest="{PALIMPSEST_RSS_NAMESPACE}">
<channel>
  <title>Palimpsest China Censorship Analysis</title>
  <link>https://palimpsest.info/news/china/analysis/</link>
  <description>{CHINA_ANALYSIS_AVAILABILITY_DESCRIPTION}</description>
  <language>en</language>
  <lastBuildDate>{rss_clock}</lastBuildDate>
  <atom:link href="https://palimpsest.info/news/china/analysis/feed.xml" rel="self" type="application/rss+xml" />
  <item><title>{CHINA_ANALYSIS_AVAILABILITY_TITLE}</title><link>https://palimpsest.info/news/china/analysis/</link><guid isPermaLink="false">{CHINA_ANALYSIS_AVAILABILITY_ID}</guid><pubDate>{rss_clock}</pubDate><description>{CHINA_ANALYSIS_AVAILABILITY_RSS_DESCRIPTION}</description><category>palimpsest-availability</category><category>China censorship analysis</category><source url="{PUBLIC_RIGHTS_EVIDENCE_URL}">china-publication-rights</source><palimpsest:kind>{CHINA_ANALYSIS_AVAILABILITY_KIND}</palimpsest:kind><palimpsest:publicationDisposition>{CHINA_ANALYSIS_AVAILABILITY_DISPOSITION}</palimpsest:publicationDisposition><palimpsest:valueState>withheld</palimpsest:valueState></item>
</channel>
</rss>
'''.encode("utf-8")


def _china_analysis_availability_json_clock(raw: bytes) -> str | None:
    try:
        document = _strict_json_loads(raw.decode("utf-8"))
        items = document["items"]
        generated_at = items[0]["date_published"]
    except (KeyError, IndexError, TypeError, UnicodeDecodeError, ValueError):
        return None
    if (
        not _valid_contract_clock(generated_at)
        or raw != _expected_china_analysis_availability_json_bytes(generated_at)
    ):
        return None
    return generated_at


def _china_analysis_availability_rss_clock(raw: bytes) -> str | None:
    try:
        root = ElementTree.fromstring(raw)
        channel = root.find("channel")
        if channel is None:
            return None
        last_build = channel.findtext("lastBuildDate")
        parsed = parsedate_to_datetime(last_build).astimezone(UTC)
        generated_at = _clock_text(parsed)
    except (ElementTree.ParseError, TypeError, ValueError, OverflowError):
        return None
    if raw != _expected_china_analysis_availability_rss(generated_at):
        return None
    return generated_at


def _mapping_has_derived_public_route(value: Mapping[str, Any]) -> bool:
    return any(
        isinstance(value.get(field), str)
        and DERIVED_PUBLIC_ROUTE.search(value[field]) is not None
        for field in ("url", "story_url", "reading_url", "external_url")
    )


def _mapping_has_restricted_availability_identity(
    value: Mapping[str, Any],
) -> bool:
    """Bind a rights-only projection to every identity-bearing representation."""

    metadata = value.get("_palimpsest")
    metadata_signal = metadata.get("signal_id") if isinstance(metadata, Mapping) else None
    identity_tokens = [
        value.get("source"),
        metadata_signal,
        *_mapping_signal_ids(value),
    ]
    if any(_is_derived_signal(token) for token in identity_tokens):
        return True
    if _mapping_has_derived_public_route(value):
        return True
    if isinstance(metadata, Mapping):
        disposition = metadata.get("publication_disposition")
        verification = metadata.get("verification_status")
        if (
            isinstance(disposition, str)
            and disposition.casefold().startswith("rights-restricted-")
        ) or (
            isinstance(verification, str)
            and verification.casefold().startswith("public_value_unavailab")
        ):
            return True

    rights_urls: list[Any] = [
        value.get("url"),
        value.get("story_url"),
        value.get("reading_url"),
        value.get("external_url"),
    ]
    restricted_filenames = {
        identity["filename"] for identity in DERIVED_AVAILABILITY_IDENTITIES.values()
    }
    evidence = value.get("evidence")
    if isinstance(evidence, Mapping):
        rights_urls.append(evidence.get("url"))
        evidence_input = evidence.get("input")
        if (
            isinstance(evidence_input, Mapping)
            and evidence_input.get("filename") in restricted_filenames
        ):
            return True
    attachments = value.get("attachments")
    if isinstance(attachments, list):
        for attachment in attachments:
            if isinstance(attachment, Mapping):
                rights_urls.append(attachment.get("url"))
                if attachment.get("title") in restricted_filenames:
                    return True
    return any(url == PUBLIC_RIGHTS_EVIDENCE_URL for url in rights_urls)


def _expected_availability_story(
    signal_id: str, *, publication_at: str
) -> dict[str, Any]:
    identity = DERIVED_AVAILABILITY_IDENTITIES[signal_id]
    metric = _availability_metric()
    statement = _availability_claim(signal_id)
    claim_core = {
        "claim_type": "availability",
        "metric": metric,
        "signal_id": signal_id,
        "statement": statement,
        "status": "degraded",
    }
    return {
        "id": f"palimpsest-news:{signal_id}",
        "slug": identity["slug"],
        "url": f"https://palimpsest.info/news/{identity['slug']}/",
        "signal_id": signal_id,
        "section": identity["section"],
        "order": identity["order"],
        "type": identity["type"],
        "priority": identity["priority"],
        "headline": f"{identity['label']}: public value unavailable",
        "dek": (
            "This route remains available, but its current result is withheld "
            "until the source policy records an effective public-value grant."
        ),
        "status": "degraded",
        "published_at": publication_at,
        "modified_at": publication_at,
        "claim_fingerprint": "sha256:"
        + hashlib.sha256(_contract_json_bytes(claim_core)).hexdigest(),
        "metric": metric,
        "claims": [{"type": "availability", "statement": statement}],
        "evidence": {
            "url": PUBLIC_RIGHTS_EVIDENCE_URL,
            "input": {
                "filename": identity["filename"],
                "sha256": None,
                "bytes": None,
            },
            "source_timestamp": None,
        },
        "method": {
            "summary": (
                "Availability-only public projection under the active China "
                "economic source policy"
            ),
            "version": 1,
        },
        "limitations": [
            "Current finding withheld: public value publication is restricted",
            "Availability is not a zero, a normal reading, or evidence of direction.",
        ],
        "related_signal_ids": list(identity["related_signal_ids"]),
    }


def _has_availability_value_text(value: Any) -> bool:
    if isinstance(value, str):
        return AVAILABILITY_VALUE_TEXT.search(value) is not None
    if isinstance(value, Mapping):
        return any(_has_availability_value_text(child) for child in value.values())
    if isinstance(value, list):
        return any(_has_availability_value_text(child) for child in value)
    return False


def _is_derived_availability_story(value: Mapping[str, Any]) -> bool:
    story_id = value.get("id")
    story_shape = (
        isinstance(story_id, str)
        and re.fullmatch(r"palimpsest-news:[a-z0-9-]+", story_id) is not None
        and bool({"claims", "headline", "metric", "slug"} & set(value))
    ) or (
        "headline" in value
        and bool({"claim_fingerprint", "claims", "metric", "slug"} & set(value))
    )
    return story_shape and (
        _mapping_has_restricted_availability_identity(value)
        or (
            _mapping_has_availability_marker(value)
            and _has_availability_value_text(value)
        )
    )


def _is_safe_derived_availability_story(value: Mapping[str, Any]) -> bool:
    signal_id = value.get("signal_id")
    publication_at = value.get("published_at")
    if not _is_derived_signal(signal_id) or not _valid_contract_clock(publication_at):
        return False
    return value == _expected_availability_story(
        signal_id,
        publication_at=publication_at,
    )


def _is_derived_availability_analysis(value: Mapping[str, Any]) -> bool:
    disposition = value.get("disposition")
    analysis_shape = (
        value.get("schema_version") == instrument_analysis_model.SCHEMA_VERSION
        or bool(
            {
                "analysis_id",
                "brief",
                "publication_receipt",
            }
            & set(value)
        )
        or (
            isinstance(disposition, str)
            and disposition.casefold().startswith("availability")
        )
    )
    return analysis_shape and (
        _mapping_has_restricted_availability_identity(value)
        or (
            _mapping_has_availability_marker(value)
            and _has_availability_value_text(value)
        )
    )


def _expected_availability_analysis(
    signal_id: str, *, generated_at: str
) -> dict[str, Any]:
    identity = DERIVED_AVAILABILITY_IDENTITIES[signal_id]
    label = identity["label"]
    slug = identity["slug"]
    story_url = f"https://palimpsest.info/news/{slug}/"
    claim = _availability_claim(signal_id)
    evidence_row = {
        "kind": "newsroom-story",
        "signal_id": signal_id,
        "headline": f"{label}: public value unavailable",
        "status": "degraded",
        "claim": claim,
        "story_url": story_url,
        "reading_url": PUBLIC_RIGHTS_EVIDENCE_URL,
        "source_timestamp": None,
        "input_sha256": None,
        "interpretation_limit": (
            "Current finding withheld: public value publication is restricted"
        ),
    }
    evidence_id = _contract_id("instrumentevidence", evidence_row, 20)

    def sentence(text: str) -> dict[str, Any]:
        return {"text": text, "citation_ids": [evidence_id]}

    disclosure = instrument_analysis_model.DISCLOSURE
    method = instrument_analysis_model.METHOD
    core = {
        "schema_version": instrument_analysis_model.SCHEMA_VERSION,
        "signal_id": signal_id,
        "story_url": story_url,
        "url": story_url + "analysis.json",
        "reading_url": PUBLIC_RIGHTS_EVIDENCE_URL,
        "reading_analysis_url": (
            "https://palimpsest.info/readings/"
            + identity["filename"].removesuffix("-latest.json")
            + "-analysis.json"
        ),
        "generated_at": generated_at,
        "disposition": "availability-brief",
        "status": "degraded",
        "position": (
            f"Palimpsest withholds a current finding for {signal_id}: the source "
            "status is degraded. This is an availability brief, not a measurement."
        ),
        "key_numbers": [
            {
                "value": "withheld",
                "label": "headline metric",
                "note": "withheld because the source is not live",
                "citation_ids": [evidence_id],
            }
        ],
        "brief": {
            "current_number": {
                "status": "abstained",
                "sentences": [
                    sentence(
                        f"No current number is published for {signal_id} because the "
                        "newsroom status is degraded. The retained metric is withheld."
                    ),
                    sentence(claim),
                ],
            },
            "board_context": {
                "status": "present",
                "sentences": [
                    sentence(
                        "Same-edition elevated layers: none declared. Other live lead "
                        "or high signal ids: none."
                    ),
                    sentence(
                        "No editorial_priority or MAD score is treated as a finding "
                        "on this reading."
                    ),
                ],
            },
            "does_not_show": {
                "status": "present",
                "sentences": [
                    sentence(
                        "Current finding withheld: public value publication is restricted"
                    ),
                    sentence(
                        "The brief does not assign motive, identify a person, merge "
                        "unlike denominators, or treat a missing reading as a zero."
                    ),
                    sentence(
                        "Availability-only public projection under the active China "
                        "economic source policy"
                    ),
                ],
            },
        },
        "counterreadings": [
            sentence(
                "A current or withheld instrument value is not independent corroboration "
                "of any publisher article, and it is not a cause."
            ),
            sentence(
                "Co-movement with another live signal on this edition is layer context, "
                "not a shared rate or a coordinated action."
            ),
        ],
        "limitations": [
            sentence("Current finding withheld: public value publication is restricted"),
            sentence(
                "The companion copies newsroom templates only; it adds no interview, "
                "article body, or generative prose."
            ),
        ],
        "elevated_peers": [],
        "review_rank": {
            "editorial_priority": None,
            "editorial_priority_role": "review-rank-only",
            "anomaly_state": None,
            "anomaly_score_published": False,
        },
        "evidence": [{"evidence_id": evidence_id, **evidence_row}],
        "publication_receipt": {
            "status": "passed",
            "publishable": True,
            "automatic_publication": False,
            "citation_coverage": 1.0,
            "human_review_required": True,
            "availability_warnings": [signal_id],
            "gates": [
                {
                    "gate_id": "closed-source-set",
                    "label": "Every analytical input is the validated newsroom story",
                    "passed": True,
                    "detail": (
                        "The companion projects one story and the same-edition board names."
                    ),
                },
                {
                    "gate_id": "availability-honesty",
                    "label": (
                        "Non-live instruments publish availability, not retained findings"
                    ),
                    "passed": True,
                    "detail": (
                        "Story status is degraded; metric publication is withheld."
                    ),
                },
                {
                    "gate_id": "sentence-citations",
                    "label": "Every analytical sentence names exact evidence receipts",
                    "passed": True,
                    "detail": "7 of 7 analytical sentences carry citations.",
                },
                {
                    "gate_id": "denominators-separated",
                    "label": (
                        "This instrument is not collapsed into one censorship rate"
                    ),
                    "passed": True,
                    "detail": "The brief names this signal's own denominator only.",
                },
                {
                    "gate_id": "bounded-authorship",
                    "label": (
                        "No interviews or free-form model prose are represented as reporting"
                    ),
                    "passed": True,
                    "detail": disclosure,
                },
                {
                    "gate_id": "human-review-policy",
                    "label": (
                        "Human review remains required; automatic publication stays prohibited"
                    ),
                    "passed": True,
                    "detail": (
                        "The existing human-review and causal-language policy still holds."
                    ),
                },
            ],
        },
        "authorship": {
            "byline": "Palimpsest China Desk",
            "mode": instrument_analysis_model.PUBLICATION_MODE,
            "human_interviews": "none",
            "freeform_model_generation": "none",
        },
        "disclosure": disclosure,
        "method": method,
    }
    return {
        "schema_version": instrument_analysis_model.SCHEMA_VERSION,
        "analysis_id": _contract_id("instrumentv", core, 24),
        **{key: item for key, item in core.items() if key != "schema_version"},
    }


def _is_safe_derived_availability_analysis(value: Mapping[str, Any]) -> bool:
    try:
        instrument_analysis_model.validate_instrument_analysis(value)
    except instrument_analysis_model.InstrumentAnalysisError:
        return False
    signal_id = value["signal_id"]
    generated_at = value.get("generated_at")
    return (
        _is_derived_signal(signal_id)
        and _valid_contract_clock(generated_at)
        and value
        == _expected_availability_analysis(signal_id, generated_at=generated_at)
    )


def _mapping_has_availability_marker(value: Mapping[str, Any]) -> bool:
    metadata = value.get("_palimpsest")
    metadata_marked = False
    if isinstance(metadata, Mapping):
        metadata_marked = bool(
            {
                "publication_disposition",
                "value_state",
            }
            & set(metadata)
        ) or any(
            isinstance(item, str)
            and (
                "instrument_availab" in item.casefold()
                or item == "rights-restricted-availability-v1"
                or item == "public_value_unavailable"
            )
            for item in metadata.values()
        )
    elif isinstance(metadata, str):
        metadata_marked = "availab" in metadata.casefold()
    tags = set(_strings(value.get("tags")))
    claims = value.get("claims")
    return (
        metadata_marked
        or "palimpsest-availability" in tags
        or any(
            marker in str(value.get(field) or "").casefold()
            for field, marker in (
                ("title", "[palimpsest availability]"),
                ("summary", "palimpsest availability notice"),
                ("content_text", "palimpsest availability"),
                ("disposition", "availability"),
            )
        )
        or (
            isinstance(claims, list)
            and any(
                isinstance(claim, Mapping)
                and isinstance(claim.get("type"), str)
                and claim["type"].casefold().startswith("availab")
                for claim in claims
            )
        )
    )


def _is_derived_json_feed_availability(value: Mapping[str, Any]) -> bool:
    feed_shape = bool(
        {
            "_palimpsest",
            "attachments",
            "content_text",
            "date_published",
            "summary",
        }
        & set(value)
    )
    return feed_shape and (
        _mapping_has_restricted_availability_identity(value)
        or (
            _mapping_has_availability_marker(value)
            and _has_availability_value_text(value)
        )
    )


def _expected_json_feed_availability(
    signal_id: str, *, publication_at: str
) -> dict[str, Any]:
    identity = DERIVED_AVAILABILITY_IDENTITIES[signal_id]
    story = _expected_availability_story(signal_id, publication_at=publication_at)
    return {
        "id": story["id"] + ":" + story["claim_fingerprint"],
        "url": story["url"],
        "external_url": PUBLIC_RIGHTS_EVIDENCE_URL,
        "title": "[Palimpsest availability] " + story["headline"],
        "summary": "Palimpsest availability notice. " + story["dek"],
        "content_text": "\n\n".join(
            [
                "ITEM TYPE: PALIMPSEST AVAILABILITY",
                "Availability: " + _availability_claim(signal_id),
                "Limit: " + " ".join(story["limitations"]),
                "Evidence: " + PUBLIC_RIGHTS_EVIDENCE_URL,
            ]
        ),
        "date_published": publication_at,
        "date_modified": publication_at,
        "tags": [
            "palimpsest-availability",
            identity["section_title"],
            signal_id,
            "degraded",
        ],
        "attachments": [
            {
                "url": PUBLIC_RIGHTS_EVIDENCE_URL,
                "mime_type": "application/json",
                "title": "china-publication-rights-latest.json",
            }
        ],
        "_palimpsest": {
            "kind": "instrument_availability",
            "revision_id": _contract_id("storyv", story, 24),
            "signal_id": signal_id,
            "publication_disposition": "rights-restricted-availability-v1",
            "value_state": "withheld",
            "verification_status": "public_value_unavailable",
        },
    }


def _is_safe_derived_json_feed_availability(value: Mapping[str, Any]) -> bool:
    metadata = value.get("_palimpsest")
    if not isinstance(metadata, Mapping):
        return False
    signal_id = metadata.get("signal_id")
    publication_at = value.get("date_published")
    return (
        _is_derived_signal(signal_id)
        and _valid_contract_clock(publication_at)
        and value.get("date_modified") == publication_at
        and value
        == _expected_json_feed_availability(
            signal_id,
            publication_at=publication_at,
        )
    )


def _is_derived_json_feed_measurement(value: Mapping[str, Any]) -> bool:
    metadata = value.get("_palimpsest")
    tags = set(_strings(value.get("tags")))
    kind = metadata.get("kind") if isinstance(metadata, Mapping) else None
    derived = any(_is_derived_signal(token) for token in tags) or (
        isinstance(metadata, Mapping) and _is_derived_signal(metadata.get("signal_id"))
    )
    return (
        derived
        and (
            "palimpsest-measurement" in tags
            or (
                isinstance(kind, str)
                and kind.casefold().startswith("instrument_measur")
            )
        )
    )


def _html_has_derived_newsroom_metric(text: str) -> bool:
    """Recognize a rights-derived metric inside the same newsroom block."""

    if HTML_NEWSROOM_METRIC_CLASS.search(text) is None:
        return False
    for match in HTML_NEWSROOM_BLOCK.finditer(text):
        block = match.group(0)
        if (
            HTML_NEWSROOM_METRIC_CLASS.search(block) is not None
            and DERIVED_PUBLIC_ROUTE.search(html.unescape(block)) is not None
        ):
            return True
    return False


def _is_derived_newsroom_availability_block(block: str) -> bool:
    decoded = html.unescape(block)
    signal_match = HTML_NEWSROOM_SIGNAL.search(block)
    availability_marker = (
        HTML_NEWSROOM_AVAILABILITY_MARKER.search(block) is not None
        or HTML_NEWSROOM_AVAILABILITY_CLASS.search(block) is not None
        or HTML_NEWSROOM_AVAILABILITY_KIND.search(block) is not None
    )
    availability_representation = (
        availability_marker or HTML_NEWSROOM_CARD_CLASS.search(block) is not None
    )
    restricted_identity = (
        DERIVED_PUBLIC_ROUTE.search(decoded) is not None
        or PUBLIC_RIGHTS_EVIDENCE_URL in decoded
        or HTML_NEWSROOM_AVAILABILITY_DISPOSITION.search(block) is not None
        or "rights-restricted-" in decoded.casefold()
        or (
            signal_match is not None
            and _is_derived_signal(signal_match.group("signal"))
        )
    )
    return availability_representation and (
        restricted_identity
        or (
            availability_marker
            and AVAILABILITY_VALUE_TEXT.search(decoded) is not None
        )
    )


def _expected_newsroom_availability_card(
    signal_id: str, *, publication_at: str
) -> str:
    identity = DERIVED_AVAILABILITY_IDENTITIES[signal_id]
    story = _expected_availability_story(signal_id, publication_at=publication_at)
    observed = _parse_clock(publication_at, path="availability card time")
    human_time = observed.strftime("%d %b %Y · %H:%M UTC")
    return f'''<article class="nw-card" data-status="degraded" data-claim-type="availability" data-palimpsest-kind="instrument-availability" data-signal-id="{signal_id}" data-publication-disposition="rights-restricted-availability-v1">
  <p class="nw-card__kicker nw-kicker--warning">{identity["section_title"]} · Coverage degraded</p>
  <h3><a class="nw-card__link" href="/news/{identity["slug"]}/">{story["headline"]}</a></h3>
  <p class="nw-card__dek">{story["dek"]}</p>
  <p class="nw-card__availability"><strong>Public value unavailable</strong><span>Not zero; no current result is published.</span></p>
  <p class="nw-card__meta"><time datetime="{publication_at}">{human_time}</time><span class="nw-card__hash">sha no-source-hash</span></p>
</article>'''


def _is_safe_derived_newsroom_availability_block(block: str) -> bool:
    if not _is_derived_newsroom_availability_block(block):
        return False
    signal_matches = list(HTML_NEWSROOM_SIGNAL.finditer(block))
    time_matches = re.findall(r'<time datetime="([^"]+)">', block)
    if len(signal_matches) != 1 or len(time_matches) != 1:
        return False
    signal_id = signal_matches[0].group("signal")
    publication_at = time_matches[0]
    if not _is_derived_signal(signal_id) or not _valid_contract_clock(publication_at):
        return False
    return block == _expected_newsroom_availability_card(
        signal_id,
        publication_at=publication_at,
    )


def _html_has_unsafe_derived_newsroom_availability(text: str) -> bool:
    """Reject malformed availability cards while allowing the exact no-value copy."""

    return any(
        _is_derived_newsroom_availability_block(match.group(0))
        and not _is_safe_derived_newsroom_availability_block(match.group(0))
        for match in HTML_NEWSROOM_CARD.finditer(text)
    )


def _without_safe_derived_newsroom_availability_blocks(text: str) -> str:
    """Remove independently validated no-value cards before mixed-page scanning."""

    return HTML_NEWSROOM_CARD.sub(
        lambda match: (
            ""
            if _is_safe_derived_newsroom_availability_block(match.group(0))
            else match.group(0)
        ),
        text,
    )


def _rss_has_derived_measurement(text: str) -> bool:
    """Recognize one measurement item without cross-contaminating RSS items."""

    if RSS_MEASUREMENT_MARKER.search(text) is None:
        return False
    for match in RSS_ITEM.finditer(text):
        item = html.unescape(match.group(0))
        if RSS_MEASUREMENT_MARKER.search(item) is None:
            continue
        if (
            DERIVED_PUBLIC_ROUTE.search(item) is not None
            or re.search(
                r"<source\b[^>]*>\s*(?:"
                + "|".join(re.escape(key) for key in sorted(DERIVED_INSTRUMENTS))
                + r")\s*</source\s*>",
                item,
                re.IGNORECASE,
            )
            is not None
        ):
            return True
    return False


def _rss_has_unsafe_derived_availability(text: str) -> bool:
    """Accept only the exact no-value RSS representation for derived signals."""

    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return True
    items = [
        element
        for element in root.iter()
        if isinstance(element.tag, str) and element.tag.rsplit("}", 1)[-1] == "item"
    ]
    if not items:
        return True
    for item in items:
        children = list(item)
        by_name: dict[str, list[ElementTree.Element]] = {}
        for child in children:
            local_name = child.tag.rsplit("}", 1)[-1]
            by_name.setdefault(local_name, []).append(child)
        item_text = " ".join(part.strip() for part in item.itertext() if part.strip())
        link = next(iter(by_name.get("link", [])), None)
        source = next(iter(by_name.get("source", [])), None)
        derived_route = (
            link is not None
            and isinstance(link.text, str)
            and DERIVED_PUBLIC_ROUTE.search(link.text) is not None
        )
        derived_source = (
            source is not None
            and isinstance(source.text, str)
            and _is_derived_signal(source.text)
        )
        source_rights_url = (
            source is not None
            and source.attrib.get("url") == PUBLIC_RIGHTS_EVIDENCE_URL
        )
        machine_signal = any(
            _is_derived_signal(element.text)
            for element in by_name.get("signal", [])
        )
        rights_disposition = any(
            isinstance(element.text, str)
            and element.text.casefold().startswith("rights-restricted-")
            for element in by_name.get("publicationDisposition", [])
        )
        availability_kind = any(
            isinstance(element.text, str)
            and "instrument_availab" in element.text.casefold()
            for element in by_name.get("kind", [])
        )
        human_marker = RSS_AVAILABILITY_MARKER.search(item_text) is not None
        restricted_identity = (
            derived_route
            or derived_source
            or source_rights_url
            or machine_signal
            or rights_disposition
        )
        unsafe_availability_prose = (
            (human_marker or availability_kind)
            and AVAILABILITY_VALUE_TEXT.search(item_text) is not None
        )
        if not (restricted_identity or unsafe_availability_prose):
            continue
        if not _is_safe_rss_availability_item(item):
            return True
    return False


def _is_safe_rss_availability_item(item: ElementTree.Element) -> bool:
    identity_tags = [
        "title",
        "link",
        "guid",
        "pubDate",
        "description",
        "category",
        "source",
        f"{{{PALIMPSEST_RSS_NAMESPACE}}}kind",
        f"{{{PALIMPSEST_RSS_NAMESPACE}}}signal",
        f"{{{PALIMPSEST_RSS_NAMESPACE}}}publicationDisposition",
        f"{{{PALIMPSEST_RSS_NAMESPACE}}}valueState",
    ]
    children = list(item)
    if [child.tag for child in children] != identity_tags:
        return False
    if item.attrib:
        return False
    values = {child.tag: child for child in children}
    signal_element = values[f"{{{PALIMPSEST_RSS_NAMESPACE}}}signal"]
    signal_id = signal_element.text
    if not _is_derived_signal(signal_id):
        return False
    identity = DERIVED_AVAILABILITY_IDENTITIES[signal_id]
    statement = _availability_claim(signal_id)
    claim_core = {
        "claim_type": "availability",
        "metric": _availability_metric(),
        "signal_id": signal_id,
        "statement": statement,
        "status": "degraded",
    }
    fingerprint = "sha256:" + hashlib.sha256(
        _contract_json_bytes(claim_core)
    ).hexdigest()
    description = (
        "Item type: Palimpsest availability. Availability: "
        + statement
        + " Limit: Current finding withheld: public value publication is restricted "
        + "Availability is not a zero, a normal reading, or evidence of direction. "
        + "Evidence: "
        + PUBLIC_RIGHTS_EVIDENCE_URL
    )
    expected_text = {
        "title": (
            f"[Palimpsest availability] {identity['label']}: public value unavailable"
        ),
        "link": f"https://palimpsest.info/news/{identity['slug']}/",
        "guid": f"palimpsest-news:{signal_id}:{fingerprint}",
        "description": description,
        "category": identity["section"],
        "source": signal_id,
        f"{{{PALIMPSEST_RSS_NAMESPACE}}}kind": "instrument_availability",
        f"{{{PALIMPSEST_RSS_NAMESPACE}}}signal": signal_id,
        f"{{{PALIMPSEST_RSS_NAMESPACE}}}publicationDisposition": (
            "rights-restricted-availability-v1"
        ),
        f"{{{PALIMPSEST_RSS_NAMESPACE}}}valueState": "withheld",
    }
    if any(values[tag].text != expected for tag, expected in expected_text.items()):
        return False
    if values["guid"].attrib != {"isPermaLink": "false"}:
        return False
    if values["source"].attrib != {"url": PUBLIC_RIGHTS_EVIDENCE_URL}:
        return False
    if any(
        values[tag].attrib
        for tag in identity_tags
        if tag not in {"guid", "source"}
    ):
        return False
    pub_date = values["pubDate"].text
    if not isinstance(pub_date, str):
        return False
    try:
        parsed = parsedate_to_datetime(pub_date).astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        return False
    return format_datetime(parsed, usegmt=True) == pub_date


def _token_has_denied_lineage(
    token: str,
    *,
    denied_source_ids: frozenset[str],
) -> bool:
    normalized = token.strip().lower()
    return (
        normalized in denied_source_ids
        or normalized.startswith("cn.cfets.")
        or HTML_LINEAGE.search(normalized) is not None
    )


def _mapping_lineage(
    value: Mapping[str, Any],
    inherited: bool,
    *,
    denied_source_ids: frozenset[str],
    allowed_source_ids: frozenset[str],
    policy_scope: bool,
) -> bool:
    series_id = value.get("series_id")
    field = value.get("field")
    mapping_scope = policy_scope or (
        isinstance(series_id, str) and series_id.startswith("cn.")
    )
    if (
        inherited
        or any(str(key).lower() in denied_source_ids for key in value)
        or (isinstance(series_id, str) and series_id.startswith("cn.cfets."))
        or field in DIRECT_VALUE_KEYS
        or any(_is_derived_signal(token) for token in _mapping_signal_ids(value))
    ):
        return True
    for key in LINEAGE_FIELDS & value.keys():
        for token in _strings(value[key]):
            if _token_has_denied_lineage(token, denied_source_ids=denied_source_ids):
                return True
            if (
                mapping_scope
                and key not in {"source", "sources"}
                and re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{1,127}", token)
                and token not in allowed_source_ids
            ):
                return True
    return False


_RAWWIRE_STRUCTURAL_FIELDS = frozenset(
    {
        "generated_at",
        "source_registry",
        "source_registry_sha256",
        "window",
        "scope",
        "method",
        "mutation_semantics",
        "coverage",
        "n_items",
        "n_events",
        "items",
        "events",
    }
)

_NEWSROOM_AGGREGATE_FIELDS = frozenset(
    {
        "schema_version",
        "feed_id",
        "title",
        "headline",
        "url",
        "generated_at",
        "n_stories",
        "source",
        "source_commit",
        "method",
        "scope",
        "coverage",
        "sections",
        "stories",
    }
)
_NEWSROOM_COVERAGE_FIELDS = frozenset(
    {"total", "reporting", "live", "status", "counts"}
)
_NEWSROOM_COVERAGE_COUNT_FIELDS = frozenset(
    {"live", "degraded", "stale", "missing", "corrupt"}
)
_NEWSROOM_SECTION_FIELDS = frozenset({"id", "title", "dek", "order"})
_NEWSROOM_STORY_FIELDS = frozenset(
    {
        "id",
        "slug",
        "url",
        "signal_id",
        "headline",
        "dek",
        "section",
        "order",
        "type",
        "priority",
        "status",
        "published_at",
        "modified_at",
        "claim_fingerprint",
        "metric",
        "claims",
        "evidence",
        "method",
        "limitations",
        "related_signal_ids",
    }
)
_MAX_JSON_SAFE_INTEGER = 9_007_199_254_740_991


def _is_raw_newswire_document(value: Mapping[str, Any]) -> bool:
    """Recognize a raw wire by schema or its closed high-entropy root shape."""

    return _RAWWIRE_STRUCTURAL_FIELDS <= set(value) and (
        isinstance(value.get("items"), list)
        and isinstance(value.get("events"), list)
        and isinstance(value.get("coverage"), Mapping)
        and isinstance(value.get("source_registry"), str)
    )


def _is_safe_restricted_availability_mapping(value: Mapping[str, Any]) -> bool:
    return (
        _is_derived_availability_story(value)
        and _is_safe_derived_availability_story(value)
    ) or (
        _is_derived_availability_analysis(value)
        and _is_safe_derived_availability_analysis(value)
    ) or (
        _is_derived_json_feed_availability(value)
        and _is_safe_derived_json_feed_availability(value)
    )


def _contains_safe_restricted_availability_mapping(value: Any) -> bool:
    """Find an exact safe availability below one mapping-key subtree.

    Lists are traversed only to classify their containing mapping key. The
    caller never treats one list element as lineage for another element.
    """

    pending = [value]
    while pending:
        child = pending.pop()
        if isinstance(child, Mapping):
            if _is_safe_restricted_availability_mapping(child):
                return True
            pending.extend(child.values())
        elif isinstance(child, list):
            pending.extend(child)
    return False


def _is_closed_newsroom_aggregate(
    value: Mapping[str, Any], availability_keys: set[str]
) -> bool:
    """Recognize the exact aggregate envelope whose numbers are feed metadata."""

    if (
        availability_keys != {"stories"}
        or set(value) != _NEWSROOM_AGGREGATE_FIELDS
        or value.get("schema_version") != "palimpsest-news.v1"
        or value.get("feed_id") != "palimpsest-china-newsroom"
        or value.get("url") != "https://palimpsest.info/news/"
        or value.get("source")
        != "https://palimpsest.info/readings/osint-china-latest.json"
        or not _valid_contract_clock(value.get("generated_at"))
        or not isinstance(value.get("source_commit"), str)
        or PUBLICATION_SHA_RE.fullmatch(value["source_commit"]) is None
    ):
        return False
    if not all(
        isinstance(value.get(key), str) and bool(value[key])
        for key in ("title", "headline", "method", "scope")
    ):
        return False

    stories = value.get("stories")
    sections = value.get("sections")
    coverage = value.get("coverage")
    if (
        not isinstance(stories, list)
        or not 1 <= len(stories) <= 512
        or not all(
            isinstance(story, Mapping) and set(story) == _NEWSROOM_STORY_FIELDS
            for story in stories
        )
        or not isinstance(sections, list)
        or not 1 <= len(sections) <= 32
        or not all(
            isinstance(section, Mapping)
            and set(section) == _NEWSROOM_SECTION_FIELDS
            for section in sections
        )
        or not isinstance(coverage, Mapping)
        or set(coverage) != _NEWSROOM_COVERAGE_FIELDS
    ):
        return False

    def safe_integer(candidate: Any, *, minimum: int = 0) -> bool:
        return (
            type(candidate) is int
            and minimum <= candidate <= _MAX_JSON_SAFE_INTEGER
        )

    n_stories = value.get("n_stories")
    counts = coverage.get("counts")
    if (
        not safe_integer(n_stories, minimum=1)
        or n_stories != len(stories)
        or not isinstance(counts, Mapping)
        or set(counts) != _NEWSROOM_COVERAGE_COUNT_FIELDS
        or not all(safe_integer(counts[key]) for key in counts)
        or not all(
            safe_integer(coverage[key]) for key in ("total", "reporting", "live")
        )
        or coverage.get("status") not in {"healthy", "degraded"}
        or coverage["total"] != n_stories
        or sum(counts.values()) != n_stories
        or coverage["live"] != counts["live"]
        or coverage["reporting"]
        != counts["live"] + counts["degraded"] + counts["stale"]
    ):
        return False

    if any(
        not isinstance(section.get(key), str) or not section[key]
        for section in sections
        for key in ("id", "title", "dek")
    ) or any(
        not safe_integer(section.get("order"), minimum=1) for section in sections
    ):
        return False
    section_ids = {section["id"] for section in sections}
    section_orders = {section["order"] for section in sections}
    if len(section_ids) != len(sections) or len(section_orders) != len(sections):
        return False

    if any(
        not isinstance(story.get("signal_id"), str)
        or not story["signal_id"]
        or not isinstance(story.get("status"), str)
        or story["status"] not in _NEWSROOM_COVERAGE_COUNT_FIELDS
        or story.get("section") not in section_ids
        or not safe_integer(story.get("order"), minimum=1)
        for story in stories
    ):
        return False
    statuses = Counter(story.get("status") for story in stories)
    return (
        len({story["signal_id"] for story in stories}) == len(stories)
        and all(statuses[key] == counts[key] for key in counts)
    )


def _has_numeric_sibling_to_restricted_availability(
    value: Mapping[str, Any],
) -> bool:
    """Close a wrapper leak without borrowing lineage across array records."""

    availability_keys = {
        key
        for key, child in value.items()
        if _contains_safe_restricted_availability_mapping(child)
    }
    if not availability_keys:
        return False
    if _is_closed_newsroom_aggregate(value, availability_keys):
        return False
    return any(
        key not in availability_keys and bool(_numeric_paths(child))
        for key, child in value.items()
    )


def _contains_denied_json_value(
    value: Any,
    *,
    denied_source_ids: frozenset[str],
    allowed_source_ids: frozenset[str],
    policy_scope: bool,
    inherited_lineage: bool = False,
) -> bool:
    if isinstance(value, dict):
        if value.get("schema") == "palimpsest.china-external-accounts.v1":
            # This closed contract contains acquisition counts and identities
            # only. It grants no SAFE numeric publication or export entitlement.
            from processors.china_external_accounts import validate_public as validate_safe_metadata
            try:
                validate_safe_metadata(value)
            except (KeyError, TypeError, ValueError, OverflowError):
                return True
            return inherited_lineage
        if value.get("schema") == "palimpsest.china-mirror-trade.v1":
            from processors.china_mirror_trade import publication_source_group as trade_publication_group
            try:
                group = trade_publication_group(value)
            except (KeyError, TypeError, ValueError, OverflowError):
                return True
            allowed_source_ids = allowed_source_ids | {group}
        if value.get("schema") == "palimpsest.china-economic-health.v1":
            # Reviewed NBS statistical tables retain their own attribution terms.
            # This does not add a Seiche redistribution entitlement or admit
            # arbitrary NBS-labelled mappings. Continue the recursive scan so
            # denied lineage remains denied even inside a valid NBS document.
            from processors.china_economic_health import publication_source_group
            try:
                group = publication_source_group(value)
            except (KeyError, TypeError, ValueError, OverflowError):
                return True
            allowed_source_ids = allowed_source_ids | {group}
        if _is_raw_newswire_document(value):
            return True
        if _has_numeric_sibling_to_restricted_availability(value):
            return True
        if _is_derived_availability_story(value):
            return not _is_safe_derived_availability_story(value)
        if _is_derived_availability_analysis(value):
            return not _is_safe_derived_availability_analysis(value)
        if _is_derived_json_feed_availability(value):
            return not _is_safe_derived_json_feed_availability(value)
        if _is_derived_json_feed_measurement(value):
            return True
        lineage = _mapping_lineage(
            value,
            inherited_lineage,
            denied_source_ids=denied_source_ids,
            allowed_source_ids=allowed_source_ids,
            policy_scope=policy_scope,
        )
        for key in DIRECT_VALUE_KEYS:
            if key in value and _is_value_scalar(value[key]):
                return True
        if lineage:
            for key, child in value.items():
                if key in VALUE_FIELDS and child is not None:
                    return True
                if (
                    key not in SAFE_RESTRICTED_METADATA_NUMBER_FIELDS
                    and _is_value_scalar(child)
                ):
                    return True
        return any(
            _contains_denied_json_value(
                child,
                denied_source_ids=denied_source_ids,
                allowed_source_ids=allowed_source_ids,
                policy_scope=policy_scope,
                inherited_lineage=lineage,
            )
            for child in value.values()
        )
    if isinstance(value, list):
        return any(
            _contains_denied_json_value(
                child,
                denied_source_ids=denied_source_ids,
                allowed_source_ids=allowed_source_ids,
                policy_scope=policy_scope,
                inherited_lineage=inherited_lineage,
            )
            for child in value
        )
    return False


def _is_restricted_document(value: Any) -> bool:
    return isinstance(value, dict) and value.get("schema_version") == STATUS_SCHEMA


def _is_restricted_endpoint_document(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("schema_version") == ENDPOINT_STATUS_SCHEMA
    )


def _lineage_bytes(denied_source_ids: frozenset[str]) -> tuple[bytes, ...]:
    return tuple(
        sorted(
            {
                b"cn.cfets.",
                b"cfets",
                b"chinamoney",
                b"shibor",
                *(source_id.encode("utf-8") for source_id in denied_source_ids),
            }
        )
    )


def _lineage_pattern(denied_source_ids: frozenset[str]) -> re.Pattern[bytes]:
    return re.compile(
        b"|".join(re.escape(token) for token in _lineage_bytes(denied_source_ids)),
        re.IGNORECASE,
    )


def _decode_public_text(raw: bytes) -> str | None:
    """Decode reviewed text encodings without treating arbitrary binary as text."""

    for encoding in ("utf-8-sig", "utf-16"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if encoding == "utf-16" and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            continue
        if "\x00" not in text:
            return text
    return None


def _delimited_documents(text: str) -> list[dict[str, str]]:
    """Parse CSV/TSV-like records by content, including extensionless files."""

    newline = text.find("\n", 0, MAX_DELIMITED_HEADER_CHARS + 1)
    if newline < 0:
        return []
    header = text[:newline].rstrip("\r")
    for delimiter in (",", "\t", ";"):
        try:
            header_fields = next(csv.reader([header], delimiter=delimiter))
            normalized_fields = [field.strip().lower() for field in header_fields]
            if (
                len(normalized_fields) < 2
                or len(normalized_fields) > MAX_DELIMITED_FIELDS
                or any(
                    not field
                    or len(field) > 128
                    or re.fullmatch(r"[a-z0-9_.:-]+", field) is None
                    for field in normalized_fields
                )
                or not set(normalized_fields).intersection(DELIMITED_LINEAGE_FIELDS)
                or not set(normalized_fields).intersection(
                    DIRECT_VALUE_KEYS | VALUE_FIELDS
                )
            ):
                continue
            reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
            fields = [
                str(field or "").strip().lower() for field in reader.fieldnames or []
            ]
            if fields != normalized_fields:
                continue
            rows = []
            for position, row in enumerate(reader, start=1):
                if position > 100_000:
                    raise PagesRightsError("delimited public artifact exceeds row cap")
                normalized = {
                    str(key or "").strip().lower(): str(value or "").strip()
                    for key, value in row.items()
                }
                rows.append(normalized)
            return rows
        except (csv.Error, UnicodeError) as exc:
            raise PagesRightsError(f"invalid delimited public artifact: {exc}") from exc
    return []


def _structured_documents(path: Path, text: str) -> list[Any]:
    stripped = text.strip()
    suffix = path.suffix.lower()
    if suffix in {".json", ".jsonl"}:
        return _json_documents(path, text.encode("utf-8"))
    looks_like_json = (
        stripped.startswith("{")
        or re.match(r'^\[\s*(?:[\[{"\d-]|true\b|false\b|null\b|\])', stripped)
        is not None
    )
    if looks_like_json:
        try:
            return [json.loads(stripped)]
        except json.JSONDecodeError:
            try:
                rows = [json.loads(line) for line in text.splitlines() if line.strip()]
            except json.JSONDecodeError as exc:
                if suffix in SCANNED_SUFFIXES:
                    return _delimited_documents(text)
                raise PagesRightsError(
                    f"structured public artifact has invalid JSON content: {path}"
                ) from exc
            return rows
    return _delimited_documents(text)


def _decoded_payloads(raw: bytes) -> Iterable[bytes]:
    """Yield bounded common encodings used to conceal a textual derivative."""

    explicit_tokens = [
        *BASE64_DATA_URI.findall(raw),
        *BASE64_FIELD.findall(raw),
        *BASE64_WHOLE.findall(raw),
    ]
    if len(explicit_tokens) > MAX_ENCODED_TOKENS:
        raise PagesRightsError("public artifact exceeds encoded-token scan cap")
    tokens: list[bytes] = []
    seen: set[bytes] = set()
    for token in explicit_tokens:
        if token not in seen:
            seen.add(token)
            tokens.append(token)
    candidate_strings = 0
    for match in BASE64_QUOTED.finditer(raw):
        candidate_strings += 1
        if candidate_strings > MAX_BASE64_CANDIDATE_STRINGS:
            raise PagesRightsError("public artifact exceeds base64 candidate scan cap")
        token = match.group(1)
        # Hex digests and content addresses are ubiquitous public identifiers,
        # not encoded payloads. Explicit base64 fields above remain eligible.
        if re.fullmatch(rb"[0-9a-fA-F]{32,}", token) is not None:
            continue
        if token not in seen:
            seen.add(token)
            tokens.append(token)
    expanded = 0
    decoded_payloads = 0
    for token in tokens:
        normalized = token.replace(b"-", b"+").replace(b"_", b"/")
        try:
            decoded = base64.b64decode(
                normalized + b"=" * (-len(normalized) % 4), validate=True
            )
        except (binascii.Error, ValueError):
            continue
        if len(decoded) > min(
            MAX_BASE64_TOKEN_DECODED_BYTES,
            MAX_DECODED_BYTES,
        ):
            raise PagesRightsError("base64 public token exceeds expansion cap")
        if not decoded:
            continue
        decoded_text = _decode_public_text(decoded)
        container = decoded.startswith((b"\x1f\x8b", b"PK\x03\x04"))
        nested_base64 = BASE64_WHOLE.fullmatch(decoded) is not None
        plausible_text = False
        if decoded_text is not None:
            stripped = decoded_text.lstrip()
            lowered = decoded.lower()
            plausible_text = stripped.startswith(("{", "[", "<")) or any(
                marker in lowered
                for marker in (
                    b"schema_version",
                    b"source_id",
                    b"series_id",
                    b"signal_id",
                    b"cfets",
                    b"chinamoney",
                    b"shibor",
                    b"fdr001",
                    b"fdr007",
                    b"fdr014",
                    b"usdcny",
                )
            )
        if not (container or nested_base64 or plausible_text):
            continue
        decoded_payloads += 1
        if decoded_payloads > MAX_ENCODED_TOKENS:
            raise PagesRightsError("public artifact exceeds encoded-token scan cap")
        expanded += len(decoded)
        if expanded > MAX_DECODED_BYTES:
            raise PagesRightsError("base64 public payloads exceed expansion cap")
        yield decoded


def _container_payloads(path: Path, raw: bytes) -> Iterable[bytes]:
    if raw.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as archive:
                decoded = archive.read(MAX_DECODED_BYTES + 1)
        except (OSError, EOFError) as exc:
            raise PagesRightsError(f"invalid gzip public artifact: {path}") from exc
        if len(decoded) > MAX_DECODED_BYTES:
            raise PagesRightsError(
                f"gzip public artifact exceeds expansion cap: {path}"
            )
        yield decoded
        return
    if not raw.startswith(b"PK\x03\x04"):
        return
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise PagesRightsError(
                    f"zip public artifact exceeds member cap: {path}"
                )
            expanded = 0
            for member in members:
                member_path = Path(member.filename)
                if (
                    member.flag_bits & 0x1
                    or member_path.is_absolute()
                    or ".." in member_path.parts
                ):
                    raise PagesRightsError(
                        f"zip public artifact has unsafe member: {path}:{member.filename}"
                    )
                expanded += member.file_size
                if expanded > MAX_DECODED_BYTES:
                    raise PagesRightsError(
                        f"zip public artifact exceeds expansion cap: {path}"
                    )
                if member.is_dir():
                    continue
                yield archive.read(member)
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise PagesRightsError(f"invalid zip public artifact: {path}") from exc


def _contains_denied_payload(
    root: Path,
    path: Path,
    raw: bytes,
    *,
    denied_source_ids: frozenset[str],
    allowed_source_ids: frozenset[str],
    depth: int = 0,
    decoded_text: str | None | object = _UNSET,
    lineage_pattern: re.Pattern[bytes] | None = None,
) -> bool:
    if depth > MAX_DECODE_DEPTH:
        raise PagesRightsError(f"encoded public artifact exceeds decode depth: {path}")
    policy_scope = _policy_scope_path(root, path)
    lineage_pattern = lineage_pattern or _lineage_pattern(denied_source_ids)
    text = _decode_public_text(raw) if decoded_text is _UNSET else decoded_text
    if text is not None:
        semantic_raw = (
            text.encode("utf-8") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw
        )
        semantic_lower = semantic_raw.lower()
        has_availability_representation = any(
            marker.lower() in semantic_lower
            for marker in AVAILABILITY_REPRESENTATION_BYTES
        )
        has_newsroom_availability = any(
            marker.lower() in semantic_lower
            for marker in HTML_NEWSROOM_AVAILABILITY_BYTES
        )
        has_restricted_newsroom_route = (
            "<article" in text.casefold()
            and DERIVED_PUBLIC_ROUTE.search(html.unescape(text)) is not None
        )
        scan_newsroom_availability = (
            has_newsroom_availability or has_restricted_newsroom_route
        )
        if scan_newsroom_availability and (
            _html_has_unsafe_derived_newsroom_availability(text)
        ):
            return True
        if scan_newsroom_availability:
            text = _without_safe_derived_newsroom_availability_blocks(text)
            semantic_raw = text.encode("utf-8")
            semantic_lower = semantic_raw.lower()
        has_direct_key = DIRECT_KEY_BYTES.search(semantic_raw) is not None
        has_policy_lineage = lineage_pattern.search(semantic_raw) is not None
        has_derived_signal = DERIVED_INSTRUMENT_BYTES.search(semantic_raw) is not None
        has_known_lineage = has_policy_lineage or has_derived_signal
        has_newsroom_metric = any(
            marker.lower() in semantic_lower for marker in HTML_NEWSROOM_METRIC_BYTES
        )
        if has_newsroom_metric and _html_has_derived_newsroom_metric(text):
            return True
        rss_shape = b"<rss" in semantic_lower or b"<item" in semantic_lower
        has_rss_representation = rss_shape and (
            any(
                marker.lower() in semantic_lower
                for marker in RSS_REPRESENTATION_BYTES
            )
            or (path.suffix.lower() == ".xml" and has_derived_signal)
        )
        if has_rss_representation:
            if _rss_has_derived_measurement(text):
                return True
            if _rss_has_unsafe_derived_availability(text):
                return True
        if (
            has_availability_representation
            and AVAILABILITY_VALUE_TEXT.search(text) is not None
        ):
            return True
        documents: list[Any] = []
        stripped_text = text.lstrip()
        if (
            depth == 0 and path.suffix.lower() in {".json", ".jsonl"}
        ) or stripped_text.startswith(("{", "[")):
            # JSON escapes change semantic identity (for example board\u002dalarm).
            # Parse JSON-shaped content before raw-byte prefilters regardless of
            # filename, so renamed or decoded wire objects cannot hide their shape.
            documents = _structured_documents(path, text)
            if any(
                _contains_denied_json_value(
                    document,
                    denied_source_ids=denied_source_ids,
                    allowed_source_ids=allowed_source_ids,
                    policy_scope=policy_scope,
                )
                for document in documents
            ):
                return True
        has_value_field = (
            VALUE_FIELD_BYTES.search(semantic_raw) is not None
            if has_known_lineage or policy_scope
            else False
        )
        has_scoped_lineage = (
            DELIMITED_LINEAGE_BYTES.search(semantic_raw) is not None
            if policy_scope and has_value_field
            else False
        )
        has_encoded_shape = (
            ENCODED_SHAPE_BYTES.search(semantic_raw) is not None
            or BASE64_QUOTED.search(semantic_raw) is not None
            or BASE64_WHOLE.fullmatch(semantic_raw) is not None
        )
        if not (
            has_direct_key
            or (has_known_lineage and has_value_field)
            or (policy_scope and has_scoped_lineage and has_value_field)
            or has_encoded_shape
        ):
            return False
        lowered_raw = semantic_raw.lower()
        known_interest = has_known_lineage or has_direct_key
        scoped_unknown_interest = policy_scope and (
            has_scoped_lineage and has_value_field
        )
        if not documents and (known_interest or scoped_unknown_interest):
            documents = _structured_documents(path, text)
            if any(
                _contains_denied_json_value(
                    document,
                    denied_source_ids=denied_source_ids,
                    allowed_source_ids=allowed_source_ids,
                    policy_scope=policy_scope,
                )
                for document in documents
            ):
                return True
        has_mapping_key = any(
            token in lowered_raw for token in (b"cfets_benchmarks", b"chinamoney")
        )
        has_html_value_key = any(
            token in lowered_raw
            for token in (b"metric-card__value", b"cn-num", b'"value"', b"'value'")
        )
        if (
            (has_direct_key and TEXT_DIRECT_VALUE_SHAPE.search(text) is not None)
            or (has_mapping_key and TEXT_DENIED_MAPPING_VALUE.search(text) is not None)
            or (
                has_policy_lineage
                and has_html_value_key
                and HTML_VALUE_SHAPE.search(text) is not None
            )
        ):
            return True
        decoded_variants = []
        if any(token in lowered_raw for token in (b"&#", b"&quot;", b"&colon;")):
            decoded_variants.append(html.unescape(text))
        if b"%" in lowered_raw and re.search(rb"%[0-9a-f]{2}", lowered_raw):
            decoded_variants.append(unquote(text))
        for decoded_text in decoded_variants:
            lowered_decoded = decoded_text.lower()
            scan_decoded = (
                HTML_LINEAGE.search(decoded_text) is not None
                or any(source_id in lowered_decoded for source_id in denied_source_ids)
                or any(key in lowered_decoded for key in DIRECT_VALUE_KEYS)
                or DERIVED_INSTRUMENT_TOKEN.search(decoded_text) is not None
            )
            if (
                decoded_text != text
                and scan_decoded
                and _contains_denied_payload(
                    root,
                    path,
                    decoded_text.encode("utf-8"),
                    denied_source_ids=denied_source_ids,
                    allowed_source_ids=allowed_source_ids,
                    depth=depth + 1,
                    lineage_pattern=lineage_pattern,
                )
            ):
                return True
    elif path.suffix.lower() in SCANNED_SUFFIXES:
        raise PagesRightsError(f"unsupported text encoding in public artifact: {path}")

    if text is None:
        lowered = raw.lower().replace(b"\x00", b"")
        lineage = lineage_pattern.search(lowered) is not None
        semantic_key = (
            DIRECT_KEY_BYTES.search(lowered) is not None
            or VALUE_FIELD_BYTES.search(lowered) is not None
            or DERIVED_INSTRUMENT_BYTES.search(lowered) is not None
        )
        if lineage and semantic_key:
            return True
    container_payloads = list(_container_payloads(path, raw))
    decoded_payloads = list(_decoded_payloads(raw))
    for decoded in (*container_payloads, *decoded_payloads):
        nested_denied = _contains_denied_payload(
            root,
            path,
            decoded,
            denied_source_ids=denied_source_ids,
            allowed_source_ids=allowed_source_ids,
            depth=depth + 1,
            lineage_pattern=lineage_pattern,
        )
        if nested_denied:
            if text is None and container_payloads:
                raise PagesRightsError(
                    f"encoded container contains a denied derivative: {path}"
                )
            return True
    if text is None and not container_payloads:
        raise PagesRightsError(f"unsupported opaque public payload: {path}")
    return False


def _contains_denied_value(
    root: Path,
    path: Path,
    raw: bytes,
    *,
    denied_source_ids: frozenset[str],
    allowed_source_ids: frozenset[str],
    decoded_text: str | None,
    lineage_pattern: re.Pattern[bytes],
) -> bool:
    return _contains_denied_payload(
        root,
        path,
        raw,
        denied_source_ids=denied_source_ids,
        allowed_source_ids=allowed_source_ids,
        decoded_text=decoded_text,
        lineage_pattern=lineage_pattern,
    )


def _current_newsroom_generated_at(root: Path) -> str | None:
    """Read the projected newsroom clock when the staged tree carries it."""

    path = root / "readings/newsroom-latest.json"
    if not path.is_file() or not _within_root(root, path):
        return None
    documents = _json_documents(path, _read_bounded(path))
    if len(documents) != 1 or not isinstance(documents[0], Mapping):
        return None
    document = documents[0]
    generated_at = document.get("generated_at")
    if (
        document.get("schema_version") != "palimpsest-news.v1"
        or not _valid_contract_clock(generated_at)
    ):
        return None
    return generated_at


def _invalid_china_analysis_availability_feeds(root: Path) -> set[str]:
    """Require a byte-exact, same-clock denied feed pair whenever either exists."""

    json_path = root / CHINA_ANALYSIS_JSON_FEED_RELATIVE_PATH
    rss_path = root / CHINA_ANALYSIS_RSS_FEED_RELATIVE_PATH
    present = (json_path.is_file(), rss_path.is_file())
    if not any(present):
        return set()
    if not all(present):
        raise PagesRightsError(
            "denied China-analysis availability feed pair is incomplete"
        )
    json_clock = _china_analysis_availability_json_clock(_read_bounded(json_path))
    rss_clock = _china_analysis_availability_rss_clock(_read_bounded(rss_path))
    newsroom_clock = _current_newsroom_generated_at(root)
    if (
        json_clock is None
        or rss_clock is None
        or json_clock != rss_clock
        or (newsroom_clock is not None and json_clock != newsroom_clock)
    ):
        return {
            CHINA_ANALYSIS_JSON_FEED_RELATIVE_PATH.as_posix(),
            CHINA_ANALYSIS_RSS_FEED_RELATIVE_PATH.as_posix(),
        }
    return set()


def _inspect_rights_candidate(
    context: tuple[
        Path,
        frozenset[str],
        frozenset[str],
        re.Pattern[bytes],
        Mapping[str, tuple[str, int]],
        Mapping[str, bytes],
        frozenset[str],
    ],
    relative: str,
) -> tuple[str | None, str, int]:
    (
        root,
        denied_source_ids,
        allowed_source_ids,
        lineage_pattern,
        binary_allowlist,
        generated_share_cards,
        invalid_analysis_feeds,
    ) = context
    relative_path = Path(relative)
    if relative_path.is_absolute() or ".." in relative_path.parts:
        raise PagesRightsError("public scan candidate escaped staged root")
    path = root / relative_path
    raw = _read_bounded(path)
    digest = hashlib.sha256(raw).hexdigest()
    size = len(raw)
    if relative in {
        POLICY_RELATIVE_PATH.as_posix(),
        BINARY_ALLOWLIST_RELATIVE_PATH.as_posix(),
    }:
        return None, digest, size
    if relative == SHARE_CARD_MANIFEST_RELATIVE_PATH.as_posix():
        # The loader already parsed the canonical shape, re-rendered every PNG,
        # and rights-scanned each spec independently.
        return None, digest, size
    if relative == NEWSWIRE_RELATIVE_PATH.as_posix():
        # The canonical freshness input is schema-validated before staging and
        # is always quarantined by path. Detection still catches copied wires.
        return None, digest, size
    if relative in {
        CHINA_ANALYSIS_JSON_FEED_RELATIVE_PATH.as_posix(),
        CHINA_ANALYSIS_RSS_FEED_RELATIVE_PATH.as_posix(),
    }:
        denied = relative if relative in invalid_analysis_feeds else None
        return denied, digest, size
    decoded_text = _decode_public_text(raw)
    generated_share_card = _is_generated_share_card(
        root,
        path,
        raw,
        generated=generated_share_cards,
    )
    if (
        path.relative_to(root).parent == share_cards.OUTPUT_ROOT
        and path.suffix.lower() == ".png"
        and not generated_share_card
    ):
        raise PagesRightsError(
            "generated share card lacks a reproducing manifest row: " + relative
        )
    reviewed_binary = _is_reviewed_binary(
        root, path, raw, allowed=binary_allowlist
    )
    anchor_proof = decoded_text is None and _is_anchor_timestamp_proof(
        root, path, raw, lineage_pattern=lineage_pattern
    )
    if (
        decoded_text is None
        and not raw.startswith((b"\x1f\x8b", b"PK\x03\x04"))
        and not reviewed_binary
        and not generated_share_card
        and not anchor_proof
    ):
        raise PagesRightsError(
            "opaque public artifact lacks exact path-and-digest review: " + relative
        )
    if reviewed_binary or generated_share_card or anchor_proof:
        return None, digest, size
    if _contains_denied_value(
        root,
        path,
        raw,
        denied_source_ids=denied_source_ids,
        allowed_source_ids=allowed_source_ids,
        decoded_text=decoded_text,
        lineage_pattern=lineage_pattern,
    ):
        return relative, digest, size
    return None, digest, size


def _inspect_rights_candidate_worker(
    relative: str,
) -> tuple[str | None, str, int]:
    if _RIGHTS_SCAN_CONTEXT is None:
        raise PagesRightsError("parallel rights scanner was not initialized")
    return _inspect_rights_candidate(_RIGHTS_SCAN_CONTEXT, relative)


def _scan_denied_value_paths(
    root: Path,
    *,
    policy: SourcePolicy | None = None,
    evaluated_at: datetime | None = None,
) -> tuple[list[str], dict[str, tuple[str, int]]]:
    """Return denied paths plus the exact bytes inspected for every candidate."""

    root = root.resolve(strict=True)
    if policy is None:
        policy = load_source_policy(root / POLICY_RELATIVE_PATH)
    clock = _normalize_evaluated_at(evaluated_at)
    input_source_ids = set(_ledger_source_counts(root))
    allowed_source_ids = frozenset(
        source_id
        for source_id, decision in policy.decisions.items()
        if _effective_decision(decision, evaluated_at=clock) == "allow"
    )
    denied_source_ids = frozenset(
        {
            source_id
            for source_id, decision in policy.decisions.items()
            if _effective_decision(decision, evaluated_at=clock) != "allow"
        }
        | {
            source_id
            for source_id in input_source_ids
            if source_id not in policy.decisions
            or not policy.decisions[source_id].values_allowed
        }
    )
    lineage_pattern = _lineage_pattern(denied_source_ids)
    binary_allowlist = _load_binary_allowlist(root)
    generated_share_cards = _load_generated_share_cards(
        root,
        denied_source_ids=denied_source_ids,
        allowed_source_ids=allowed_source_ids,
        lineage_pattern=lineage_pattern,
    )
    invalid_analysis_feeds = frozenset(
        _invalid_china_analysis_availability_feeds(root)
    )
    context = (
        root,
        denied_source_ids,
        allowed_source_ids,
        lineage_pattern,
        binary_allowlist,
        generated_share_cards,
        invalid_analysis_feeds,
    )
    candidates = [
        path.relative_to(root).as_posix() for path in _public_candidates(root)
    ]
    cpu_count = max(1, os.cpu_count() or 1)
    if len(candidates) < 1024 or cpu_count == 1:
        results = (_inspect_rights_candidate(context, item) for item in candidates)
        materialized = list(results)
    else:
        # Large release trees are CPU-bound.  Processes use the host's cores while
        # executor.map preserves sorted result and exception order exactly.
        workers = min(16, cpu_count, max(1, len(candidates) // 256))
        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=_initialize_rights_scan_worker,
            initargs=(
                str(root),
                denied_source_ids,
                allowed_source_ids,
                lineage_pattern,
                binary_allowlist,
                generated_share_cards,
                invalid_analysis_feeds,
            ),
        ) as executor:
            materialized = list(
                executor.map(
                    _inspect_rights_candidate_worker,
                    candidates,
                    chunksize=32,
                )
            )

    denied: list[str] = []
    snapshot: dict[str, tuple[str, int]] = {}
    for relative, result in zip(candidates, materialized, strict=True):
        denied_path, digest, size = result
        snapshot[relative] = (digest, size)
        if denied_path is not None:
            denied.append(denied_path)
    return denied, snapshot


def find_denied_value_paths(
    root: Path,
    *,
    policy: SourcePolicy | None = None,
    evaluated_at: datetime | None = None,
) -> list[str]:
    """Return every recursively detected denied-value public path."""

    denied, _snapshot = _scan_denied_value_paths(
        root,
        policy=policy,
        evaluated_at=evaluated_at,
    )
    return denied


def _snapshot_public_tree(root: Path) -> dict[str, tuple[str, int]]:
    snapshot: dict[str, tuple[str, int]] = {}
    for path in _public_candidates(root):
        relative = path.relative_to(root).as_posix()
        raw = _read_bounded(path)
        snapshot[relative] = (hashlib.sha256(raw).hexdigest(), len(raw))
    return snapshot


def _public_tree_proof(
    snapshot: Mapping[str, tuple[str, int]],
) -> dict[str, Any]:
    """Commit to every public path except documents separately bound by receipt."""

    excluded = {
        STATUS_RELATIVE_PATH.as_posix(),
        FRESHNESS_ATTESTATION_RELATIVE_PATH.as_posix(),
    }
    digest = hashlib.sha256()
    files = 0
    total_bytes = 0
    for relative in sorted(set(snapshot) - excluded):
        file_digest, size = snapshot[relative]
        encoded = relative.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
        digest.update(size.to_bytes(8, "big"))
        digest.update(bytes.fromhex(file_digest))
        files += 1
        total_bytes += size
    return {
        "schema_version": PUBLIC_TREE_PROOF_SCHEMA,
        "files": files,
        "bytes": total_bytes,
        "sha256": digest.hexdigest(),
    }


def _assert_expected_staging_mutations(
    *,
    before: Mapping[str, tuple[str, int]],
    after: Mapping[str, tuple[str, int]],
    quarantined: Iterable[str],
) -> None:
    """Prove the semantic scan and final byte snapshot describe one tree."""

    generated = {
        STATUS_RELATIVE_PATH.as_posix(),
        FRESHNESS_ATTESTATION_RELATIVE_PATH.as_posix(),
    }
    missing = sorted(set(before) - set(after))
    unexpected = sorted(set(after) - set(before) - generated)
    if missing or unexpected:
        raise PagesRightsError(
            "staged public path set drifted after rights scan: "
            f"missing={missing[:8]} unexpected={unexpected[:8]}"
        )
    mutable = set(quarantined) | generated
    if DATAPACKAGE_RELATIVE_PATH.as_posix() in before:
        mutable.add(DATAPACKAGE_RELATIVE_PATH.as_posix())
    drifted = sorted(
        relative
        for relative in (set(before) & set(after)) - mutable
        if before[relative] != after[relative]
    )
    if drifted:
        raise PagesRightsError(
            "clean public bytes drifted after rights scan: " + ", ".join(drifted[:8])
        )


def _ledger_source_counts(root: Path) -> Counter[str]:
    path = root / "readings" / "china-econ-observations.jsonl"
    counts: Counter[str] = Counter()
    if not path.is_file():
        return counts
    for document in _json_documents(path, _read_bounded(path)):
        if _is_restricted_document(document):
            for row in document.get("source_decisions", []):
                if isinstance(row, dict) and isinstance(row.get("source_id"), str):
                    count = row.get("input_records")
                    if type(count) is int and count >= 0:
                        counts[row["source_id"]] += count
            continue
        if isinstance(document, dict) and isinstance(document.get("source_id"), str):
            counts[document["source_id"]] += 1
    return counts


def _source_decisions(
    policy: SourcePolicy,
    *,
    input_counts: Mapping[str, int],
    evaluated_at: datetime,
) -> list[dict[str, Any]]:
    rows = []
    for source_id in sorted(set(policy.decisions) | set(input_counts)):
        input_records = int(input_counts.get(source_id, 0))
        configured = policy.decisions.get(source_id)
        effective = _effective_decision(configured, evaluated_at=evaluated_at)
        if configured is None:
            rows.append(
                {
                    "source_id": source_id,
                    "decision": "unknown",
                    "configured_decision": None,
                    "availability": "restricted",
                    "values_allowed": False,
                    "seiche_export_allowed": False,
                    "license": None,
                    "license_url": None,
                    "rights_evidence_url": None,
                    "attribution": None,
                    "reviewed_at": None,
                    "expires_at": None,
                    "reason": (
                        "No reviewed source-policy decision; default deny applies."
                    ),
                    "decision_sha256": None,
                    "input_records": input_records,
                    "published_records": 0,
                }
            )
            continue
        effective_allow = effective == "allow"
        if effective == "expired":
            reason = (
                f"The configured {configured.decision} decision expired at "
                f"{configured.expires_at}; default deny now applies."
            )
        elif effective == "not_yet_effective":
            reason = (
                f"The configured {configured.decision} decision is not effective until "
                f"{configured.reviewed_at}; default deny applies."
            )
        else:
            reason = configured.reason
        rows.append(
            {
                "source_id": source_id,
                "decision": effective,
                "configured_decision": configured.decision,
                "availability": (
                    "restricted"
                    if not effective_allow
                    else ("available" if input_records else "unavailable")
                ),
                "values_allowed": effective_allow and configured.values_allowed,
                "seiche_export_allowed": (
                    effective_allow and configured.seiche_export_allowed
                ),
                "license": configured.license,
                "license_url": configured.license_url,
                "rights_evidence_url": configured.rights_evidence_url,
                "attribution": configured.attribution,
                "reviewed_at": configured.reviewed_at,
                "expires_at": configured.expires_at,
                "reason": reason,
                "decision_sha256": configured.decision_sha256,
                "input_records": input_records,
                "published_records": 0,
            }
        )
    return rows


def build_restricted_status(
    *,
    root: Path,
    artifact_path: str,
    publication_sha: str,
    policy: SourcePolicy,
    input_counts: Mapping[str, int],
    evaluated_at: datetime,
    quarantined_paths: Iterable[str] = (),
) -> dict[str, Any]:
    """Build metadata-only status from the repository's validated policy."""

    policy_raw = _read_bounded(root / POLICY_RELATIVE_PATH)
    policy_document = json.loads(policy_raw)
    clock = _normalize_evaluated_at(evaluated_at)
    revision = _validated_publication_sha(publication_sha)
    decisions = _source_decisions(policy, input_counts=input_counts, evaluated_at=clock)
    restricted_records = sum(
        row["input_records"] for row in decisions if not row["values_allowed"]
    )
    allowed_records = sum(
        row["input_records"] for row in decisions if row["values_allowed"]
    )
    return {
        "schema_version": STATUS_SCHEMA,
        "publication_sha": revision,
        "rights_evaluated_at": _clock_text(clock),
        "status": "restricted",
        "availability": "unavailable",
        "publication_allowed": False,
        "reason": (
            "Current source policy denies publication of one or more upstream "
            "value families; this endpoint therefore exposes metadata only."
        ),
        "artifact": {
            "path": artifact_path,
            "media_type": (
                "text/html"
                if artifact_path.endswith(".html")
                else (
                    "application/x-ndjson"
                    if artifact_path.endswith(".jsonl")
                    else (
                        "application/json"
                        if artifact_path.endswith(".json")
                        else "text/plain"
                    )
                )
            ),
        },
        "policy": {
            "path": POLICY_RELATIVE_PATH.as_posix(),
            "schema_version": policy_document["schema_version"],
            "policy_scope": policy_document["policy_scope"],
            "default_decision": policy_document["default_decision"],
            "sha256": hashlib.sha256(policy_raw).hexdigest(),
            "bytes": len(policy_raw),
        },
        "counts": {
            "input_records": sum(int(value) for value in input_counts.values()),
            "allowed_records": allowed_records,
            "restricted_records": restricted_records,
            "published_records": 0,
            "quarantined_artifacts": len(set(quarantined_paths)),
        },
        "source_decisions": decisions,
        "quarantined_paths": sorted(set(quarantined_paths)),
        "limitations": [
            "No source value or derivative from a denied family is published.",
            "Unavailable or restricted evidence is not zero, calm, healthy, or a directional signal.",
            "This metadata-only status is not an Evidence Carrier and conveys no observation authority.",
            "A same-path quarantine can hide unrestricted material co-located in a mixed endpoint; it does not classify that material as restricted.",
        ],
    }


def _artifact_media_type(artifact_path: str) -> str:
    if artifact_path.endswith(".html"):
        return "text/html"
    if artifact_path.endswith(".jsonl"):
        return "application/x-ndjson"
    if artifact_path.endswith(".json"):
        return "application/json"
    return "text/plain"


def build_restricted_endpoint_status(
    *,
    master_status: Mapping[str, Any],
    artifact_path: str,
    master_sha256: str,
    master_bytes: int,
) -> dict[str, Any]:
    """Build one compact, exact endpoint stub bound to the full master status."""

    if re.fullmatch(r"[0-9a-f]{64}", master_sha256) is None or master_bytes <= 0:
        raise PagesRightsError("master publication-rights identity is invalid")
    return {
        "schema_version": ENDPOINT_STATUS_SCHEMA,
        "publication_sha": master_status["publication_sha"],
        "rights_evaluated_at": master_status["rights_evaluated_at"],
        "status": "restricted",
        "availability": "unavailable",
        "publication_allowed": False,
        "reason": master_status["reason"],
        "artifact": {
            "path": artifact_path,
            "media_type": _artifact_media_type(artifact_path),
        },
        "policy": dict(master_status["policy"]),
        "master_status": {
            "path": "/" + STATUS_RELATIVE_PATH.as_posix(),
            "sha256": master_sha256,
            "bytes": master_bytes,
        },
        "counts": {
            "input_records": master_status["counts"]["input_records"],
            "restricted_records": master_status["counts"]["restricted_records"],
            "published_records": 0,
        },
        "limitations": list(master_status["limitations"]),
    }


def _status_for_artifact(
    master_status: Mapping[str, Any], artifact_path: str
) -> dict[str, Any]:
    status = dict(master_status)
    status["artifact"] = {
        "path": artifact_path,
        "media_type": _artifact_media_type(artifact_path),
    }
    return status


def _restricted_html(status: Mapping[str, Any]) -> bytes:
    artifact_path = str(status["artifact"]["path"])
    counts = status["counts"]
    served_path = (
        "/" + artifact_path.removesuffix("index.html")
        if artifact_path.endswith("/index.html")
        else "/" + artifact_path
    )
    navigation = site_nav.render(served_path)
    shared_style = """<style>
.ps-restricted main { overflow-wrap: anywhere; }
.ps-restricted .hero { padding: 2rem; border: 1px solid var(--research-line); border-radius: 12px; background: var(--research-surface); }
.ps-restricted .stats, .ps-restricted .grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(220px,100%),1fr)); gap: 1rem; margin: 1.5rem 0; }
.ps-restricted .stats div, .ps-restricted .card { min-width: 0; padding: 1rem; border: 1px solid var(--research-line); border-radius: 8px; background: var(--research-raised); }
.ps-restricted .stats strong { display: block; font-size: 1.8rem; }
.ps-restricted .card h2 { font-size: 1.05rem; margin: .2rem 0; }
.ps-restricted .notice { border-left: 4px solid var(--research-amber); padding: .75rem 1rem; background: var(--research-surface); }
.ps-restricted dd { margin-inline-start: 0; }
</style>"""
    if artifact_path == "china/index.html":
        return f"""<!doctype html>
<html lang="en" data-palimpsest-publication-status="restricted">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="index,follow,max-snippet:-1"><title>China evidence hub · Palimpsest</title>
<link rel="canonical" href="https://www.palimpsest.info/china/"><link rel="icon" type="image/svg+xml" href="/brand/palimpsest-icon.svg">
{site_nav.HEAD}
{shared_style}</head>
<body class="ps ps-restricted">{navigation}<main id="main">
<section class="hero"><p>Palimpsest China evidence</p><h1>Explore China's economy and public record.</h1>
<p>Start with detailed economic releases, city housing histories, trade comparisons and public-source measurements. Each dataset carries its source, dates, downloads and coverage limits.</p></section>
<section aria-labelledby="public-title"><h2 id="public-title">Open the current public record</h2><div class="grid">
<article class="card"><p>Economic data</p><h2><a href="/china/economy/">Detailed China economic tables</a></h2><p>Industry profits, production, energy, investment, prices, business surveys and housing across 70 cities. Read attributed source figures and download the retained history.</p></article>
<article class="card"><p>Research</p><h2><a href="/china/evidence/">Economic histories and source changes</a></h2><p>Explore city-level histories, trade comparisons and dated changes in official publications.</p></article>
<article class="card"><p>Data directory</p><h2><a href="/data.html">Every dataset and its coverage</a></h2><p>Find available readings, source methods, retained history, reusable downloads and a stable citation page for every dataset.</p></article>
<article class="card"><p>Live</p><h2><a href="/news/">Evidence desk</a></h2><p>Current measurement coverage, Board state, and attributed publisher reports.</p></article>
<article class="card"><p>Publishers</p><h2><a href="/news/china/">China source index</a></h2><p>Current publisher metadata, source clocks, pagination, and durable story routes.</p></article>
<article class="card"><p>Situation</p><h2><a href="/news/china/situation/">China situation desk</a></h2><p>Publisher reports, public context, measurement links, uncertainty, and limitations.</p></article>
<article class="card"><p>Signals</p><h2><a href="/osint-china.html">OSINT signal board</a></h2><p>Every instrument's reporting state, freshness, receipt, and abstention.</p></article>
<article class="card"><p>Current brief</p><h2><a href="/china-brief.html">China brief</a></h2><p>The current measurement brief with explicit clocks and evidence boundaries.</p></article>
<article class="card"><p>Weekly</p><h2><a href="/weekly-situation.html">Weekly situation report</a></h2><p>Sealed multi-layer reporting with missingness kept visible.</p></article>
<article class="card"><p>Deletion measurement</p><h2><a href="/dashboards/ddti_observatory.html">DDTI observatory</a></h2><p>Interactive public deletion-detection evidence and its current coverage.</p></article>
<article class="card"><p>Machine data</p><h2><a href="/readings/ddti-latest.json">DDTI JSON</a></h2><p>Public machine-readable terms, receipts, clocks, and method fields.</p></article>
<article class="card"><p>Regional evidence</p><h2><a href="/belt-and-road/">Belt and Road observatory</a></h2><p>China, Pakistan, Gwadar, Balochistan, and Myanmar source ledgers and public context.</p></article>
<article class="card"><p>Recurring analysis</p><h2><a href="/belt-and-road/balochistan/analysis/">Balochistan, Gwadar and Myanmar analysis</a></h2><p>Current evidence-bound editorial editions with source ledgers, economic context, uncertainty and explicit causal limits.</p><p><a href="/belt-and-road/gwadar/analysis/">Gwadar</a> · <a href="/belt-and-road/myanmar/analysis/">Myanmar</a></p></article>
<article class="card"><p>Research</p><h2><a href="/research/china-pakistan-myanmar-bri-2026/">Deep BRI report</a></h2><p>Reviewed, non-tactical analysis with a bounded publication receipt.</p></article>
<article class="card"><p>Discovery</p><h2><a href="/.well-known/ai-catalog.json">Machine catalog</a></h2><p>Public dataset routes, formats, methods, and landing pages.</p></article>
<article class="card"><p>Corrections</p><h2><a href="/challenge.html">Challenge evidence or method</a></h2><p>Report a source, rights, freshness, interpretation, or methodology problem.</p></article>
</div></section>
<section class="notice"><h2>Restricted family status</h2><p>Values unavailable: publication restricted. This endpoint does not convert missing or restricted evidence into zero, calm, healthy, or a directional signal.</p><p><b>Endpoint:</b> <code>{html.escape(artifact_path)}</code> · <b>Input records:</b> {counts["input_records"]} · <b>Restricted:</b> {counts["restricted_records"]} · <b>Published:</b> 0</p><p><a href="/readings/china-publication-rights-latest.json">Machine-readable export status</a> · <a href="/config/china_econ_source_policy.json">Source policy</a></p></section>
</main>{site_nav.FOOT}</body></html>
""".encode("utf-8")
    return f"""<!doctype html>
<html lang="en" data-palimpsest-publication-status="restricted">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>Restricted evidence · Palimpsest</title>
{site_nav.HEAD}
{shared_style}</head>
<body class="ps ps-restricted">{navigation}<main id="main"><p>Palimpsest China evidence</p><h1>Values unavailable: publication restricted</h1>
<p>This same-path endpoint is metadata-only because the current source policy denies publication of an upstream value family.</p>
<dl><dt>Endpoint</dt><dd><code>{html.escape(artifact_path)}</code></dd>
<dt>Input records evaluated</dt><dd>{counts["input_records"]}</dd>
<dt>Restricted records</dt><dd>{counts["restricted_records"]}</dd>
<dt>Published records</dt><dd>0</dd></dl>
<p>Unavailable or restricted evidence is not zero, calm, healthy, or a directional signal.</p>
<p><a href="/readings/china-publication-rights-latest.json">Machine-readable export status</a> · <a href="/config/china_econ_source_policy.json">Source policy</a></p>
</main>{site_nav.FOOT}</body></html>
""".encode("utf-8")


def _restricted_text(status: Mapping[str, Any]) -> bytes:
    artifact_path = str(status["artifact"]["path"])
    counts = status["counts"]
    return (
        "Palimpsest publication status: restricted\n"
        "Availability: unavailable\n"
        f"Endpoint: {artifact_path}\n"
        f"Input records evaluated: {counts['input_records']}\n"
        f"Restricted records: {counts['restricted_records']}\n"
        "Published records: 0\n"
        "Unavailable or restricted evidence is not zero, calm, healthy, or a "
        "directional signal.\n"
        "Status: /readings/china-publication-rights-latest.json\n"
    ).encode("utf-8")


def _write_restricted_endpoint(
    path: Path,
    *,
    artifact_path: str,
    master_status: Mapping[str, Any],
    master_sha256: str,
    master_bytes: int,
) -> None:
    status = _status_for_artifact(master_status, artifact_path)
    if path.suffix.lower() == ".html":
        payload = _restricted_html(status)
    elif path.suffix.lower() in {".json", ".jsonl"}:
        endpoint_status = build_restricted_endpoint_status(
            master_status=master_status,
            artifact_path=artifact_path,
            master_sha256=master_sha256,
            master_bytes=master_bytes,
        )
        payload = _canonical_json(
            endpoint_status, jsonl=path.suffix.lower() == ".jsonl"
        )
    else:
        payload = _restricted_text(status)
    # This tree is an ephemeral Pages staging output. Atomic replacement keeps
    # each path all-old or all-new; a crashed job discards the tree, so forcing
    # thousands of individual files to stable storage adds no release safety.
    _atomic_write(path, payload, durable=False)


def _status_input_counts(status: Mapping[str, Any]) -> dict[str, int]:
    rows = status.get("source_decisions")
    if not isinstance(rows, list) or not rows or len(rows) > 256:
        raise PagesRightsError("publication-rights status has invalid source decisions")
    counts: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise PagesRightsError(
                "publication-rights source decision is not an object"
            )
        source_id = row.get("source_id")
        count = row.get("input_records")
        if (
            not isinstance(source_id, str)
            or re.fullmatch(r"[a-z0-9][a-z0-9_]{1,79}", source_id) is None
            or source_id in counts
            or type(count) is not int
            or count < 0
        ):
            raise PagesRightsError(
                "publication-rights source decision identity is invalid"
            )
        counts[source_id] = count
    return counts


def _status_quarantined_paths(root: Path, status: Mapping[str, Any]) -> list[str]:
    values = status.get("quarantined_paths")
    if (
        not isinstance(values, list)
        or values != sorted(set(values))
        or len(values) > MAX_QUARANTINED_PATHS
        or any(not isinstance(value, str) or not value for value in values)
    ):
        raise PagesRightsError("publication-rights quarantine list is invalid")
    for relative in values:
        path = root / relative
        if Path(relative).is_absolute() or not _within_root(root, path):
            raise PagesRightsError(
                f"publication-rights path escaped staged root: {relative}"
            )
    return values


def _validate_status_document(
    *,
    root: Path,
    status: Any,
    policy: SourcePolicy,
    artifact_path: str,
    publication_sha: str,
    verified_at: datetime,
) -> tuple[dict[str, int], list[str], datetime]:
    if not isinstance(status, dict) or not _is_restricted_document(status):
        raise PagesRightsError("publication-rights status has an invalid schema marker")
    input_counts = _status_input_counts(status)
    quarantined = _status_quarantined_paths(root, status)
    staged_at = _parse_clock(
        status.get("rights_evaluated_at"), path="rights_evaluated_at"
    )
    revision = _validated_publication_sha(publication_sha)
    if status.get("publication_sha") != revision:
        raise PagesRightsError("publication-rights status has identifier drift")
    if staged_at > verified_at:
        raise PagesRightsError("publication-rights evaluation clock is in the future")
    expected = build_restricted_status(
        root=root,
        artifact_path=artifact_path,
        publication_sha=revision,
        policy=policy,
        input_counts=input_counts,
        evaluated_at=staged_at,
        quarantined_paths=quarantined,
    )
    if status != expected:
        raise PagesRightsError(
            f"publication-rights status is not the exact policy-derived stub: {artifact_path}"
        )
    current_rows = _source_decisions(
        policy, input_counts=input_counts, evaluated_at=verified_at
    )
    current_effective = [
        (
            row["source_id"],
            row["decision"],
            row["values_allowed"],
            row["seiche_export_allowed"],
        )
        for row in current_rows
    ]
    staged_effective = [
        (
            row["source_id"],
            row["decision"],
            row["values_allowed"],
            row["seiche_export_allowed"],
        )
        for row in status["source_decisions"]
    ]
    if current_effective != staged_effective:
        raise PagesRightsError(
            "publication-rights status is stale across a policy review or expiry clock"
        )
    return input_counts, quarantined, staged_at


def _assert_policy_stable(
    policy: SourcePolicy,
    *,
    input_counts: Mapping[str, int],
    evaluated_at: datetime,
    admission_at: datetime,
) -> tuple[datetime, datetime]:
    edition = _normalize_evaluated_at(evaluated_at)
    admission = _normalize_evaluated_at(admission_at)
    if edition > admission:
        raise PagesRightsError("rights edition clock is after admission clock")

    def effective(clock: datetime) -> list[tuple[Any, ...]]:
        return [
            (
                row["source_id"],
                row["decision"],
                row["values_allowed"],
                row["seiche_export_allowed"],
            )
            for row in _source_decisions(
                policy, input_counts=input_counts, evaluated_at=clock
            )
        ]

    if effective(edition) != effective(admission):
        raise PagesRightsError(
            "rights policy changed between edition and admission clocks; create a new edition"
        )
    return edition, admission


def stage_pages_tree(
    root: Path,
    *,
    publication_sha: str,
    evaluated_at: datetime,
    admission_at: datetime,
) -> dict[str, Any]:
    """Quarantine denied-value endpoints and return the master status."""

    root = root.resolve(strict=True)
    if not root.is_dir():
        raise PagesRightsError("staged Pages root must be a directory")
    policy_path = root / POLICY_RELATIVE_PATH
    if not policy_path.is_file() or not _within_root(root, policy_path):
        raise PagesRightsError(
            "staged Pages tree lacks its in-root China source policy"
        )
    policy = load_source_policy(policy_path)
    revision = _validated_publication_sha(publication_sha)
    freshness_artifacts = _capture_pre_quarantine_freshness(root)
    input_counts = _ledger_source_counts(root)
    clock, admission = _assert_policy_stable(
        policy,
        input_counts=input_counts,
        evaluated_at=evaluated_at,
        admission_at=admission_at,
    )

    detected_paths, scanned_snapshot = _scan_denied_value_paths(
        root,
        policy=policy,
        evaluated_at=clock,
    )
    detected = set(detected_paths)
    designated = {path for path in ALWAYS_RESTRICT if (root / path).is_file()}
    quarantined = sorted(detected | designated)
    master = build_restricted_status(
        root=root,
        artifact_path=STATUS_RELATIVE_PATH.as_posix(),
        publication_sha=revision,
        policy=policy,
        input_counts=input_counts,
        evaluated_at=clock,
        quarantined_paths=quarantined,
    )
    master_payload = _canonical_json(master)
    master_sha256 = hashlib.sha256(master_payload).hexdigest()
    freshness_attestation = build_publication_freshness_attestation(
        publication_sha=revision,
        evaluated_at=clock,
        artifacts=freshness_artifacts,
        rights_status_sha256=master_sha256,
        rights_status_bytes=len(master_payload),
    )
    for relative in quarantined:
        path = root / relative
        if not _within_root(root, path):
            raise PagesRightsError(f"quarantine path escaped staged root: {relative}")
        _write_restricted_endpoint(
            path,
            artifact_path=relative,
            master_status=master,
            master_sha256=master_sha256,
            master_bytes=len(master_payload),
        )
    _atomic_write(root / STATUS_RELATIVE_PATH, master_payload, durable=False)
    _atomic_write(
        root / FRESHNESS_ATTESTATION_RELATIVE_PATH,
        _canonical_json(freshness_attestation),
        durable=False,
    )
    _reconcile_datapackage_sizes(root)
    staged_snapshot = _snapshot_public_tree(root)
    _assert_expected_staging_mutations(
        before=scanned_snapshot,
        after=staged_snapshot,
        quarantined=quarantined,
    )
    _verify_quarantined_endpoints(root=root, status=master, quarantined=quarantined)
    _verify_datapackage_sizes(root)
    return master


def _verify_quarantined_endpoints(
    *,
    root: Path,
    status: Mapping[str, Any],
    quarantined: Iterable[str],
) -> None:
    status_raw = _canonical_json(status)
    master_sha256 = hashlib.sha256(status_raw).hexdigest()
    for relative in quarantined:
        path = root / relative
        if not path.is_file() or not _within_root(root, path):
            raise PagesRightsError(f"quarantined endpoint is missing: {relative}")
        raw = _read_bounded(path)
        expected = _status_for_artifact(status, relative)
        if path.suffix.lower() == ".html":
            if raw != _restricted_html(expected):
                raise PagesRightsError(
                    f"HTML endpoint is not an exact stub: {relative}"
                )
        elif path.suffix.lower() in {".json", ".jsonl"}:
            endpoint_documents = _json_documents(path, raw)
            if len(endpoint_documents) != 1:
                raise PagesRightsError(f"machine endpoint is not singular: {relative}")
            expected_endpoint = build_restricted_endpoint_status(
                master_status=status,
                artifact_path=relative,
                master_sha256=master_sha256,
                master_bytes=len(status_raw),
            )
            if raw != _canonical_json(
                expected_endpoint, jsonl=path.suffix.lower() == ".jsonl"
            ):
                raise PagesRightsError(f"machine endpoint is not exact: {relative}")
        elif raw != _restricted_text(expected):
            raise PagesRightsError(f"text endpoint is not an exact stub: {relative}")


def verify_staged_tree(
    root: Path,
    *,
    publication_sha: str,
    evaluated_at: datetime,
    admission_at: datetime,
    recursive_scan: bool = True,
) -> dict[str, Any]:
    """Verify the staged status contract and recursive no-leak invariant."""

    root = root.resolve(strict=True)
    status_path = root / STATUS_RELATIVE_PATH
    if not status_path.is_file() or not _within_root(root, status_path):
        raise PagesRightsError("staged Pages tree lacks publication-rights status")
    revision = _validated_publication_sha(publication_sha)
    edition = _normalize_evaluated_at(evaluated_at)
    verified_at = _normalize_evaluated_at(admission_at)
    if edition > verified_at:
        raise PagesRightsError("rights edition clock is after admission clock")
    status_raw = _read_bounded(status_path)
    documents = _json_documents(status_path, status_raw)
    if len(documents) != 1:
        raise PagesRightsError("publication-rights status must contain one document")
    status = documents[0]
    policy = load_source_policy(root / POLICY_RELATIVE_PATH)
    _assert_policy_stable(
        policy,
        input_counts=_status_input_counts(status),
        evaluated_at=edition,
        admission_at=verified_at,
    )
    input_counts, quarantined, staged_at = _validate_status_document(
        root=root,
        status=status,
        policy=policy,
        artifact_path=STATUS_RELATIVE_PATH.as_posix(),
        publication_sha=revision,
        verified_at=verified_at,
    )
    if staged_at != edition:
        raise PagesRightsError("publication-rights edition clock has drifted")
    if status_raw != _canonical_json(status):
        raise PagesRightsError("publication-rights status is not canonical JSON")
    _verify_publication_freshness_attestation(
        root=root,
        publication_sha=revision,
        evaluated_at=staged_at,
        rights_status_raw=status_raw,
    )
    _verify_datapackage_sizes(root)
    master_sha256 = hashlib.sha256(status_raw).hexdigest()
    required = {path for path in ALWAYS_RESTRICT if (root / path).is_file()}
    if not required.issubset(quarantined):
        raise PagesRightsError("publication-rights status omits a designated endpoint")
    if recursive_scan:
        remaining = find_denied_value_paths(
            root,
            policy=policy,
            evaluated_at=verified_at,
        )
        if remaining:
            raise PagesRightsError(
                "denied China values remain: " + ", ".join(remaining)
            )
    _verify_quarantined_endpoints(
        root=root,
        status=status,
        quarantined=quarantined,
    )
    return status


def build_release_receipt(
    *,
    root: Path,
    status: Mapping[str, Any],
    publication_sha: str,
    evaluated_at: datetime,
    admission_at: datetime,
) -> dict[str, Any]:
    """Bind the deterministic public status to one admission observation."""

    root = root.resolve(strict=True)
    revision = _validated_publication_sha(publication_sha)
    edition = _normalize_evaluated_at(evaluated_at)
    admission = _normalize_evaluated_at(admission_at)
    if edition > admission:
        raise PagesRightsError("rights edition clock is after admission clock")
    if status.get("publication_sha") != revision:
        raise PagesRightsError("publication-rights status has identifier drift")
    if status.get("rights_evaluated_at") != _clock_text(edition):
        raise PagesRightsError("publication-rights edition clock has drifted")
    status_raw = _canonical_json(status)
    policy_raw = _read_bounded(root / POLICY_RELATIVE_PATH)
    policy = status.get("policy")
    if not isinstance(policy, dict):
        raise PagesRightsError("publication-rights status lacks policy identity")
    if policy.get("sha256") != hashlib.sha256(policy_raw).hexdigest():
        raise PagesRightsError("publication-rights policy digest has drifted")
    decisions = status.get("source_decisions")
    if not isinstance(decisions, list):
        raise PagesRightsError("publication-rights status lacks source decisions")
    decisions_raw = json.dumps(
        decisions, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    freshness_attestation = _verify_publication_freshness_attestation(
        root=root,
        publication_sha=revision,
        evaluated_at=edition,
        rights_status_raw=status_raw,
    )
    # Hash the exact canonical bytes already validated above. Reading the path
    # again would create a needless time-of-check/time-of-use window between
    # validation and sealing the out-of-tree receipt.
    attestation_raw = _canonical_json(freshness_attestation)
    public_tree = _public_tree_proof(_snapshot_public_tree(root))
    return {
        "schema_version": RELEASE_RECEIPT_SCHEMA,
        "publication_sha": revision,
        "edition_clock": _clock_text(edition),
        "admission_clock": _clock_text(admission),
        "status": {
            "path": STATUS_RELATIVE_PATH.as_posix(),
            "sha256": hashlib.sha256(status_raw).hexdigest(),
            "bytes": len(status_raw),
        },
        "policy": {
            "path": POLICY_RELATIVE_PATH.as_posix(),
            "sha256": hashlib.sha256(policy_raw).hexdigest(),
            "bytes": len(policy_raw),
        },
        "freshness_attestation": {
            "path": FRESHNESS_ATTESTATION_RELATIVE_PATH.as_posix(),
            "sha256": hashlib.sha256(attestation_raw).hexdigest(),
            "bytes": len(attestation_raw),
        },
        "public_tree": public_tree,
        "effective_decisions_sha256": hashlib.sha256(decisions_raw).hexdigest(),
    }


def write_release_receipt(
    receipt_path: Path,
    *,
    root: Path,
    status: Mapping[str, Any],
    publication_sha: str,
    evaluated_at: datetime,
    admission_at: datetime,
) -> dict[str, Any]:
    receipt = build_release_receipt(
        root=root,
        status=status,
        publication_sha=publication_sha,
        evaluated_at=evaluated_at,
        admission_at=admission_at,
    )
    _atomic_write(receipt_path, _canonical_json(receipt))
    return receipt


def verify_release_receipt(
    receipt_path: Path,
    *,
    root: Path,
    status: Mapping[str, Any],
    publication_sha: str,
    evaluated_at: datetime,
    admission_at: datetime,
) -> dict[str, Any]:
    if receipt_path.is_symlink() or not receipt_path.is_file():
        raise PagesRightsError("Pages rights release receipt is missing or unsafe")
    raw = _read_bounded(receipt_path)
    documents = _json_documents(receipt_path, raw)
    if len(documents) != 1 or not isinstance(documents[0], dict):
        raise PagesRightsError("Pages rights release receipt must be one object")
    receipt = documents[0]
    expected = build_release_receipt(
        root=root,
        status=status,
        publication_sha=publication_sha,
        evaluated_at=evaluated_at,
        admission_at=admission_at,
    )
    if receipt != expected or raw != _canonical_json(expected):
        raise PagesRightsError("Pages rights release receipt has drifted")
    return receipt


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="staged Pages tree")
    parser.add_argument("--publication-sha", required=True)
    parser.add_argument("--evaluated-at", required=True)
    parser.add_argument("--admission-at", required=True)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify an already staged tree without writing",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        evaluated_at = _parse_clock(args.evaluated_at, path="--evaluated-at")
        admission_at = _parse_clock(args.admission_at, path="--admission-at")
        receipt_path = args.receipt.resolve(strict=False)
        root = args.root.resolve(strict=True)
        if _within_root(root, receipt_path):
            raise PagesRightsError(
                "release receipt must remain outside the public tree"
            )
        if args.check:
            status = verify_staged_tree(
                root,
                publication_sha=args.publication_sha,
                evaluated_at=evaluated_at,
                admission_at=admission_at,
                recursive_scan=False,
            )
            verify_release_receipt(
                receipt_path,
                root=root,
                status=status,
                publication_sha=args.publication_sha,
                evaluated_at=evaluated_at,
                admission_at=admission_at,
            )
        else:
            status = stage_pages_tree(
                root,
                publication_sha=args.publication_sha,
                evaluated_at=evaluated_at,
                admission_at=admission_at,
            )
            write_release_receipt(
                receipt_path,
                root=root,
                status=status,
                publication_sha=args.publication_sha,
                evaluated_at=evaluated_at,
                admission_at=admission_at,
            )
    except (
        PagesRightsError,
        OSError,
        ValueError,
        TypeError,
        json.JSONDecodeError,
    ) as exc:
        print(f"pages-rights-gate refused: {exc}")
        return 2
    counts = status["counts"]
    print(
        "pages-rights-gate: restricted "
        f"artifacts={counts['quarantined_artifacts']} "
        f"input_records={counts['input_records']} published_records=0"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "ALWAYS_RESTRICT",
    "FRESHNESS_ATTESTATION_RELATIVE_PATH",
    "FRESHNESS_ATTESTATION_SCHEMA",
    "PagesRightsError",
    "STATUS_RELATIVE_PATH",
    "STATUS_SCHEMA",
    "RELEASE_RECEIPT_SCHEMA",
    "build_release_receipt",
    "build_publication_freshness_attestation",
    "build_restricted_status",
    "find_denied_value_paths",
    "stage_pages_tree",
    "verify_release_receipt",
    "verify_staged_tree",
    "write_release_receipt",
]
