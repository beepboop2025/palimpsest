"""End-to-end static-rendering contract for the composite evidence wire."""

from __future__ import annotations

import copy
import json
import math
import re
import shutil
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import pytest

from core import event_analysis, newsroom, newswire
from scripts import build_newsroom, stage_pages_rights


ROOT = Path(__file__).resolve().parent.parent
EVENT_ID = re.compile(r'class="nw-card__link" href="/news/wire/(event-[0-9a-f]{24})/"')


class _HeadingProbe(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.h1_count = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "h1":
            self.h1_count += 1


def _one_h1(document: bytes) -> bool:
    probe = _HeadingProbe()
    probe.feed(document.decode("utf-8"))
    return probe.h1_count == 1


@pytest.fixture(scope="module")
def publication():
    feed = newsroom.build_news_feed(
        ROOT / "readings/osint-china-latest.json", ROOT / "config/newsroom.json"
    )
    wire = newswire.strict_json_loads(
        (ROOT / "readings/newswire-latest.json").read_bytes(), label="newswire"
    )
    pulse = newswire.strict_json_loads(
        (ROOT / "readings/china-economic-pulse-latest.json").read_bytes(),
        label="economic pulse",
    )
    outputs = build_newsroom.build_outputs(feed, wire=wire, pulse=pulse)
    return feed, wire, pulse, outputs


def test_public_value_policy_uses_the_bounded_feed_clock_and_fails_closed(
    tmp_path: Path,
) -> None:
    policy = json.loads(
        (ROOT / "config/china_econ_source_policy.json").read_text(encoding="utf-8")
    )
    for row in policy["sources"]:
        if row["source_id"] in build_newsroom._REQUIRED_PUBLIC_VALUE_SOURCE_IDS:
            row.update(
                {
                    "decision": "allow",
                    "values_allowed": True,
                    "reviewed_at": "2026-08-01T00:00:00Z",
                    "expires_at": "2026-09-01T00:00:00Z",
                }
            )
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(policy), encoding="utf-8")

    assert not build_newsroom._china_public_values_denied(
        "2026-08-31T23:59:59Z", policy_path=path
    )
    assert build_newsroom._china_public_values_denied(
        "2026-09-01T00:00:00Z", policy_path=path
    )
    policy["sources"] = [
        row for row in policy["sources"] if row["source_id"] != "chinamoney"
    ]
    path.write_text(json.dumps(policy), encoding="utf-8")
    assert build_newsroom._china_public_values_denied(
        "2026-08-31T23:59:59Z", policy_path=path
    )


def test_rights_projection_changes_exactly_eight_stories_and_preserves_identity() -> (
    None
):
    feed = newsroom.build_news_feed(
        ROOT / "readings/osint-china-latest.json", ROOT / "config/newsroom.json"
    )
    projected = build_newsroom._rights_safe_newsroom_feed(feed)
    originals = {story["signal_id"]: story for story in feed["stories"]}
    public = {story["signal_id"]: story for story in projected["stories"]}
    changed = {
        signal_id
        for signal_id in originals
        if originals[signal_id] != public[signal_id]
    }

    assert changed == build_newsroom._RIGHTS_SAFE_PROJECTION_SIGNAL_IDS
    assert len(originals) - len(changed) == 31
    identity_fields = {
        "id",
        "slug",
        "url",
        "signal_id",
        "section",
        "order",
        "type",
        "priority",
    }
    projected_sidecars: set[Path] = set()
    for signal_id in changed:
        before = originals[signal_id]
        after = public[signal_id]
        assert {key: after[key] for key in identity_fields} == {
            key: before[key] for key in identity_fields
        }
        assert after["status"] == "degraded"
        assert after["metric"] == {
            "label": None,
            "value": None,
            "unit": None,
            "denominator": {"label": None, "value": None},
        }
        assert after["evidence"] == {
            "url": build_newsroom._PUBLIC_RIGHTS_EVIDENCE_URL,
            "input": {
                "filename": before["evidence"]["input"]["filename"],
                "sha256": None,
                "bytes": None,
            },
            "source_timestamp": None,
        }
        assert after["published_at"] == feed["generated_at"]
        assert after["modified_at"] == feed["generated_at"]
        assert after["claim_fingerprint"].startswith("sha256:")
        assert after == build_newsroom._rights_safe_story(
            before, publication_at=feed["generated_at"]
        )
        projected_sidecars.add(
            build_newsroom.instrument_analysis_model.reading_analysis_relpath(after)
        )
    assert len(projected_sidecars) == len(changed)


