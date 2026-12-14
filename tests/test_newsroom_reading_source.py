"""Reading briefs are injected into the selected source's pages, never a carried copy.

Before the newsroom runs, the publisher copies the host's copy of every tracked
top-level readings/ file over its checkout. Inside that publication snapshot a
reviewed reading page must come from the checkout's committed HEAD (the selected
source): otherwise a template change in a new source never ships, and the copy
carried forward from an earlier edition is what visitors keep seeing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from core import instrument_analysis, live_paths, newsroom
from scripts import build_newsroom


ROOT = Path(__file__).resolve().parent.parent
READING_HTML = instrument_analysis.READING_HTML
BLEEDTHROUGH = READING_HTML["bleedthrough"]
SNAPSHOT_ENV = live_paths.PUBLICATION_SNAPSHOT_ROOT_ENV
CARRIED_MARKER = "<!-- carried forward from an earlier edition -->"
# A bleedthrough page as it stood before PR #350: a demo badge, and a render()
# that draws a demo round instead of withholding it.
CARRIED_PAGE = f"""<!doctype html>
<html><body>{CARRIED_MARKER}
<main id="main" class="ps-wrap">
<div class="bt-badge" id="bt-demo-badge"><b>Demo reading</b> Illustrative output over canned inputs.</div>
</main>
<script>
function render(d) {{
  if (d.demo === true) {{ byId("bt-demo-badge").setAttribute("data-shown", ""); }}
}}
</script>
</body></html>
"""
HOST_RENDERED_PAGE = (
    "<!doctype html>\n<html><body><main id=\"main\">"
    "<p>Dashboard rendered on the host from current measurements.</p>"
    "</main></body></html>\n"
)
WITHHOLD_GUARD = re.compile(
    r"if \(d && d\.demo === true\) \{\s*"
    r'showError\(new Error\("demo round withheld: canned inputs are never shown as a reading"\)\);\s*'
    r"return;\s*\}"
)
GUARD_FIRST_IN_RENDER = re.compile(
    r"function render\(d\) \{\s*(?:/\*.*?\*/\s*)?if \(d && d\.demo === true\) \{", re.S
)
_GIT_ENVIRONMENT = {
    "GIT_AUTHOR_NAME": "Palimpsest Test",
    "GIT_AUTHOR_EMAIL": "test@palimpsest.info",
    "GIT_COMMITTER_NAME": "Palimpsest Test",
    "GIT_COMMITTER_EMAIL": "test@palimpsest.info",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "LC_ALL": "C",
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
}


def _git(repository: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        capture_output=True,
        text=True,
        env=_GIT_ENVIRONMENT,
    ).stdout.strip()


@pytest.fixture(scope="module")
def feed():
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv(SNAPSHOT_ENV, raising=False)
        document = newsroom.build_news_feed()
    assert set(READING_HTML) <= {story["signal_id"] for story in document["stories"]}
    return document


@pytest.fixture
def checkout(tmp_path):
    """A Git checkout whose HEAD, the selected source, holds this tree's pages."""

    repository = tmp_path / "checkout"
    for relative in READING_HTML.values():
        target = repository / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    _git(repository, "init", "--quiet")
    _git(repository, "add", "--all")
    _git(repository, "commit", "--quiet", "-m", "selected source")
    return repository


def _committed(repository: Path, relative: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), "show", f"HEAD:{relative.as_posix()}"],
        check=True,
        capture_output=True,
        env=_GIT_ENVIRONMENT,
    ).stdout.decode("utf-8")


def _injected(outputs, feed, signal_id: str, page: str) -> str:
    """The page with the brief the build itself published for this signal."""

    story = next(row for row in feed["stories"] if row["signal_id"] == signal_id)
    analysis = json.loads(outputs[instrument_analysis.reading_analysis_relpath(story)])
    return build_newsroom.inject_reading_analysis(page, analysis)


def _build(feed, repository: Path, monkeypatch, *, snapshot: bool = True):
    if snapshot:
        monkeypatch.setenv(SNAPSHOT_ENV, str(repository))
    else:
        monkeypatch.delenv(SNAPSHOT_ENV, raising=False)
    return build_newsroom.build_outputs(feed, archive_root=repository)


def test_snapshot_injects_into_the_selected_source_and_ignores_the_carried_copy(
    feed, checkout, monkeypatch
):
    committed = {
        relative: (checkout / relative).read_text(encoding="utf-8")
        for relative in READING_HTML.values()
    }
    for signal_id, relative in READING_HTML.items():
        carried = (
            HOST_RENDERED_PAGE
            if signal_id in build_newsroom._HOST_RENDERED_READING_HTML
            else CARRIED_PAGE
        )
        (checkout / relative).write_text(carried, encoding="utf-8")

    outputs = _build(feed, checkout, monkeypatch)

    for signal_id, relative in READING_HTML.items():
        page = outputs[relative].decode("utf-8")
        if signal_id in build_newsroom._HOST_RENDERED_READING_HTML:
            # The host renders this dashboard from current data; it stays the base.
            expected = HOST_RENDERED_PAGE
        else:
            expected = committed[relative]
            assert CARRIED_MARKER not in page
            assert "bt-demo-badge" not in page
        assert page == _injected(outputs, feed, signal_id, expected)
        assert page.count('id="instrument-analysis"') == 1


