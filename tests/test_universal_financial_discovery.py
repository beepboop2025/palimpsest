"""Static contracts for bounded financial-evidence and agent discovery surfaces."""

import hashlib
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from scripts import site_nav


ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / ".well-known" / "ai-catalog.json"
MANIFEST_SERVER_VERSION = json.loads(
    (ROOT / "server.json").read_text(encoding="utf-8")
)["version"]
# The immutable receipts below prove the currently deployed release. Keep the
# checked-in manifest aligned only after deployment and independent live smoke
# have established the release boundary.
SERVER_VERSION = "1.9.3"
MCP_RELEASE_SHA = "1b71dd2bb2dcdec0b99691f7d4caaa13c4857574"
MCP_DEPLOY_RUN_URL = (
    "https://github.com/beepboop2025/palimpsest/actions/runs/33258332928"
)
MCP_DEPLOY_RECEIPT_PATH = (
    ROOT / ".well-known" / "receipts" / "mcp-deployment-1.9.3.json"
)
MCP_DEPLOY_RECEIPT_URL = (
    "https://palimpsest.info/.well-known/receipts/mcp-deployment-1.9.3.json"
)
MCP_DEPLOY_RECEIPT_SHA256 = (
    "sha256:db370a46897b58d32e31561f1e664d68ea053ac38454caa58b52dd4c9ba5e834"
)
MCP_REGISTRY_RUN_URL = (
    "https://github.com/beepboop2025/palimpsest/actions/runs/33258465637"
)
MCP_REGISTRY_RECEIPT_PATH = (
    ROOT / ".well-known" / "receipts" / "mcp-registry-publication-1.9.3.json"
)
MCP_REGISTRY_RECEIPT_URL = (
    "https://palimpsest.info/.well-known/receipts/mcp-registry-publication-1.9.3.json"
)
MCP_REGISTRY_RECEIPT_SHA256 = (
    "sha256:d9f153a99b52b686995e22e378fcd1383335d0f74c175932d4dfd6d70147b4f5"
)
MCP_REGISTRY_SNAPSHOT_PATH = (
    ROOT / ".well-known" / "receipts" / "mcp-registry-latest-1.9.3.json"
)
MCP_REGISTRY_SNAPSHOT_URL = (
    "https://palimpsest.info/.well-known/receipts/mcp-registry-latest-1.9.3.json"
)
MCP_REGISTRY_SNAPSHOT_SHA256 = (
    "sha256:b242bf50ef87441222ac2b3b9103b99d4fad44d52dd5b119a500ee13d4508287"
)
MCP_REGISTRY_VERSION_URL = (
    "https://registry.modelcontextprotocol.io/v0.1/servers/"
    "io.github.beepboop2025%2Fpalimpsest/versions/1.9.3"
)
MCP_REGISTRY_PUBLISHED_AT = "2026-08-29T14:47:02.39659Z"
BRI_WDI_RELEASE_A_SHA = "14b06772dfed6cdc736279c9ab61b444e5846598"
BRI_WDI_RUN_URL = "https://github.com/beepboop2025/palimpsest/actions/runs/32984946320"
BRI_WDI_RECEIPT_PATH = (
    ROOT / ".well-known" / "receipts" / "bri-wdi-pages-publication-v1.json"
)
BRI_WDI_RECEIPT_URL = (
    "https://palimpsest.info/.well-known/receipts/bri-wdi-pages-publication-v1.json"
)
BRI_WDI_RECEIPT_SHA256 = (
    "sha256:239a6b5e1496eaf3f97d8d0502cbf1581f24b02ba386d7d806adc79a877d2a06"
)
BRI_WDI_RECEIPT_SCHEMA_URL = (
    "https://palimpsest.info/protocol/bri-wdi-pages-publication-v1.schema.json"
)
BRI_WDI_VERIFIED_AT = "2026-08-26T15:55:34Z"
BRI_WDI_FRESH_UNTIL = "2026-08-27T15:55:34Z"
BRI_OBSERVATORY_AS_OF = "2026-08-26T19:34:49Z"
PAGES = {
    "china/money-markets/index.html": ("https://palimpsest.info/china/money-markets/"),
    "china/capital-markets/index.html": (
        "https://palimpsest.info/china/capital-markets/"
    ),
    "china-economy-api/index.html": ("https://palimpsest.info/china-economy-api/"),
}
SKILL_REVISION = "34549a5bcc2a42c7760c04c95bd449f1d10a18fc"
SKILL_DIRECTORY = (
    "https://github.com/beepboop2025/financial-evidence-skills/"
    "tree/main/financial-evidence"
)
SKILL_RAW_URL = (
    "https://raw.githubusercontent.com/beepboop2025/"
    f"financial-evidence-skills/{SKILL_REVISION}/"
    "financial-evidence/SKILL.md"
)


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def _catalog() -> dict:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def _catalog_entries() -> dict:
    return {entry["identifier"]: entry for entry in _catalog()["entries"]}


