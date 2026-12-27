from pathlib import Path
import json
import re


ROOT = Path(__file__).resolve().parents[1]


def read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def normalized(relative_path: str) -> str:
    return " ".join(read(relative_path).split())


PAGES = ("README.md", "index.html", "support.html", "fund.html", "grant-brief.html",
         "funding-ledger.html", "terms.html", "privacy.html", "funding.json")
# A payment route by its shape, so a new wallet or a new platform is caught as well as the old ones.
PAYMENT_ROUTES = {
    "a sponsor or donation platform": re.compile(
        r"github\.com/sponsors/|giveth\.io|opencollective\.com|patreon\.com|ko-fi\.com|buymeacoffee\.com|liberapay\.com", re.I),
    "an Ethereum address": re.compile(r"\b0x[0-9a-fA-F]{40}\b"),
    "a Bitcoin address": re.compile(r"\bbc1[0-9a-z]{25,60}\b"),
    "a Tron address": re.compile(r"\bT[1-9A-HJ-NP-Za-km-z]{33}\b"),
    "a TON address": re.compile(r"\b(?:UQ|EQ)[A-Za-z0-9_-]{46}\b"),
    "a Monero address": re.compile(r"\b[48][1-9A-HJ-NP-Za-km-z]{94}\b"),
    "a payment code picture": re.compile(r"/qr/pay-"),
}


def test_no_page_offers_a_way_to_send_money():
    for relative_path in PAGES:
        text = read(relative_path)
        for what, pattern in PAYMENT_ROUTES.items():
            assert not pattern.search(text), f"{relative_path} shows {what}"
    assert not (ROOT / ".github/FUNDING.yml").exists()
    assert not list((ROOT / "qr").glob("pay-*")) if (ROOT / "qr").exists() else True


def test_the_shapes_catch_the_routes_that_used_to_stand_here():
    old = {
        "a sponsor or donation platform": "https://github.com/sponsors/someone",
        "an Ethereum address": "0x" + "5B" * 20,
        "a Bitcoin address": "bc1q" + "jg836tkh4f" * 4,
        "a Tron address": "T" + "A" * 33,
        "a TON address": "UQ" + "C" * 46,
        "a Monero address": "4" + "4" * 94,
        "a payment code picture": '<img src="/qr/pay-btc.svg">',
    }
    assert set(old) == set(PAYMENT_ROUTES)
    for what, sample in old.items():
        assert PAYMENT_ROUTES[what].search(f" {sample} "), what


def test_the_pages_say_that_no_donations_are_taken():
    for relative_path in ("README.md", "support.html", "fund.html", "terms.html", "privacy.html"):
        assert "Palimpsest isn't taking donations at the moment" in normalized(relative_path), relative_path
    assert "Please don't send money to an old copy of them" in normalized("support.html")


def test_copy_preserves_editorial_independence():
    assert "never buys a say" in normalized("README.md")
    assert "no say in the findings" in normalized("terms.html")


def test_the_study_is_the_single_request_and_it_asks_for_people():
    support = normalized("support.html")

    assert "Help finish the independent validation study" in support
    assert "Offer to code the sample" in support
    assert "145-row" in support and "145-row" in read("fund.html")
    assert "two people must code the sample independently" in support
    for page in (support, read("fund.html"), read("grant-brief.html")):
        assert "Inspect the frozen study" in page
    assert "It is a plan, not an invoice or a claim about funds received or spent" in support


def test_a_grant_moves_only_after_a_written_agreement():
    assert "a grant moves only after a written agreement" in normalized("fund.html")
    assert "Money moves only after a written agreement" in normalized("grant-brief.html")


def test_public_funding_ledger_is_honest_when_no_period_is_reconciled():
    ledger = json.loads(read("funding/ledger.json"))
    page = normalized("funding-ledger.html")

    assert ledger["reporting_status"] == "no_reconciled_period_published"
    assert ledger["periods"] == []
    assert ledger["campaign"]["target_amount"] == 1800
    assert ledger["campaign"]["currency"] == "USD"
    assert ledger["campaign"]["target_amount_status"] == "planned_budget_published"
    assert "not an invoice, amount spent, or funds received" in ledger["campaign"]["target_basis"]
    assert "does not mean that zero funds have been received or spent" in ledger["status_note"]
    assert f'data-ledger-status="{ledger["reporting_status"]}"' in page
    assert f'data-target-status="{ledger["campaign"]["target_amount_status"]}"' in page
    assert ledger["campaign"]["deliverable"] in page
    assert "This is not a claim that zero money has been received or spent" in page
    assert "$1,800 planned target" in page
    assert "/funding/ledger.json" in page


def test_grant_brief_is_printable_and_labels_the_planned_budget():
    brief = read("grant-brief.html")

    assert "@media print" in brief
    assert "@page { size: A4" in brief
    assert "$1,800 planned target" in brief
    assert "not an invoice, amount spent or funds received" in normalized("grant-brief.html")
    assert "Krippendorff's alpha below 0.667" in brief
    assert "desk@palimpsest.info" not in brief
    assert "https://github.com/beepboop2025/palimpsest/issues" in brief


def test_funder_page_links_brief_ledger_and_verified_contact_route():
    fund = read("fund.html")

    assert "/grant-brief.html" in fund
    assert "/funding-ledger.html" in fund
    assert "desk@palimpsest.info" not in fund
    assert "Do not include confidential material there" in normalized("fund.html")


def test_public_funding_inquiry_template_warns_against_sharing_secrets():
    issue_form = read(".github/ISSUE_TEMPLATE/funding-inquiry.yml")
    public_route = "issues/new?template=funding-inquiry.yml"

    assert "Funding or institutional inquiry" in issue_form
    assert "Do not include confidential" in issue_form
    assert public_route in read("fund.html")
    assert public_route in read("grant-brief.html")


def test_homepage_points_to_the_study_that_needs_coders():
    homepage = read("index.html")

    assert "/support.html#validation-study" in homepage
    assert "Help finish the validation study" in homepage