def test_renderer_desk_vocabulary_matches_the_strict_wire_contract(publication) -> None:
    _feed, wire, _pulse, _outputs = publication
    expected = {
        "economy",
        "politics",
        "rights",
        "security",
        "censorship",
        "connectivity",
        "technology",
    }
    schema = json.loads((ROOT / "protocol/newswire-v1.schema.json").read_text())

    assert set(build_newsroom.EVENT_DESKS) == expected
    assert set(schema["$defs"]["desk"]["enum"]) == expected
    assert {event["desk"] for event in wire["events"]} <= expected


def test_home_is_bounded_but_keeps_economic_and_accountability_context(
    publication,
) -> None:
    feed, wire, pulse, outputs = publication
    page = outputs[Path("news/index.html")]
    text = page.decode("utf-8")
    cards = EVENT_ID.findall(text)

    assert _one_h1(page)
    assert build_newsroom.HOME_EVENTS_PER_DESK == 5
    assert len(cards) == len(set(cards))
    assert len(cards) <= build_newsroom.HOME_EVENTS_PER_DESK * len(
        build_newsroom.EVENT_DESKS
    )
    assert wire["events"][0]["headline"] in text or any(
        event["headline"] in text for event in wire["events"] if event["lead"]
    )
    assert pulse["economic_state"]["claim"] not in text
    assert "No validated economic pulse was published" in text
    projected = json.loads(outputs[Path("readings/newsroom-latest.json")])
    measurement_count, availability_count = build_newsroom._instrument_record_counts(
        projected
    )
    assert feed["n_stories"] == 39
    assert measurement_count + availability_count == feed["n_stories"]
    assert f"{measurement_count} measurements" in text
    assert f"{availability_count} availability notices" in text
    assert "Instrument results first. Source reports clearly labeled." in text
    assert "This is not a replacement newspaper." in text
    assert "Edition generated" in text
    assert (
        f"<strong>{measurement_count}</strong> measurements · "
        f"<strong>{availability_count}</strong> availability notices in this edition"
    ) in text
    assert "More instrument records in this edition" in text
    assert "Measurements-only RSS" not in text
    assert "Current edition" not in text
    assert "measurements live" not in text