def _json_ld(page: str) -> dict:
    match = re.search(
        r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
        page,
        flags=re.DOTALL,
    )
    assert match, "page must expose JSON-LD"
    return json.loads(match.group(1))


def test_ai_catalog_describes_the_exact_mcp_release_boundary():
    catalog = _catalog()
    assert catalog["specVersion"] == "1.0"
    assert catalog["host"]["documentationUrl"] == ("https://palimpsest.info/llms.txt")

    mcp = _catalog_entries()["urn:air:palimpsest.info:mcp:evidence-observatory"]
    assert mcp["data"]["title"] == (
        "Palimpsest — censorship, China economy and model-eval observatory"
    )
    assert mcp["data"]["description"] == (
        "Rights-aware censorship, China-economic status, and tamper-evident "
        "AI evaluation tools."
    )
    registry_snapshot = json.loads(
        MCP_REGISTRY_SNAPSHOT_PATH.read_text(encoding="utf-8")
    )
    assert mcp["data"] == registry_snapshot["server"]
    assert mcp["data"]["version"] == SERVER_VERSION
    assert mcp["version"] == SERVER_VERSION
    assert mcp["updatedAt"] >= MCP_REGISTRY_PUBLISHED_AT
    assert mcp["metadata"]["deploymentBoundary"] == "production-verified"
    assert mcp["metadata"]["deploymentCommit"] == MCP_RELEASE_SHA
    assert mcp["metadata"]["deploymentReceipt"] == MCP_DEPLOY_RECEIPT_URL
    assert mcp["metadata"]["deploymentReceiptSha256"] == (MCP_DEPLOY_RECEIPT_SHA256)
    assert mcp["metadata"]["deploymentRun"] == MCP_DEPLOY_RUN_URL
    assert mcp["metadata"]["registryReceipt"] == MCP_REGISTRY_RECEIPT_URL
    assert mcp["metadata"]["registryReceiptSha256"] == (MCP_REGISTRY_RECEIPT_SHA256)
    assert mcp["metadata"]["registryRun"] == MCP_REGISTRY_RUN_URL
    assert mcp["metadata"]["registrySnapshot"] == MCP_REGISTRY_SNAPSHOT_URL
    assert mcp["metadata"]["registrySnapshotSha256"] == (MCP_REGISTRY_SNAPSHOT_SHA256)
    assert mcp["metadata"]["registryVersion"] == MCP_REGISTRY_VERSION_URL
    assert mcp["metadata"]["registryPublishedAt"] == MCP_REGISTRY_PUBLISHED_AT
    assert "signed native deployment receipt" in mcp["metadata"]["deploymentNote"]
    assert "serverInfo.version" in mcp["metadata"]["liveVersionAuthority"]
    assert mcp["metadata"]["publicToolCount"] == 7
    assert mcp["metadata"]["publicResourceCount"] == 1
    assert mcp["resources"] == ["palimpsest://china-economic/publication-rights"]
    assert mcp["capabilities"] == [
        "research_catalog",
        "list_signals",
        "get_signal",
        "get_newsroom",
        "inspect_economic_publication_rights",
        "whats_happening",
        "gfw_reading",
    ]
    assert mcp["data"]["remotes"] == [
        {
            "type": "streamable-http",
            "url": "https://api.seiche.info/palimpsest/mcp",
        }
    ]
    assert "Seven hosted read-only tools" in mcp["description"]


