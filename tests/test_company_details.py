"""Every page names the company behind the project, and the donor pages say who is paid."""
import html
from html.parser import HTMLParser
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import site_nav  # noqa: E402

COMPANY_LINE = (
    "Palimpsest is run by LIQUILENS PRIVATE LIMITED, CIN U62011RJ2026PTC116792. "
    "Registered office: A-86, Tapovan Vihar, Jagatpura, Jaipur, Rajasthan 302017, India. "
    "Questions and grievances: Mrinal Singh Meena, Founder and Director, "
)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def text(relative: str) -> str:
    parser = _Text()
    parser.feed(read(relative))
    return " ".join(html.unescape("".join(parser.parts)).split())


def test_home_page_carries_the_company_line_without_javascript():
    footer = read("index.html").split('<footer class="hm-footer">', 1)[1].split("</footer>", 1)[0]
    assert "data-company-line" in footer
    assert COMPANY_LINE in footer
    assert 'href="mailto:mrinal@liquilens.in"' in footer
    assert 'href="/privacy.html"' in footer
    assert 'href="/terms.html"' in footer


def test_shell_adds_the_same_line_to_every_other_page_once():
    script = read("assets/shell.js")
    body = script.split("function initCompanyLine()", 1)[1].split("/* ------", 1)[0]
    assert 'if (document.querySelector("[data-company-line]")) return;' in body
    assert "".join(re.findall(r'"((?:Palimpsest is run by|Registered office|Questions and)[^"]*)"', body)) == COMPANY_LINE
    assert "innerHTML" not in body
    assert "initCompanyLine();" in script.split("function init()", 1)[1]


def test_privacy_and_terms_pages_name_the_operator_and_keep_the_shared_nav():
    for slug in ("privacy", "terms"):
        page = read(f"{slug}.html")
        assert site_nav.render(f"/{slug}.html") in page
        assert f'<link rel="canonical" href="https://www.palimpsest.info/{slug}.html">' in page
        assert COMPANY_LINE in text(f"{slug}.html")
        assert "\u2013" not in page.split("<!--/PS_NAV-->", 1)[1]
        assert "\u2014" not in page.split("<!--/PS_NAV-->", 1)[1]
    privacy = text("privacy.html")
    for fact in ("Cloudflare Web Analytics", "Google Fonts", "Railway", "Grievance officer.",
                 "Data Protection Board of India", "/delete_me"):
        assert fact in privacy
    assert 'id="correction"' in read("privacy.html")
    assert "courts at Jaipur, Rajasthan" in text("terms.html")


def test_pages_about_money_say_who_runs_palimpsest():
    for relative in ("fund.html", "support.html"):
        page = text(relative)
        assert 'id="recipient"' in read(relative)
        assert "LIQUILENS PRIVATE LIMITED, CIN U62011RJ2026PTC116792" in page
        assert "not a charity" in page
        # who owns the code is settled in a deed, not on a page: the pages say who runs it
        assert "Palimpsest is run by LIQUILENS PRIVATE LIMITED" in page
        assert "owned" not in page and "belongs to" not in page
    assert "Who receives the money" in text("fund.html")
    assert "no tax benefit" in text("fund.html")


def test_the_mit_licence_is_claimed_for_code_and_not_for_source_data():
    fund = text("fund.html")
    assert "Code and data both" not in fund
    assert "Data keeps the licence of its source" in fund
    assert "Data keeps the licence of its source" in text("terms.html")