def test_denied_publication_is_availability_only_across_every_newsroom_format(
    publication,
) -> None:
    feed, wire, pulse, outputs = publication
    projected = json.loads(outputs[Path("readings/newsroom-latest.json")])
    stories = {story["signal_id"]: story for story in projected["stories"]}
    restricted_ids = build_newsroom._RIGHTS_SAFE_PROJECTION_SIGNAL_IDS
    measurement_count, availability_count = build_newsroom._instrument_record_counts(
        projected
    )

    assert (
        pulse["economic_state"]["claim"]
        not in outputs[Path("news/index.html")].decode()
    )
    assert Path("news/economy/index.html") in outputs
    unavailable_analysis = outputs[Path("news/china/analysis/index.html")].decode()
    assert "public finding unavailable" in unavailable_analysis
    assert "Unavailable is not zero" in unavailable_analysis
    assert "china-censorship-analysis-latest.json" not in unavailable_analysis
    assert Path("readings/china-censorship-analysis-latest.json") not in outputs
    assert len(stories) == feed["n_stories"]
    for signal_id in restricted_ids:
        story = stories[signal_id]
        base = Path("news") / story["slug"]
        assert json.loads(outputs[base / "story.json"]) == story
        analysis = json.loads(outputs[base / "analysis.json"])
        assert analysis["status"] == "degraded"
        assert analysis["disposition"] == "availability-brief"
        assert analysis["key_numbers"][0]["value"] == "withheld"
        assert analysis["evidence"][0]["input_sha256"] is None
        assert analysis["evidence"][0]["source_timestamp"] is None

    mixed = json.loads(outputs[Path("news/feed.json")])
    assert len(mixed["items"]) == feed["n_stories"] + wire["n_events"]
    assert mixed["title"] == "Palimpsest source index + instrument records"
    assert (
        f"{measurement_count} Palimpsest measurements and {availability_count} "
        "availability notices"
    ) in mixed["description"]
    assert all(len(item["tags"]) == len(set(item["tags"])) for item in mixed["items"])
    instrument_items = {
        next(tag for tag in item["tags"] if tag in stories): item
        for item in mixed["items"]
        if item["_palimpsest"]["kind"]
        in {"instrument_measurement", "instrument_availability"}
    }
    for signal_id in restricted_ids:
        item = instrument_items[signal_id]
        assert item["title"].startswith("[Palimpsest availability] ")
        assert item["tags"][0] == "palimpsest-availability"
        assert item["_palimpsest"] == {
            "kind": "instrument_availability",
            "revision_id": item["_palimpsest"]["revision_id"],
            "signal_id": signal_id,
            "publication_disposition": "rights-restricted-availability-v1",
            "value_state": "withheld",
            "verification_status": "public_value_unavailable",
        }
        assert item["external_url"] == build_newsroom._PUBLIC_RIGHTS_EVIDENCE_URL
        assert item["attachments"] == [
            {
                "url": build_newsroom._PUBLIC_RIGHTS_EVIDENCE_URL,
                "mime_type": "application/json",
                "title": build_newsroom._PUBLIC_RIGHTS_EVIDENCE_FILENAME,
            }
        ]

    ordinary_availability_id = next(
        signal_id
        for signal_id, story in stories.items()
        if signal_id not in restricted_ids
        and build_newsroom._is_availability_story(story)
    )
    ordinary_item = instrument_items[ordinary_availability_id]
    assert ordinary_item["title"].startswith("[Palimpsest availability] ")
    assert ordinary_item["tags"][0] == "palimpsest-availability"
    assert ordinary_item["_palimpsest"] == {
        "kind": "instrument_availability",
        "revision_id": ordinary_item["_palimpsest"]["revision_id"],
        "verification_status": "current_result_unavailable",
    }

    home = outputs[Path("news/index.html")].decode()
    assert 'data-palimpsest-kind="instrument-availability"' in home
    assert 'data-publication-disposition="rights-restricted-availability-v1"' in home
    assert "Public value unavailable" in home
    assert "Not zero; no current result is published." in home
    rss = outputs[Path("news/instruments/feed.xml")].decode()
    assert "<title>Palimpsest instrument records</title>" in rss
    assert (
        f"{measurement_count} Palimpsest measurements and {availability_count} "
        "explicit no-result availability notices"
    ) in rss
    assert "[Palimpsest availability]" in rss
    assert "<palimpsest:kind>instrument_availability</palimpsest:kind>" in rss
    assert "rights-restricted-availability-v1" in rss

    china_feed = json.loads(outputs[Path("news/china/feed.json")])
    assert china_feed["items"]
    assert all(
        item["attachments"][-1]["url"].endswith("/story.json")
        and not item["attachments"][-1]["url"].endswith("/analysis.json")
        for item in china_feed["items"]
    )