def test_manifest_matches_the_proven_live_release():
    assert SERVER_VERSION == "1.9.3"
    assert MANIFEST_SERVER_VERSION == SERVER_VERSION


def test_mcp_release_receipts_are_durable_exact_bytes():
    deployment = json.loads(MCP_DEPLOY_RECEIPT_PATH.read_text(encoding="utf-8"))
    registry = json.loads(MCP_REGISTRY_RECEIPT_PATH.read_text(encoding="utf-8"))
    registry_snapshot = json.loads(
        MCP_REGISTRY_SNAPSHOT_PATH.read_text(encoding="utf-8")
    )

    assert "sha256:" + hashlib.sha256(
        MCP_DEPLOY_RECEIPT_PATH.read_bytes()
    ).hexdigest() == (MCP_DEPLOY_RECEIPT_SHA256)
    assert (
        "sha256:" + hashlib.sha256(MCP_REGISTRY_RECEIPT_PATH.read_bytes()).hexdigest()
        == MCP_REGISTRY_RECEIPT_SHA256
    )
    assert (
        "sha256:" + hashlib.sha256(MCP_REGISTRY_SNAPSHOT_PATH.read_bytes()).hexdigest()
        == MCP_REGISTRY_SNAPSHOT_SHA256
    )

    assert deployment == {
        "forced_command_deploy": "passed",
        "public_mcp_url": "https://api.seiche.info/palimpsest/mcp",
        "public_smoke": "passed",
        "repository": "beepboop2025/palimpsest",
        "schema": "palimpsest.mcp-deployment-receipt.v1",
        "server_version": SERVER_VERSION,
        "target_sha": MCP_RELEASE_SHA,
        "workflow": ".github/workflows/deploy-mcp.yml",
        "workflow_run_attempt": 1,
        "workflow_run_id": 33258332928,
    }
    assert registry["schema"] == "palimpsest.mcp-registry-publication-receipt.v2"
    assert registry["target_sha"] == MCP_RELEASE_SHA
    assert registry["server_version"] == SERVER_VERSION
    assert registry["deploy_run_id"] == deployment["workflow_run_id"]
    assert registry["workflow_run_id"] == 33258465637
    assert registry["workflow_run_attempt"] == 1
    assert registry["publication_mode"] == "published"
    assert registry["official_status"] == "active"
    assert registry["official_is_latest"] is True
    assert registry["published_at"] == MCP_REGISTRY_PUBLISHED_AT
    assert registry["registry_response_sha256"] == (
        MCP_REGISTRY_SNAPSHOT_SHA256.removeprefix("sha256:")
    )
    deployed_manifest = registry_snapshot["server"]
    catalog_manifest = _catalog_entries()[
        "urn:air:palimpsest.info:mcp:evidence-observatory"
    ]["data"]
    assert deployed_manifest == catalog_manifest
    assert deployed_manifest["version"] == SERVER_VERSION
    assert MANIFEST_SERVER_VERSION == SERVER_VERSION
    official = registry_snapshot["_meta"]["io.modelcontextprotocol.registry/official"]
    assert official["status"] == "active"
    assert official["isLatest"] is True
    assert official["publishedAt"] == MCP_REGISTRY_PUBLISHED_AT


