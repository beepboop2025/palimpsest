"""Archive pages stay recognised whichever of the site's two hosts their address names."""
from __future__ import annotations

from pathlib import Path

from scripts import build_newsroom, site_nav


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