def _materialize_rights_stage_fixture(
    root: Path, outputs: dict[Path, bytes], projected: dict
) -> set[Path]:
    selected = {
        Path("readings/newsroom-latest.json"),
        Path("news/index.html"),
        Path("news/feed.json"),
        Path("news/feed.xml"),
        Path("news/instruments/feed.json"),
        Path("news/instruments/feed.xml"),
    }
    for story in projected["stories"]:
        if story["signal_id"] not in build_newsroom._RIGHTS_SAFE_PROJECTION_SIGNAL_IDS:
            continue
        base = Path("news") / story["slug"]
        selected.update(
            {base / "index.html", base / "story.json", base / "analysis.json"}
        )
    fixture_paths = selected | {Path("news/economy/index.html")}
    for relative in fixture_paths:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(outputs[relative])
    policy = root / stage_pages_rights.POLICY_RELATIVE_PATH
    policy.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / stage_pages_rights.POLICY_RELATIVE_PATH, policy)
    for relative in (
        stage_pages_rights.NEWSWIRE_RELATIVE_PATH,
        stage_pages_rights.CHINA_SITUATION_RELATIVE_PATH,
    ):
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)
    return selected


def _rights_stage_clock(root: Path, projected: dict) -> datetime:
    clocks = [projected["generated_at"]]
    for relative in (
        stage_pages_rights.NEWSWIRE_RELATIVE_PATH,
        stage_pages_rights.CHINA_SITUATION_RELATIVE_PATH,
    ):
        document = json.loads((root / relative).read_bytes())
        clocks.append(document["generated_at"])
    parsed = [
        datetime.fromisoformat(clock.replace("Z", "+00:00")).astimezone(UTC)
        for clock in clocks
    ]
    return max(parsed)


def test_rendered_availability_survives_the_actual_rights_stage_byte_for_byte(
    publication, tmp_path: Path
) -> None:
    _feed, _wire, _pulse, outputs = publication
    projected = json.loads(outputs[Path("readings/newsroom-latest.json")])
    selected = _materialize_rights_stage_fixture(tmp_path, outputs, projected)
    before = {relative: (tmp_path / relative).read_bytes() for relative in selected}
    clock = _rights_stage_clock(tmp_path, projected)

    status = stage_pages_rights.stage_pages_tree(
        tmp_path,
        publication_sha="a" * 40,
        evaluated_at=clock,
        admission_at=clock,
    )

    assert selected.isdisjoint(Path(path) for path in status["quarantined_paths"])
    assert "news/economy/index.html" in status["quarantined_paths"]
    assert {relative: (tmp_path / relative).read_bytes() for relative in selected} == before
    assert (
        stage_pages_rights.verify_staged_tree(
            tmp_path,
            publication_sha="a" * 40,
            evaluated_at=clock,
            admission_at=clock,
        )
        == status
    )


def test_rights_stage_quarantines_a_value_added_to_an_availability_story(
    publication, tmp_path: Path
) -> None:
    _feed, _wire, _pulse, outputs = publication
    projected = json.loads(outputs[Path("readings/newsroom-latest.json")])
    selected = _materialize_rights_stage_fixture(tmp_path, outputs, projected)
    story = next(
        item
        for item in projected["stories"]
        if item["signal_id"] == "board-alarm"
    )
    relative = Path("news") / story["slug"] / "story.json"
    mutated = json.loads((tmp_path / relative).read_bytes())
    mutated["metric"]["value"] = 3.2
    (tmp_path / relative).write_text(json.dumps(mutated) + "\n", encoding="utf-8")
    clock = _rights_stage_clock(tmp_path, projected)

    status = stage_pages_rights.stage_pages_tree(
        tmp_path,
        publication_sha="b" * 40,
        evaluated_at=clock,
        admission_at=clock,
    )

    assert relative.as_posix() in status["quarantined_paths"]
    assert "news/economy/index.html" in status["quarantined_paths"]
    assert selected - {relative} == {
        path for path in selected if path.as_posix() not in status["quarantined_paths"]
    }