def test_ai_catalog_routes_openapi_economic_evidence_and_agent_skill():
    entries = _catalog_entries()
    openapi = entries["urn:air:palimpsest.info:openapi:public-readings"]
    ledger = entries["urn:air:palimpsest.info:dataset:china-economic-observations"]
    index = entries["urn:air:palimpsest.info:dataset:china-observatory-index"]
    router = entries["urn:air:palimpsest.info:router:financial-evidence"]

    assert openapi["url"] == "https://palimpsest.info/openapi.json"
    assert "independent of the deployed MCP" in openapi["metadata"]["versionAuthority"]
    assert ledger["metadata"]["manifest"].endswith(
        "/readings/china-publication-rights-latest.json"
    )
    assert ledger["metadata"]["observationSchema"].endswith(
        "/protocol/restricted-publication-v1.schema.json"
    )
    assert ledger["metadata"]["access"] == "metadata-only-restricted"
    assert index["metadata"]["schema"].endswith(
        "/protocol/restricted-publication-v1.schema.json"
    )
    assert index["metadata"]["access"] == "metadata-only-restricted"
    assert router["url"] == SKILL_RAW_URL
    assert router["version"] == SKILL_REVISION
    assert router["metadata"]["canonicalDirectory"] == SKILL_DIRECTORY
    assert index["metadata"]["freshnessAuthority"].startswith(
        "Read rights_evaluated_at"
    )
    mcp_description = entries["urn:air:palimpsest.info:mcp:evidence-observatory"][
        "description"
    ]
    assert "native fail-closed" in mcp_description.lower()
    assert "no denied observations or derivatives are returned" in mcp_description
    assert "download economic observation ledger" not in openapi["capabilities"]
    assert "metadata-only China publication-rights status" in openapi["description"]
    assert "updatedAt" not in index
    assert {"Palimpsest", "Seiche", "LiquiLens", "Undertow"} <= set(
        router["description"].split()
    )


