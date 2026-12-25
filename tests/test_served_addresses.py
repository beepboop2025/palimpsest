"""Search engines are shown the host production serves, never the apex that only redirects to it."""
from __future__ import annotations

from pathlib import Path
import re
from xml.etree import ElementTree as ET

import pytest

from scripts import build_newsroom, site_nav

ROOT = Path(__file__).resolve().parents[1]
COMMITTED_SITEMAPS = ("sitemap.xml", "evals/sitemap.xml", "journal/sitemap.xml", "china/sitemap.xml")
# Published records quote the fingerprint of these pages, or of the script that writes the second one,
# so their bytes stay as they were published.
CITED_BY_FINGERPRINT = {
    "readings/eval-registry.html",
    "readings/generative-firewall-index.html",
    "research/china-pakistan-myanmar-bri-2026/index.html",
}


def _locations(name: str) -> list[str]:
    tree = ET.parse(ROOT / name)
    return [node.text for node in tree.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]


def test_robots_declares_every_sitemap_on_the_served_host():
    robots = (ROOT / "robots.txt").read_text(encoding="utf-8")
    declared = re.findall(r"^Sitemap: (\S+)$", robots, re.M)
    assert declared == [
        f"{site_nav.WEB_ORIGIN}/{name}"
        for name in ("sitemap.xml", "news/sitemap.xml", "evals/sitemap.xml", "journal/sitemap.xml",
                     "china/sitemap.xml", "datasets/sitemap.xml")
    ]


@pytest.mark.parametrize("name", COMMITTED_SITEMAPS)
def test_a_sitemap_lists_only_its_own_host_and_pages_that_name_themselves(name):
    locations = _locations(name)
    assert locations and len(locations) == len(set(locations))
    checked = 0
    for url in locations:
        assert url.startswith(f"{site_nav.WEB_ORIGIN}/")
        route = url.removeprefix(f"{site_nav.WEB_ORIGIN}/")
        relative = f"{route}index.html" if route == "" or route.endswith("/") else route
        # The host renders the newsroom from its own evidence; the committed copy is an old snapshot.
        if not relative.endswith(".html") or relative.startswith("news/") or relative in CITED_BY_FINGERPRINT:
            continue
        page = (ROOT / relative).read_text(encoding="utf-8")
        assert re.findall(r'<link rel="canonical" href="([^"]+)"', page) == [url], relative
        assert set(re.findall(r'<meta property="og:url" content="([^"]+)"', page)) <= {url}, relative
        checked += 1
    assert checked


def test_newsroom_pages_and_sitemaps_are_written_with_the_served_address():
    head = build_newsroom._head(title="Title", description="Text", page_type="article", json_ld={},
                                canonical=f"{build_newsroom.SITE}/news/example/")
    served = f"{site_nav.WEB_ORIGIN}/news/example/"
    assert f'<link rel="canonical" href="{served}">' in head
    assert f'<meta property="og:url" content="{served}">' in head
    row = "<url><loc>{}/news/example/</loc></url>"
    assert site_nav.web_sitemap(row.format(build_newsroom.SITE)) == row.format(site_nav.WEB_ORIGIN)
    # Records elsewhere, and addresses already served, are left as they are.
    for other in ("https://example.org/a/", served, "https://palimpsest.info.example.org/"):
        assert site_nav.web_address(other) == other


def test_numbered_archive_pages_are_recognised_from_before_and_after_the_change():
    relative = Path("news/wire/page/2/index.html")

    def page(canonical_origin: str, share_origin: str) -> bytes:
        return f"""<!doctype html>
<html lang="en"><head>
<meta name="author" content="Palimpsest Observatory">
<link rel="canonical" href="{canonical_origin}/news/wire/page/2/">
<meta property="og:url" content="{share_origin}/news/wire/page/2/">
</head><body class="ps newsroom-page newsroom-page--archive">Generated archive page</body></html>
""".encode()

    apex, served = site_nav.APEX_ORIGIN, site_nav.WEB_ORIGIN
    for origin in (apex, served):
        assert build_newsroom._generated_pagination_page(page(origin, origin), relative=relative)
    for pair in ((apex, served), (served, apex), ("https://example.org", "https://example.org")):
        assert not build_newsroom._generated_pagination_page(page(*pair), relative=relative)