def test_lead_selection_prefers_evidence_then_explicit_release_then_recency() -> None:
    def event(event_id: str, strength: str, headline: str, updated: str):
        return {
            "event_id": event_id,
            "lead": True,
            "evidence_strength": strength,
            "headline": headline,
            "updated_at": updated,
            "evidence_groups": [{"group_id": event_id}],
        }

    latest_ceremony = event(
        "event-000000000000000000000001",
        "single-primary-source",
        "Official visits a regional office",
        "2026-08-11T12:00:00Z",
    )
    older_release = event(
        "event-000000000000000000000002",
        "single-primary-source",
        "Exchange Fund Bills tender results",
        "2026-08-11T11:00:00Z",
    )
    corroborated = event(
        "event-000000000000000000000003",
        "primary-corroborated",
        "Independent sources publish a policy record",
        "2026-08-11T10:00:00Z",
    )
    corroborated["evidence_groups"].append({"group_id": "independent"})

    assert build_newsroom._select_lead([latest_ceremony, older_release]) is older_release
    assert build_newsroom._select_lead(
        [latest_ceremony, older_release, corroborated]
    ) is corroborated


def test_paginated_wire_accounts_for_every_current_dossier_exactly_once(publication) -> None:
    _feed, wire, _pulse, outputs = publication
    n_pages = math.ceil(wire["n_events"] / build_newsroom.WIRE_PAGE_SIZE)
    page_paths = [Path("news/wire/index.html")] + [
        Path("news/wire/page") / str(page) / "index.html"
        for page in range(2, n_pages + 1)
    ]
    observed: list[str] = []
    for path in page_paths:
        assert path in outputs
        assert _one_h1(outputs[path])
        observed.extend(EVENT_ID.findall(outputs[path].decode("utf-8")))

    assert len(observed) == wire["n_events"]
    assert len(observed) == len(set(observed))
    assert set(observed) == {event["event_id"] for event in wire["events"]}
    sitemap = outputs[Path("news/sitemap.xml")].decode("utf-8")
    for page in range(2, n_pages + 1):
        assert f"https://www.palimpsest.info/news/wire/page/{page}/" in sitemap


def test_every_event_has_a_human_page_current_json_and_immutable_revision(publication) -> None:
    feed, wire, _pulse, outputs = publication
    for event in wire["events"]:
        base = Path("news/wire") / event["event_id"]
        page = outputs[base / "index.html"]
        text = page.decode("utf-8")
        assert _one_h1(page)
        assert not re.search(r"(?m)^[ \t]+$", text)
        assert "Evidence matrix" in text
        assert "Palimpsest addition" in text
        assert "What Palimpsest adds to this source report" in text
        assert "Publisher reports · attributed, not adopted" in text
        assert "What this dossier cannot establish" in text
        assert "cannot establish cause" in text
        assert json.loads(outputs[base / "story.json"]) == event
        revision = json.loads(
            outputs[base / "revisions" / f"{event['version_id']}.json"]
        )
        # The mutable head's mutation label changes from new/updated to
        # unchanged on later pulls. Immutable revision bytes retain the label
        # they had when first published; every content-identified field must
        # still be exactly equal.
        assert {
            key: value for key, value in revision.items() if key != "mutation"
        } == {
            key: value for key, value in event.items() if key != "mutation"
        }
        assert revision["mutation"]["kind"] in {"new", "updated", "unchanged"}
        analysis = json.loads(outputs[base / "analysis.json"])
        event_analysis.validate_event_analysis(analysis, event=event)
        assert json.loads(
            outputs[
                base
                / "analysis"
                / "revisions"
                / f"{analysis['analysis_id']}.json"
            ]
        ) == analysis
        assert "Palimpsest addition JSON" in text

    # Existing instrument briefs remain first-class and revision-addressable.
    for story in feed["stories"]:
        base = Path("news") / story["slug"]
        assert base / "index.html" in outputs
        assert any(
            path.parent.parent == base and path.name.endswith(".json")
            for path in outputs if "revisions" in path.parts
        )