def test_ai_catalog_exposes_bri_v2_archive_and_bounded_wdi_context():
    entries = _catalog_entries()
    openapi = entries["urn:air:palimpsest.info:openapi:public-readings"]
    bri = entries["urn:air:palimpsest.info:dataset:belt-and-road-observatory"]
    wdi = entries["urn:air:palimpsest.info:dataset:bri-economic-observations"]

    assert openapi["version"] == "2.0.2"
    assert openapi["metadata"]["access"] == "public-read-only"
    assert openapi["metadata"]["deploymentBoundary"] == (
        "current-contract-not-bound-by-wdi-receipt"
    )
    assert "deploymentCommit" not in openapi["metadata"]
    assert "deploymentRun" not in openapi["metadata"]
    assert openapi["metadata"]["wdiPublicationReceipt"] == BRI_WDI_RECEIPT_URL
    assert openapi["metadata"]["wdiPublicationReceiptSha256"] == (
        BRI_WDI_RECEIPT_SHA256
    )
    assert "not this OpenAPI document" in openapi["metadata"]["deploymentNote"]
    assert "independent of the deployed MCP" in openapi["metadata"]["versionAuthority"]

    assert bri["metadata"] == {
        "authentication": "none",
        "access": "public-read-only",
        "deploymentBoundary": "current-surface-not-bound-by-wdi-receipt",
        "wdiPublicationReceipt": BRI_WDI_RECEIPT_URL,
        "wdiPublicationReceiptSha256": BRI_WDI_RECEIPT_SHA256,
        "wdiPublicationReceiptSchema": BRI_WDI_RECEIPT_SCHEMA_URL,
        "wdiServedVerifiedAt": BRI_WDI_VERIFIED_AT,
        "wdiServedVerificationFreshUntil": BRI_WDI_FRESH_UNTIL,
        "wdiAvailabilitySemantics": ("verified_at_release_not_continuous_monitoring"),
        "wdiReceiptScope": (
            "The receipt binds only the WDI bundle, observation schema and series "
            "registry. It does not attest this current BRI reading."
        ),
        "schema": (
            "https://palimpsest.info/protocol/belt-and-road-observatory-v2.schema.json"
        ),
        "v1Archive": (
            "https://palimpsest.info/readings/belt-and-road-observatory-v1.json"
        ),
        "v1ArchiveSchema": (
            "https://palimpsest.info/protocol/belt-and-road-observatory-v1.schema.json"
        ),
        "economicContext": (
            "https://palimpsest.info/readings/bri-economic-observations-latest.json"
        ),
        "ucdpAnnualAggregate": (
            "https://palimpsest.info/readings/ucdp-aggregate-latest.json"
        ),
        "ucdpAggregateSchema": (
            "https://palimpsest.info/protocol/ucdp-aggregate-v1.schema.json"
        ),
        "ucdpReleaseReceipt": (
            "https://palimpsest.info/readings/ucdp-aggregate-release-receipt.json"
        ),
        "ucdpReviewedLock": (
            "https://palimpsest.info/config/ucdp_acquisition_lock.json"
        ),
        "ucdpArtifactSha256": (
            "sha256:af1965aa0c02bf58f8c7671b98531bb65338f59eddbd9f81b6c15c1f947258ae"
        ),
        "ucdpRightsValidUntil": "2026-09-25T19:26:50Z",
        "deepResearchReport": (
            "https://palimpsest.info/research/china-pakistan-myanmar-bri-2026/"
        ),
        "deepResearchPdf": (
            "https://palimpsest.info/research/"
            "china-pakistan-myanmar-bri-2026/report.pdf"
        ),
        "deepResearchPublicationReceipt": (
            "https://palimpsest.info/research/"
            "china-pakistan-myanmar-bri-2026/publication-receipt.json"
        ),
        "gwadarAnalysis": ("https://palimpsest.info/belt-and-road/gwadar/analysis/"),
        "gwadarAnalysisData": (
            "https://palimpsest.info/belt-and-road/gwadar/analysis/article.json"
        ),
        "balochistanAnalysis": (
            "https://palimpsest.info/belt-and-road/balochistan/analysis/"
        ),
        "balochistanAnalysisData": (
            "https://palimpsest.info/belt-and-road/balochistan/analysis/article.json"
        ),
        "myanmarAnalysis": ("https://palimpsest.info/belt-and-road/myanmar/analysis/"),
        "myanmarAnalysisData": (
            "https://palimpsest.info/belt-and-road/myanmar/analysis/article.json"
        ),
        "regionalCapturedIndexSchema": (
            "https://palimpsest.info/protocol/regional-captured-index-v1.schema.json"
        ),
        "regionalDataDumpSchema": (
            "https://palimpsest.info/protocol/regional-data-dump-v1.schema.json"
        ),
        "regionalEditorialEvidence": (
            "https://palimpsest.info/config/regional_editorials.json"
        ),
        "regionalEditorialEvidenceSchema": (
            "https://palimpsest.info/protocol/"
            "regional-editorial-evidence-v1.schema.json"
        ),
        "regionalArchives": {
            region: {
                "landingPage": f"https://palimpsest.info/{prefix}",
                "regionalData": (
                    f"https://palimpsest.info/{prefix}data/regional-data.json"
                ),
                "capturedJson": (
                    f"https://palimpsest.info/{prefix}data/captured-index.json"
                ),
                "capturedJsonl": (
                    f"https://palimpsest.info/{prefix}data/captured-index.jsonl"
                ),
                "capturedCsv": (
                    f"https://palimpsest.info/{prefix}data/captured-index.csv"
                ),
            }
            for region, prefix in (
                ("bri", "belt-and-road/"),
                ("gwadar", "belt-and-road/gwadar/"),
                ("balochistan", "belt-and-road/balochistan/"),
                ("myanmar", "belt-and-road/myanmar/"),
            )
        },
        "csvSafety": (
            "Formula-leading text is prefixed with an apostrophe in CSV only; "
            "JSON and JSONL preserve exact captured text."
        ),
        "humanLandingPage": "https://palimpsest.info/belt-and-road/",
        "coverageBoundary": (
            "Source discovery and adapter readiness are not ingestion, and unlike "
            "project lifecycle or claim states are never summed. WDI national "
            "series cannot establish BRI causation or project, actor or corridor "
            "facts. UCDP is annual historical aggregate context only, and report "
            "machine rows are withheld; neither surface supports actor, route, "
            "project, guilt, causal, tactical or person-level inference."
        ),
    }
    assert bri["updatedAt"] == BRI_OBSERVATORY_AS_OF

    assert wdi["url"] == (
        "https://palimpsest.info/readings/bri-economic-observations-latest.json"
    )
    assert wdi["updatedAt"] == BRI_WDI_VERIFIED_AT
    metadata = wdi["metadata"]
    assert metadata["access"] == "public-read-only"
    assert metadata["deploymentBoundary"] == "production-verified"
    assert metadata["deploymentCommit"] == BRI_WDI_RELEASE_A_SHA
    assert metadata["deploymentRun"] == BRI_WDI_RUN_URL
    assert metadata["publicationReceipt"] == BRI_WDI_RECEIPT_URL
    assert metadata["publicationReceiptSha256"] == BRI_WDI_RECEIPT_SHA256
    assert metadata["publicationReceiptSchema"] == BRI_WDI_RECEIPT_SCHEMA_URL
    assert metadata["servedVerifiedAt"] == BRI_WDI_VERIFIED_AT
    assert metadata["servedVerificationFreshUntil"] == BRI_WDI_FRESH_UNTIL
    assert metadata["availabilitySemantics"] == (
        "verified_at_release_not_continuous_monitoring"
    )
    assert metadata["schema"].endswith(
        "/protocol/bri-economic-observations-v1.schema.json"
    )
    assert metadata["seriesRegistry"].endswith("/config/bri_wdi_series.json")
    assert metadata["source"] == "World Bank World Development Indicators"
    assert metadata["attribution"] == "World Bank, World Development Indicators"
    assert metadata["license"] == "CC-BY-4.0"
    assert metadata["acquiredAt"] == "2026-08-26T13:17:34.790676Z"
    assert metadata["coverage"] == {
        "countries": ["CHN", "MMR", "PAK"],
        "startYear": 1960,
        "endYear": 2025,
        "sourceRows": 3564,
        "observedRows": 1940,
        "forecastRows": 0,
        "unavailableRows": 1624,
    }
    assert metadata["contextBoundary"] == {
        "allowedRole": "context",
        "projectInference": "prohibited",
        "actorInference": "prohibited",
        "corridorInference": "prohibited",
        "causalInference": "prohibited",
    }
    assert "do not establish BRI causation" in wdi["description"]

    receipt_raw = BRI_WDI_RECEIPT_PATH.read_bytes()
    assert "sha256:" + hashlib.sha256(receipt_raw).hexdigest() == BRI_WDI_RECEIPT_SHA256
    receipt = json.loads(receipt_raw)
    assert receipt["workflow"]["publication_sha"] == BRI_WDI_RELEASE_A_SHA
    assert receipt["workflow"]["run_url"] == BRI_WDI_RUN_URL
    assert receipt["served_verification"]["verified_at"] == BRI_WDI_VERIFIED_AT


