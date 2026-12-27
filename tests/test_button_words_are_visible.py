"""A solid button must not get the colour of its own ground: until December 2026 it was blue on blue."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = re.sub(r"/\*.*?\*/", "", (ROOT / "assets/workspace.css").read_text(encoding="utf-8"), flags=re.S)


def rule(selector: str) -> str:
    found = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert found, selector
    return found.group(1)


def test_links_are_blue_and_solid_buttons_keep_their_dark_words():
    assert "var(--research-blue)" in rule("body.ps main a, body.ps > footer a")
    button = "body.ps main a.ps-btn:not(.ps-btn--ghost, .ps-btn--telegram)"
    assert re.search(r"color:\s*#04141a", rule(button))
    shell = (ROOT / "assets/shell.css").read_text(encoding="utf-8")
    assert re.search(r"\.ps-btn \{[^}]*color: #04141a", shell)