def test_event_analysis_revision_bytes_cannot_be_overwritten(
    publication, tmp_path: Path
) -> None:
    _feed, _wire, _pulse, outputs = publication
    revision = next(
        path
        for path in outputs
        if len(path.parts) == 6
        and path.parts[:2] == ("news", "wire")
        and path.parts[3:5] == ("analysis", "revisions")
    )
    build_newsroom.publish({revision: outputs[revision]}, root=tmp_path)

    with pytest.raises(newsroom.NewsroomError, match="refusing to overwrite immutable"):
        build_newsroom.publish({revision: b'{"rewritten":true}\n'}, root=tmp_path)
    assert (tmp_path / revision).read_bytes() == outputs[revision]


def test_hostile_feed_text_stays_text_in_html_and_json_ld(publication) -> None:
    feed, wire, _pulse, _outputs = publication
    event = copy.deepcopy(wire["events"][0])
    hostile = '</script><script>alert("wire")</script>'
    event["headline"] = hostile
    event["dek"] = hostile
    event["reported_facts"][0]["statement"] = hostile
    event["evidence_refs"][0]["title"] = hostile

    rendered = build_newsroom.render_event(event, wire=wire, feed=feed)

    assert '<script>alert("wire")</script>' not in rendered
    assert "&lt;/script&gt;&lt;script&gt;alert" in rendered
    assert "\\u003c/script\\u003e\\u003cscript\\u003ealert" in rendered
    assert "innerHTML" not in rendered


def test_chinese_feed_text_has_script_specific_language_metadata(publication) -> None:
    feed, wire, _pulse, _outputs = publication
    copied_wire = copy.deepcopy(wire)
    event = copy.deepcopy(copied_wire["events"][0])
    headline = "中國經濟證據更新"
    dek = "這份摘要保留來源、時間和限制。"
    event["headline"] = headline
    event["dek"] = dek
    event["reported_facts"][0]["statement"] = dek
    event["evidence_refs"][0]["source_id"] = "bbc-chinese"
    event["evidence_refs"][0]["title"] = headline
    item_id = event["evidence_refs"][0]["item_id"]
    next(item for item in copied_wire["items"] if item["item_id"] == item_id)[
        "excerpt"
    ] = dek

    rendered = build_newsroom.render_event(event, wire=copied_wire, feed=feed)
    card = build_newsroom._event_card(event)
    lead = build_newsroom._event_lead(event, copied_wire)

    assert f'<h1 lang="zh-Hant">{headline}</h1>' in rendered
    assert f'<p class="nw-article__dek" lang="zh-Hant">{dek}</p>' in rendered
    assert f'<span lang="zh-Hant">{headline}</span>' in rendered
    assert f'<small lang="zh-Hant">{dek}</small>' in rendered
    assert '"inLanguage":"zh-Hant"' in rendered
    assert '<h3 lang="zh-Hant">' in card
    assert '<h2 id="source-index-headline" lang="zh-Hant">' in lead


def test_language_inference_does_not_mislabel_english_translation() -> None:
    assert (
        build_newsroom._text_language(
            "English translation from a Chinese desk", source_id="bbc-chinese"
        )
        == "en"
    )
    assert build_newsroom._text_language("中文", source_id="unknown-desk") == "zh"


def test_dense_tables_are_named_keyboard_scroll_regions(publication) -> None:
    _feed, wire, _pulse, outputs = publication
    event_path = Path("news/wire") / wire["events"][0]["event_id"] / "index.html"
    event_page = outputs[event_path].decode("utf-8")
    economy_page = outputs[Path("news/economy/index.html")].decode("utf-8")

    assert (
        'class="nw-table-wrap" role="region" tabindex="0" '
        'aria-labelledby="matrix-title"' in event_page
    )
    assert "<caption>Evidence receipts for this dossier</caption>" in event_page
    assert event_page.count('scope="col"') >= 4
    assert "Scroll horizontally to inspect every column." in event_page
    assert (
        'class="nw-table-wrap" role="region" tabindex="0" '
        'aria-labelledby="coverage-matrix-title"' in economy_page
    )
    assert "<caption>Economic evidence collection coverage</caption>" in economy_page
    assert economy_page.count('scope="col"') >= 4