def test_ai_catalog_exposes_complete_regional_archives_and_chinese_translation():
    entries = _catalog_entries()
    archives = entries[
        "urn:air:palimpsest.info:dataset:regional-captured-news-archives"
    ]
    translations = entries[
        "urn:air:palimpsest.info:dataset:chinese-news-english-translations"
    ]

    assert archives["metadata"]["publicationMode"] == "metadata-link-only"
    assert archives["metadata"]["articleBodiesIncluded"] is False
    assert archives["metadata"]["classifierScope"] == (
        "complete-retained-capture-not-global-publishing-universe"
    )
    assert archives["metadata"]["capturedIndexSchema"].endswith(
        "/protocol/regional-captured-index-v1.schema.json"
    )
    assert archives["metadata"]["regionalDataSchema"].endswith(
        "/protocol/regional-data-dump-v1.schema.json"
    )
    assert archives["metadata"]["csvSafety"] == (
        "Formula-leading text is prefixed with an apostrophe in CSV only; "
        "JSON and JSONL preserve exact captured text."
    )
    assert archives["metadata"]["archives"] == {
        region: f"https://palimpsest.info/{prefix}data/regional-data.json"
        for region, prefix in (
            ("bri", "belt-and-road/"),
            ("gwadar", "belt-and-road/gwadar/"),
            ("balochistan", "belt-and-road/balochistan/"),
            ("myanmar", "belt-and-road/myanmar/"),
        )
    }
    assert "not every article on the internet" in archives["description"]

    assert translations["url"] == (
        "https://palimpsest.info/readings/chinese-translations-latest.json"
    )
    assert translations["metadata"] == {
        "authentication": "none",
        "access": "public-read-only",
        "rightsStatus": "metadata-link-only-source-controlled",
        "articleBodiesIncluded": False,
        "reviewStatus": "machine-draft",
        "schema": (
            "https://palimpsest.info/protocol/chinese-translations-v1.schema.json"
        ),
        "humanLandingPage": "https://palimpsest.info/news/china/english/",
        "jsonFeed": "https://palimpsest.info/news/china/english/feed.json",
        "rssFeed": "https://palimpsest.info/news/china/english/feed.xml",
        "generatedManifest": (
            "https://palimpsest.info/news/china/english/generated-manifest.json"
        ),
        "coverageBoundary": (
            "Completeness is measured against Chinese-dominant metadata retained "
            "by Palimpsest, not every Chinese-language article published globally. "
            "Background is separately labeled and cannot be read as publisher text."
        ),
    }
    assert (
        "article bodies are neither fetched nor republished"
        in translations["description"]
    )
    assert (
        "every current Chinese-dominant Palimpsest wire item"
        in translations["description"]
    )
    assert "append-only event-version ledger" in translations["description"]