def test_a_template_change_in_the_selected_source_ships_after_injection(
    feed, checkout, monkeypatch
):
    previous = _committed(checkout, BLEEDTHROUGH)
    changed, count = re.subn(
        r"(<main\b[^>]*>)",
        r'\1\n<p id="selected-source-change">Changed in the selected source.</p>',
        previous,
        count=1,
    )
    assert count == 1
    (checkout / BLEEDTHROUGH).write_text(changed, encoding="utf-8")
    _git(checkout, "commit", "--quiet", "--all", "-m", "change the reading page")
    # The publisher then copies in the page it published from the previous source.
    (checkout / BLEEDTHROUGH).write_text(previous, encoding="utf-8")

    outputs = _build(feed, checkout, monkeypatch)
    page = outputs[BLEEDTHROUGH].decode("utf-8")

    assert page == _injected(outputs, feed, "bleedthrough", changed)
    assert page.count('id="selected-source-change"') == 1
    assert page.count('id="instrument-analysis"') == 1
    assert (
        page.index('id="selected-source-change"')
        < page.index('id="instrument-analysis"')
        < page.index("</main>")
    )


def test_the_pr_350_withhold_guard_survives_injection(
    feed, checkout, monkeypatch
):
    source = (ROOT / BLEEDTHROUGH).read_text(encoding="utf-8")
    assert WITHHOLD_GUARD.search(source) and "bt-demo-badge" not in source
    (checkout / BLEEDTHROUGH).write_text(CARRIED_PAGE, encoding="utf-8")

    page = _build(feed, checkout, monkeypatch)[BLEEDTHROUGH].decode("utf-8")

    guard = WITHHOLD_GUARD.search(page)
    assert guard is not None
    assert len(WITHHOLD_GUARD.findall(page)) == 1
    assert GUARD_FIRST_IN_RENDER.search(page)
    assert "bt-demo-badge" not in page
    assert "Demo reading" not in page
    assert CARRIED_MARKER not in page
    assert page.count('id="instrument-analysis"') == 1
    # The brief is placed inside <main>; the script holding the guard follows it.
    assert page.index('id="instrument-analysis"') < page.index("</main>") < guard.start()


def test_outside_a_publication_snapshot_the_working_tree_is_the_source(
    feed, checkout, monkeypatch
):
    edited = _committed(checkout, BLEEDTHROUGH).replace(
        "</main>", '<p id="uncommitted-edit">Local edit.</p>\n</main>', 1
    )
    (checkout / BLEEDTHROUGH).write_text(edited, encoding="utf-8")

    outputs = _build(feed, checkout, monkeypatch, snapshot=False)

    assert outputs[BLEEDTHROUGH].decode("utf-8") == _injected(
        outputs, feed, "bleedthrough", edited
    )


def test_without_an_overlay_both_paths_render_identical_outputs(
    feed, checkout, monkeypatch
):
    plain = _build(feed, checkout, monkeypatch, snapshot=False)
    snapshot = _build(feed, checkout, monkeypatch)

    assert set(READING_HTML.values()) <= set(snapshot)
    assert snapshot == plain


def test_a_page_the_selected_source_lacks_gets_no_newsroom_output(
    feed, checkout, monkeypatch
):
    _git(checkout, "rm", "--quiet", "--cached", BLEEDTHROUGH.as_posix())
    _git(checkout, "commit", "--quiet", "-m", "drop the reading page")
    (checkout / BLEEDTHROUGH).write_text(CARRIED_PAGE, encoding="utf-8")

    outputs = _build(feed, checkout, monkeypatch)

    assert BLEEDTHROUGH not in outputs
    assert READING_HTML["ooni-gfw"] in outputs


def test_a_snapshot_that_is_not_a_git_checkout_fails_closed(
    feed, tmp_path, monkeypatch
):
    plain = tmp_path / "plain"
    (plain / BLEEDTHROUGH).parent.mkdir(parents=True)
    (plain / BLEEDTHROUGH).write_text(CARRIED_PAGE, encoding="utf-8")

    with pytest.raises(newsroom.NewsroomError):
        _build(feed, plain, monkeypatch)


def test_host_rendered_reading_pages_match_the_measurement_output_contract():
    refresh = (ROOT / "ops/measurement/palimpsest-measurement-refresh").read_text(
        encoding="utf-8"
    )
    promoted = {
        path
        for line in refresh.splitlines()
        if "printf '%s\\n'" in line
        for path in re.findall(r"readings/[A-Za-z0-9._-]+\.html", line)
    }
    host_rendered = {
        signal_id
        for signal_id, relative in READING_HTML.items()
        if relative.as_posix() in promoted
    }

    assert host_rendered == build_newsroom._HOST_RENDERED_READING_HTML