def test_economic_dataset_uses_the_canonical_google_organization(publication) -> None:
    _feed, _wire, _pulse, outputs = publication
    page = outputs[Path("news/economy/index.html")].decode("utf-8")
    match = re.search(
        r'<script type="application/ld\+json">(.*?)</script>',
        page,
        flags=re.DOTALL,
    )

    assert match is not None
    metadata = json.loads(match.group(1))
    assert metadata["@type"] == "Dataset"
    assert metadata["creator"] == build_newsroom._dataset_organization()
    catalog = json.loads(
        (ROOT / "config" / "public_data_catalog.json").read_text(encoding="utf-8")
    )
    [pulse_entry] = [
        row for row in catalog["datasets"] if row["id"] == "china-economic-pulse"
    ]
    assert metadata["license"] == pulse_entry["license"]["url"]


def test_unified_machine_feeds_have_stable_unique_dossier_ids(publication) -> None:
    feed, wire, _pulse, outputs = publication
    json_feed = json.loads(outputs[Path("news/feed.json")])
    ids = [item["id"] for item in json_feed["items"]]
    event_ids = {event["event_id"] for event in wire["events"]}

    assert len(ids) == len(set(ids)) == wire["n_events"] + feed["n_stories"]
    assert event_ids <= set(ids)
    event_items = [item for item in json_feed["items"] if item["id"] in event_ids]
    assert all(
        item["_palimpsest"]["kind"] == "publisher_source_record"
        for item in event_items
    )
    assert all(
        item["title"].startswith("[Source report]")
        or item["title"].startswith("[Corroborated source report]")
        for item in event_items
    )

    rss = ElementTree.fromstring(outputs[Path("news/feed.xml")])
    guids = [node.text for node in rss.findall("./channel/item/guid")]
    assert len(guids) == len(set(guids))
    assert event_ids <= set(guids)


def test_economic_page_abstains_and_stock_connect_keeps_hkd_units(publication) -> None:
    _feed, _wire, pulse, outputs = publication
    page = outputs[Path("news/economy/index.html")]
    text = page.decode("utf-8")
    southbound_metrics = [
        metric
        for desk in pulse["desks"]
        for metric in desk["metrics"]
        if metric["independence_group"] == "hkex_market_flows"
        and "southbound" in metric["metric_id"]
    ]

    assert _one_h1(page)
    assert pulse["economic_state"]["status"] == "warming_up"
    assert "The economic pulse abstains" in text
    assert "Prohibited shortcuts" in text
    assert southbound_metrics
    assert {metric["unit"] for metric in southbound_metrics} == {"HKD billion"}
    assert all(
        "CNY" not in metric["comparability"]["basis"]
        for metric in southbound_metrics
    )


def test_generated_manifest_is_an_exact_inventory(publication) -> None:
    _feed, _wire, _pulse, outputs = publication
    manifest = json.loads(outputs[Path("news/generated-manifest.json")])
    paths = sorted(str(path) for path in outputs)

    assert manifest["n_paths"] == len(outputs)
    assert manifest["paths"] == paths
    assert manifest["immutable_revision_paths"]
    assert all("/revisions/" in path for path in manifest["immutable_revision_paths"])
    assert set(manifest["immutable_revision_paths"]).isdisjoint(manifest["mutable_paths"])
    closure = manifest["immutable_history_closures"]
    assert len(closure) == 1
    assert closure[0]["path"] == "news/wire-history-integrity.json"
    assert closure[0]["n_revisions"] >= len(
        [path for path in manifest["immutable_revision_paths"] if path.startswith("news/wire/")]
    )
    assert len(closure[0]["history_tree_sha256"]) == 64