def test_agentmap_sitemap_llms_and_developer_discovery_are_connected():
    catalog_url = "https://palimpsest.info/.well-known/ai-catalog.json"
    robots = _read("robots.txt")
    llms = _read("llms.txt")
    developers = _read("developers.html")

    assert f"Agentmap: {catalog_url}" in robots
    assert catalog_url in llms
    assert f"MCP server v{SERVER_VERSION}" in llms
    assert "MCP server v1.6.0" not in llms
    assert 'type="application/ai-catalog+json"' in developers
    assert 'href="/.well-known/ai-catalog.json"' in developers
    assert f"release-bound MCP <code>{SERVER_VERSION}</code>" in developers
    assert SKILL_DIRECTORY in developers

    namespace = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    tree = ET.parse(ROOT / "sitemap.xml")
    listed = {node.text for node in tree.findall("s:url/s:loc", namespace)}
    assert all(url.startswith(f"{site_nav.WEB_ORIGIN}/") for url in listed)
    # The records below are named by the apex addresses they were published under.
    urls = {url.replace(site_nav.WEB_ORIGIN, site_nav.APEX_ORIGIN, 1) for url in listed}
    assert catalog_url in urls
    assert set(PAGES.values()) <= urls
    assert BRI_WDI_RECEIPT_URL in urls
    assert (
        "https://palimpsest.info/readings/bri-economic-observations-latest.json" in urls
    )
    assert BRI_WDI_RECEIPT_SCHEMA_URL in urls
    assert "https://palimpsest.info/readings/ucdp-aggregate-latest.json" in urls
    assert (
        "https://palimpsest.info/readings/ucdp-aggregate-release-receipt.json" in urls
    )
    assert "https://palimpsest.info/research/china-pakistan-myanmar-bri-2026/" in urls
    regional_urls = {
        f"https://palimpsest.info/{prefix}data/{filename}"
        for prefix in (
            "belt-and-road/",
            "belt-and-road/gwadar/",
            "belt-and-road/balochistan/",
            "belt-and-road/myanmar/",
        )
        for filename in (
            "regional-data.json",
            "captured-index.json",
            "captured-index.jsonl",
            "captured-index.csv",
        )
    }
    assert regional_urls <= urls
    assert {
        "https://palimpsest.info/config/regional_editorials.json",
        "https://palimpsest.info/protocol/regional-captured-index-v1.schema.json",
        "https://palimpsest.info/protocol/regional-data-dump-v1.schema.json",
        "https://palimpsest.info/protocol/regional-editorial-evidence-v1.schema.json",
        "https://palimpsest.info/readings/chinese-translations-latest.json",
        "https://palimpsest.info/protocol/chinese-translations-v1.schema.json",
        "https://palimpsest.info/news/china/english/",
        "https://palimpsest.info/news/china/english/feed.json",
        "https://palimpsest.info/news/china/english/feed.xml",
        "https://palimpsest.info/news/china/english/generated-manifest.json",
    } <= urls


def test_financial_landing_pages_have_canonical_metadata_and_visible_faqs():
    for relative_path, canonical in PAGES.items():
        page = _read(relative_path)
        assert f'<link rel="canonical" href="{site_nav.web_address(canonical)}">' in page
        assert 'name="description"' in page
        assert 'name="robots" content="index,follow,max-snippet:-1"' in page
        assert 'type="application/ai-catalog+json"' in page
        assert '<section class="cd-section cd-faq"' in page
        assert page.count("<details") >= 3

        graph = _json_ld(page)["@graph"]
        faq = next(node for node in graph if node["@type"] == "FAQPage")
        assert len(faq["mainEntity"]) == page.count("<details")
        for question in faq["mainEntity"]:
            assert question["name"] in page
            assert question["acceptedAnswer"]["text"] in page

        for dataset in (node for node in graph if node["@type"] == "Dataset"):
            # Rights stay dataset-specific: each mixed-rights reading cites the
            # licence its catalog entry records, never the repository's MIT
            # licence (tests/test_dataset_structured_data.py checks the value).
            assert dataset["license"].startswith("https://")
            assert dataset["license"] != (
                "https://github.com/beepboop2025/palimpsest/blob/main/LICENSE"
            )
            assert dataset["usageInfo"] == "https://palimpsest.info/data.html#rights"


def test_pages_publish_examples_clocks_abstention_rights_and_fleet_routing():
    for relative_path in PAGES:
        page = _read(relative_path)
        for product in ("Palimpsest", "Seiche", "LiquiLens", "Undertow"):
            assert product in page
        assert "financial-evidence" in page
        assert "warming_up" in page
        assert "MCP" in page and "REST" in page
        assert SERVER_VERSION in page
        assert "released_at" in page
        assert "collected_at" in page
        assert "publisher" in page.lower() and "rights" in page.lower()
        assert "https://api.seiche.info/palimpsest/mcp" in page

    money = _read("china/money-markets/index.html")
    assert "cn.cfets.fdr007" in money
    assert "validated forecast" in money
    assert "general claim about Chinese capital markets" in money
    assert "first-observed upper bound" in money

    capital = _read("china/capital-markets/index.html")
    assert "not general capital-market coverage" in capital
    assert "never estimates a northbound net-flow direction" in capital
    assert "/readings/stock-connect-latest.json" in capital

    api = _read("china-economy-api/index.html")
    assert "zero promoted champions" in api
    assert "24 August 2026 publication snapshot" in api
    for page in (api, money):
        assert '"name":"inspect_economic_publication_rights"' in page
        assert '"arguments":{}' in page
        assert '"name":"query_economic_observations"' not in page
    assert "caller-supplied source URLs" in api


def test_identity_metadata_names_the_bounded_economic_surface():
    citation = _read("CITATION.cff")
    readme = _read("README.md")
    card = json.loads(_read("product-card.json"))

    for term in ("China economy evidence", "China money markets", "Stock Connect"):
        assert term in citation
    assert "validated economy-wide forecast" in citation
    assert f"release-bound MCP `{SERVER_VERSION}`" in readme
    assert "not general" in readme
    assert card["access"]["ai_catalog"] == (
        "https://palimpsest.info/.well-known/ai-catalog.json"
    )
    assert card["access"]["financial_evidence_agent_skill"] == SKILL_DIRECTORY
    assert card["evidence"]["china_money_markets_guide"].endswith(
        "/china/money-markets/"
    )
    assert card["evidence"]["china_capital_markets_guide"].endswith(
        "/china/capital-markets/"
    )
