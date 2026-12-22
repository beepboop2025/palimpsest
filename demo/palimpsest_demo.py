#!/usr/bin/env python3
"""
Palimpsest — a zero-dependency OSINT demo of "the censor as a sensor."

A palimpsest is erased text still legible underneath. This tool reads the same
way: it treats *the censor as a sensor*. What a censorship-tracking outlet flags,
how often, and how suddenly a topic surges, reveals what the state is most
anxious about right now — entirely from public, open-source data.

This is the one-command demo of the wider Palimpsest OSINT platform. It runs on
the Python standard library alone — no pip install, no API key, no database, no
account — so a reviewer can see a real result in ten seconds.

One pipeline (collect -> score -> rank -> report), on live public data only:

  Pull the live China Digital Times (CDT) RSS feed, extract the editorial topic
  tags CDT attaches to each flagged article, and rank them by ATTENTION
  (time-decayed volume) x NOVELTY (burst vs the trailing baseline). Works today
  from any egress, no key. When no feed can be reached the demo says so, ranks
  nothing and writes no report: it never substitutes made-up data for a live
  reading. The velocity leg (deletion detection) needs direct observation and
  runs only in censorwatch/; this demo does not imitate it.

    python3 palimpsest_demo.py                 # live CDT pull
    python3 palimpsest_demo.py --no-open       # don't open a browser

The full platform (multi-source OSINT collection, the persisted DDTI index, the
direct-observation velocity leg, the self-evolving euphemism gazetteer, and the
governance/audit layer) lives in the packages alongside this file. This demo is
the smallest honest slice of it that anyone can run anywhere.
"""

import argparse
import html
import json
import os
import sys
import webbrowser
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from core.safe_fetch import FetchError, safe_fetch_bytes  # noqa: E402

DATA_DIR = os.path.join(HERE, "data")
HISTORY_PATH = os.path.join(DATA_DIR, "cdt_history.json")
USER_AGENT = "Palimpsest-demo/0.3 (+https://palimpsest.info; use=reference)"

# CDT feeds. The English root is reliably reachable; others are tried and skipped
# gracefully if blocked (mirrors the real-world Cloudflare reality outside China).
CDT_FEEDS = [
    "https://chinadigitaltimes.net/feed/",
    "https://chinadigitaltimes.net/china/minitrue/feed/",
    "https://chinadigitaltimes.net/china/feed/",
]

# CDT decorates every post with structural/section tags as well as topical ones.
# We drop the structural noise so only the substantive censorship topics survive.
TAG_STOPWORDS = {
    "cdt highlights", "level 1 article", "level 2 article", "level 3 article",
    "translation", "cdt translation", "politics", "sci-tech", "society",
    "economy", "law", "culture & the arts", "china & the world", "human rights",
    "featured", "news", "video", "photo", "grass-mud horse list", "cdt series",
    "the great firewall", "netizen voices", "cdt ebooks",
}

# Coarse domain buckets so the board reads at a glance. First match wins.
DOMAIN_RULES = [
    ("LEADERSHIP", ("xi jinping", "ccp", "party", "politburo", "leadership", "li keqiang")),
    ("INFORMATION", ("censorship", "free expression", "freedom of expression", "speech",
                     "404", "deleted", "propaganda", "rumor", "online public opinion", "vpn",
                     "wechat", "weibo", "social media", "privacy", "blog", "writing",
                     "literature", "journalism", "media", "internet", "fiction")),
    ("ECONOMY", ("economy", "unemployment", "property", "real estate", "debt", "yuan",
                 "layoff", "wages", "stock", "bank", "fraud", "corruption")),
    ("UNREST", ("protest", "petition", "strike", "dissent", "white paper", "crackdown",
                "police", "stability")),
    ("RIGHTS", ("religion", "uyghur", "xinjiang", "tibet", "feminism", "labor", "human rights")),
    ("FOREIGN", ("taiwan", "us-china", "hong kong", "diplomacy", "foreign")),
    ("SOCIETY", ("education", "health", "covid", "food safety", "environment", "women")),
]

# Economic-distress lexicon. The thesis is one of transparency, not markets:
# official statistics can be edited, but the public's lived experience of the
# economy can only be *deleted* — so censorship touching these themes is a
# leading transparency signal that runs ahead of official data. (English surface
# forms; the Chinese gazetteer — 烂尾楼/断供/暴雷/挤兑/失业潮 — attaches once the
# in-country collection substrate feeds Chinese-language posts.)
ECON_TERMS = (
    "unemployment", "youth unemployment", "jobless", "layoff", "layoffs", "wages",
    "wage arrears", "real estate", "property", "housing", "mortgage", "developer",
    "evergrande", "debt", "local government debt", "lgfv", "default", "bank run",
    "deposit", "withdrawal", "economy", "economic", "gdp", "stimulus", "yuan",
    "renminbi", "inflation", "deflation", "stock market", "exports", "manufacturing",
    "factory", "supply chain", "consumption", "pension", "tax", "foreclosure",
)

WINDOW_DAYS = 45.0       # how far back observations count
HALF_LIFE_DAYS = 14.0    # attention decay; CDT moves slower than live deletions
RECENT_DAYS = 14.0       # "recent" window for burst detection
NOVELTY_WEIGHT = 1.5     # how much a surge amplifies threat


# --- fetching ----------------------------------------------------------------

MAX_FEED_BYTES = 16 * 1024 * 1024  # cap payload to bound memory


def safe_parse(raw):
    """Parse RSS XML from an untrusted source with stdlib only.

    ElementTree's expat backend never fetches *external* entities, but internal
    entity expansion ("billion laughs") and DOCTYPE-based XXE are still possible.
    RSS feeds legitimately contain neither, so we reject any DOCTYPE/ENTITY
    declaration outright — no third-party dependency required."""
    head = raw[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise ET.ParseError("rejected: DOCTYPE/ENTITY declaration in feed")
    return ET.fromstring(raw)


def _feed_url_policy(url):
    if url not in CDT_FEEDS:
        raise FetchError("demo URL is outside the reviewed CDT feeds")


def fetch_feed(url, timeout=20, proxy=None):
    """Fetch one reviewed RSS feed defensively; return item elements or []."""
    try:
        raw = safe_fetch_bytes(
            url,
            headers={"User-Agent": USER_AGENT},
            max_bytes=MAX_FEED_BYTES,
            timeout=timeout,
            max_redirects=2,
            proxy=proxy or None,
            url_policy=_feed_url_policy,
        )
        channel = safe_parse(raw).find("channel")
        return channel.findall("item") if channel is not None else []
    except (FetchError, ET.ParseError, OSError, ValueError) as e:
        print(f"  ! feed unreachable, skipped: {url} ({type(e).__name__})")
        return []


@dataclass
class Article:
    title: str
    url: str
    published: datetime
    tags: list


def parse_articles(items):
    """Turn raw RSS <item>s into Articles with substantive topic tags only."""
    out = []
    for it in items:
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub_raw = it.findtext("pubDate")
        try:
            pub = parsedate_to_datetime(pub_raw) if pub_raw else None
            if pub and pub.tzinfo is None:
                pub = pub.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pub = None
        if pub is None:
            continue
        tags = []
        for c in it.findall("category"):
            t = (c.text or "").strip()
            if t and t.lower() not in TAG_STOPWORDS:
                tags.append(t)
        if title and tags:
            out.append(Article(title=title, url=link, published=pub, tags=tags))
    return out


def domain_of(term):
    t = term.lower()
    for domain, keys in DOMAIN_RULES:
        if any(k in t for k in keys):
            return domain
    return "OTHER"


# --- scoring: attention x novelty over CDT topic tags ------------------------

def score_terms(articles, history):
    """Rank topic tags by time-decayed attention amplified by novelty/burst."""
    now = datetime.now(timezone.utc)

    # gather observations: each (term, age_in_days, article) the term was attached to
    obs = defaultdict(list)
    samples = defaultdict(list)
    for a in articles:
        age = (now - a.published).total_seconds() / 86400.0
        if age > WINDOW_DAYS:
            continue
        for term in set(a.tags):
            obs[term].append(age)
            if len(samples[term]) < 3:
                samples[term].append({"title": a.title, "url": a.url})

    ranked = []
    for term, ages in obs.items():
        # attention: time-decayed count of mentions
        attention = sum(0.5 ** (age / HALF_LIFE_DAYS) for age in ages)

        recent = sum(1 for age in ages if age <= RECENT_DAYS)
        baseline = sum(1 for age in ages if age > RECENT_DAYS)

        # novelty: surge of recent mentions over the trailing baseline rate
        if baseline == 0 and recent > 0:
            novelty = 0.8                      # appears only in the recent window
        elif baseline > 0:
            recent_rate = recent / RECENT_DAYS
            base_rate = baseline / (WINDOW_DAYS - RECENT_DAYS)
            burst = recent_rate / base_rate if base_rate else 0.0
            novelty = max(0.0, min(1.0, (burst - 1.0) / 3.0))
        else:
            novelty = 0.0

        # is_new is only asserted against PERSISTED history across runs, so a cold
        # start does not spuriously stamp everything "NEW".
        is_new = bool(history) and term not in history

        threat = attention * (1.0 + NOVELTY_WEIGHT * novelty)
        ranked.append({
            "term": term, "domain": domain_of(term),
            "attention": round(attention, 2), "novelty": round(novelty, 2),
            "threat": round(threat, 2), "is_new": is_new,
            "recent": recent, "total": len(ages), "samples": samples[term],
        })

    ranked.sort(key=lambda r: r["threat"], reverse=True)
    return ranked


def economic_stress(articles):
    """Censorship-derived economic stress: share of censored attention touching the
    economy, plus the economic sub-themes drawing the most deletion attention.

    The headline metric is time-weighted % of flagged articles touching an econ
    theme — interpretable without calibration and honest about what it measures:
    not the economy itself, but how much of what the censor fears is economic. It
    is an accountability/transparency reading, never a market signal."""
    now = datetime.now(timezone.utc)
    total_w = 0.0
    econ_w = 0.0
    n_econ = 0
    by_term = defaultdict(float)
    samples = defaultdict(list)
    for a in articles:
        age = (now - a.published).total_seconds() / 86400.0
        if age > WINDOW_DAYS:
            continue
        w = 0.5 ** (age / HALF_LIFE_DAYS)
        total_w += w
        haystack = (a.title + " " + " ".join(a.tags)).lower()
        hits = {t for t in ECON_TERMS if t in haystack}
        if hits:
            econ_w += w
            n_econ += 1
            for t in hits:
                by_term[t] += w
                if len(samples[t]) < 3:
                    samples[t].append({"title": a.title, "url": a.url})
    pct = round(100 * econ_w / total_w) if total_w else 0
    ranked = sorted(({"term": t, "weight": round(wt, 2), "samples": samples[t]}
                     for t, wt in by_term.items()), key=lambda r: r["weight"], reverse=True)
    return {"pct": pct, "ranked": ranked, "n_econ_articles": n_econ}


def load_history():
    try:
        with open(HISTORY_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_history(history, ranked):
    stamp = datetime.now(timezone.utc).isoformat()
    for r in ranked:
        history.setdefault(r["term"], {"first_seen": stamp})
        history[r["term"]]["last_seen"] = stamp
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=1)


# --- reporting ---------------------------------------------------------------

DOMAIN_COLOR = {"LEADERSHIP": "#ff5470", "INFORMATION": "#4dd0e1", "ECONOMY": "#ffb454",
                "UNREST": "#ff7a8a", "RIGHTS": "#b98cff", "FOREIGN": "#5ad1a0",
                "SOCIETY": "#9aa7b4", "OTHER": "#6b7785"}

_CSS = """
:root{--bg:#0b0b0d;--panel:#131319;--line:#23232c;--txt:#e9e4d8;--mut:#8a8472;
--accent:#4dd0e1;--red:#ff2f2f;--green:#3ad6a0;}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(120% 80% at 80% -10%,#1a0f12 0%,var(--bg) 55%);
color:var(--txt);font:14px/1.5 'JetBrains Mono',ui-monospace,Menlo,monospace;min-height:100vh}
a{color:inherit;text-decoration:none}
/* ---- masthead ---- */
header{padding:26px 34px 18px;display:flex;align-items:flex-start;gap:18px;flex-wrap:wrap;border-bottom:1px solid var(--line)}
.brand{display:flex;flex-direction:column;gap:5px}
.brand h1{margin:0;font-size:clamp(25px,8.5vw,40px);font-weight:800;letter-spacing:2px;line-height:1}
.brand h1 .p{color:var(--red)}
.brand .sub{color:var(--mut);font-size:11px;letter-spacing:3px;text-transform:uppercase}
.chips{margin-left:auto;display:flex;gap:9px;flex-wrap:wrap;align-items:center}
.chip-stat{display:flex;align-items:center;gap:7px;border:1px solid var(--line);border-radius:6px;
padding:7px 11px;font-size:11px;letter-spacing:1px;color:var(--mut);text-transform:uppercase;background:#0e0e13}
.dot{width:7px;height:7px;border-radius:50%}
.dot.g{background:var(--green);box-shadow:0 0 7px var(--green)}.dot.r{background:var(--red);box-shadow:0 0 7px var(--red)}
.dot.t{background:var(--accent);box-shadow:0 0 7px var(--accent)}
/* ---- tabs (CSS-only) ---- */
.tabwrap input{position:absolute;opacity:0;pointer-events:none}
.tabnav{display:flex;flex-wrap:wrap;row-gap:8px;gap:0;padding:18px clamp(14px,4vw,34px) 0;align-items:center}
.tabnav label{cursor:pointer;border:1px solid var(--line);border-bottom:none;padding:11px 20px;font-size:12px;
letter-spacing:1px;color:var(--mut);background:#0e0e13;border-radius:7px 7px 0 0;margin-right:4px}
.tabnav .mode{margin-left:auto;max-width:100%;font-size:11px;color:var(--mut);letter-spacing:1px;display:flex;align-items:center;gap:7px}
#t-ov:checked~.tabnav label[for=t-ov],#t-ddti:checked~.tabnav label[for=t-ddti],
#t-sig:checked~.tabnav label[for=t-sig]{background:var(--txt);color:#0b0b0d;font-weight:700;border-color:var(--txt)}
.pane{display:none;padding:18px 34px 40px}
#t-ov:checked~#p-ov,#t-ddti:checked~#p-ddti,#t-sig:checked~#p-sig{display:block}
/* ---- panels / grid ---- */
.grid{display:grid;grid-template-columns:1.35fr 1fr;gap:18px}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden;margin-bottom:18px}
.panel h2{margin:0;padding:13px 18px;font-size:11.5px;text-transform:uppercase;letter-spacing:1.4px;color:var(--txt);
border-bottom:1px solid var(--line);display:flex;align-items:center;gap:9px;background:#0e0e13}
.stateread{background:var(--panel);border:1px solid var(--line);border-left:3px solid var(--red);border-radius:8px;
padding:15px 20px;margin-bottom:18px;font-size:14px;color:var(--mut)}
.stateread b{color:var(--txt)}.stateread .hl{color:var(--accent)}.stateread .hr{color:var(--red)}
/* ---- ranked threat rows ---- */
.rank{display:flex;align-items:center;gap:14px;padding:13px 18px;border-bottom:1px solid var(--line)}
.rank:last-child{border-bottom:none}
.ri{color:var(--mut);font-size:13px;width:22px}
.rname{flex:1;min-width:0}
.term{font-family:Georgia,'Times New Roman',serif;font-size:18px;font-weight:600;letter-spacing:.2px}
.new{color:var(--red);font-size:10.5px;border:1px solid #ff2f2f55;border-radius:3px;padding:1px 4px;margin-left:8px;vertical-align:middle;letter-spacing:1px}
.snippet{color:var(--mut);font-size:11px;display:block;margin-top:3px;font-family:'JetBrains Mono',monospace}
.chip{font-size:10.5px;padding:3px 8px;border-radius:4px;white-space:nowrap;letter-spacing:1px;text-transform:uppercase}
.rscore{font-weight:700;font-size:18px;color:var(--red);min-width:48px;text-align:right}
.rmeter{height:4px;background:#0b0b0d;border-radius:3px;overflow:hidden;margin-top:6px}
.rmeter>span{display:block;height:100%;background:linear-gradient(90deg,var(--red),#ffb454)}
/* ---- gauges (right panel) ---- */
.gauge{display:flex;align-items:center;gap:12px;padding:11px 18px;border-bottom:1px solid var(--line)}
.gauge:last-child{border-bottom:none}
.gl{width:150px;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.gt{flex:1;height:6px;background:#0b0b0d;border-radius:4px;overflow:hidden}
.gf{display:block;height:100%;background:linear-gradient(90deg,var(--accent),var(--green))}
.gv{width:46px;text-align:right;color:var(--green);font-weight:700;font-size:15px}
.bignum{padding:16px 18px 6px;display:flex;align-items:baseline;gap:10px}
.bignum .pct{font-size:34px;font-weight:700;color:var(--red)}.bignum .cap{color:var(--mut);font-size:12px}
.note{color:var(--mut);font-size:11px;padding:8px 18px 15px}
/* ---- full DDTI table ---- */
table{width:100%;border-collapse:collapse}td{padding:11px 14px;border-bottom:1px solid var(--line);vertical-align:top;font-size:13px}
tr:last-child td{border-bottom:none}
.meter{height:7px;background:#0b0b0d;border-radius:4px;overflow:hidden;margin-top:7px}
.meter>span{display:block;height:100%;background:linear-gradient(90deg,var(--red),#ffb454)}
.metricrow{color:var(--mut);font-size:11px;margin-top:5px}
/* ---- signal bars ---- */
.stack{display:flex;flex-direction:column;gap:18px}
.bar-row{display:flex;align-items:center;gap:10px;padding:8px 18px}
.bar-label{width:150px;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar-track{flex:1;height:8px;background:#0b0b0d;border-radius:4px;overflow:hidden}
.bar-fill{display:block;height:100%;background:linear-gradient(90deg,var(--red),#ffb454)}
.bar-num{width:34px;text-align:right;color:var(--mut);font-size:12px}
.pill{padding:3px 9px;border-radius:20px;font-size:11px;white-space:nowrap}
footer{color:var(--mut);font-size:11px;padding:16px 34px 30px;border-top:1px solid var(--line)}
footer .rl{color:var(--accent)}
"""


def _page(title, header_html, body_html, footer):
    # The standalone demo report is read on phones too, and without this it
    # renders at the legacy ~980px viewport, shrunk to illegibility. The
    # published china-brief gets the same tag injected by its builder.
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{title}</title>"
            f"<style>{_CSS}</style></head><body>{header_html}{body_html}"
            f"<footer>{footer}</footer></body></html>")


def _chip(text, dot=""):
    d = f"<span class='dot {dot}'></span>" if dot else ""
    return f"<span class=chip-stat>{d}{text}</span>"


def _domain_chip(domain):
    col = DOMAIN_COLOR.get(domain, "#6b7785")
    return f"<span class=chip style='background:{col}22;color:{col};border:1px solid {col}55'>{domain}</span>"


def render_live(ranked, n_articles, n_feeds, out, econ=None):
    econ = econ or {"pct": 0, "ranked": [], "n_econ_articles": 0}
    new_terms = sum(1 for r in ranked if r["is_new"])
    clock = datetime.now(timezone.utc).strftime("%H:%M:%S")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    # ---- masthead with status chips ----
    head = (
        "<header><div class=brand>"
        "<h1>PALIMPSEST<span class=p>·</span>CN</h1>"
        "<span class=sub>China censorship monitor — the censor as a sensor</span>"
        "</div><div class=chips>"
        + _chip("DDTI · SELECTIVITY", "g")
        + _chip("NOVELTY · LIVE", "t")
        + _chip(f"{clock} UTC")
        + "</div></header>"
    )

    # ---- state read (auto narrative) ----
    top = ranked[0] if ranked else None
    surging = sorted([r for r in ranked if r["novelty"] > 0], key=lambda r: r["novelty"], reverse=True)
    surge = next((r for r in surging if r["is_new"]), surging[0] if surging else None)
    if top:
        sr = (f"<div class=stateread><b>State read.</b> Censors are most active on "
              f"<span class=hr>{html.escape(top['term'])}</span> ({top['domain']}). ")
        if surge:
            sr += f"Surging now: <span class=hl>{html.escape(surge['term'])}</span>"
            sr += " <b>(newly sensitive)</b>. " if surge["is_new"] else ". "
        sr += (f"Economic stress: <b>{econ['pct']}%</b> of censored attention is economic. "
               f"<span style='color:var(--mut)'>{n_articles} articles · {len(ranked)} topics · "
               f"{new_terms} new this window.</span></div>")
    else:
        sr = "<div class=stateread>No articles reachable this window.</div>"

    # ---- overview LEFT: numbered top threats ----
    maxt = max((r["threat"] for r in ranked), default=1.0)
    rank_rows = ""
    for i, r in enumerate(ranked[:8], 1):
        new = "<span class=new>NEW</span>" if r["is_new"] else ""
        w = int(100 * r["threat"] / maxt)
        rank_rows += (
            f"<div class=rank><span class=ri>{i:02d}</span>"
            f"<span class=rname><span class=term>{html.escape(r['term'])}</span>{new}"
            f"<div class=rmeter><span style='width:{w}%'></span></div></span>"
            f"{_domain_chip(r['domain'])}"
            f"<span class=rscore>{r['threat']:.2f}</span></div>"
        )
    left = (f"<div class=panel><h2><span class='dot r'></span>Censor attention — top threats</h2>"
            f"{rank_rows}</div>")

    # ---- overview RIGHT: censorship-derived economic stress, by theme ----
    emax = max((r["weight"] for r in econ["ranked"]), default=1.0)
    gauges = "".join(
        f"<div class=gauge><span class=gl>{html.escape(r['term'])}</span>"
        f"<span class=gt><span class=gf style='width:{int(100*r['weight']/emax)}%'></span></span>"
        f"<span class=gv>{r['weight']:.1f}</span></div>" for r in econ["ranked"][:9]) or \
        "<div class=gauge><span class=gl style='color:var(--mut)'>no economic themes flagged this window</span></div>"
    right = (f"<div class=panel><h2><span class='dot t'></span>Economic stress — censorship-derived, by theme</h2>"
             f"<div class=bignum><span class=pct>{econ['pct']}%</span>"
             f"<span class=cap>of censored attention is economic · {econ['n_econ_articles']} articles</span></div>"
             f"{gauges}<div class=note>Transparency reading: what the censor scrubs about the economy, "
             f"ahead of official statistics. Not a market signal.</div></div>")

    overview = f"{sr}<div class=grid>{left}{right}</div>"

    # ---- DDTI tab: full ranked table with sample articles ----
    rows = ""
    for r in ranked[:18]:
        w = int(100 * r["threat"] / maxt)
        new = "<span class=new>NEW</span>" if r["is_new"] else ""
        samp = "".join(f"<a href='{html.escape(s['url'])}'><span class=snippet>“{html.escape(s['title'][:90])}”</span></a>"
                       for s in r["samples"])
        rows += (f"<tr><td><span class=term>{html.escape(r['term'])}</span>{new}{samp}</td>"
                 f"<td>{_domain_chip(r['domain'])}</td>"
                 f"<td style='text-align:right'><b style='color:var(--red);font-size:16px'>{r['threat']:.2f}</b>"
                 f"<div class=meter><span style='width:{w}%'></span></div>"
                 f"<div class=metricrow>att {r['attention']:.2f} · nov {r['novelty']:.2f} · n={r['total']}</div></td></tr>")
    ddti = (f"<div class=panel><h2><span class='dot r'></span>DDTI — every topic ranked by attention × novelty</h2>"
            f"<table><tr><td style='color:var(--mut)'>topic / sample flagged articles</td>"
            f"<td style='color:var(--mut)'>domain</td><td style='color:var(--mut);text-align:right'>threat</td></tr>"
            f"{rows}</table></div>")

    # ---- SIGNALS tab: surging novelty + attention by domain ----
    bars = "".join(f"<div class=bar-row><span class=bar-label>{html.escape(r['term'])}</span>"
                   f"<span class=bar-track><span class=bar-fill style='width:{int(100*r['novelty'])}%'></span></span>"
                   f"<span class=bar-num>{r['novelty']:.2f}</span></div>" for r in surging[:10]) or \
           "<div class=bar-row>no surge this window</div>"
    by_dom = Counter(r["domain"] for r in ranked)
    dom_rows = "".join(f"<div class=bar-row><span class=bar-label>{d}</span>"
                       f"<span class=bar-track><span class=bar-fill style='width:{int(100*c/max(by_dom.values()))}%'></span></span>"
                       f"<span class=bar-num>{c}</span></div>" for d, c in by_dom.most_common())
    signals = (f"<div class=panel><h2><span class='dot t'></span>Surging topics — novelty (newly / bursting sensitive)</h2>{bars}</div>"
               f"<div class=panel><h2><span class='dot g'></span>Attention by domain</h2>{dom_rows}</div>")

    # ---- tabs shell ----
    body = (
        "<div class=tabwrap>"
        "<input type=radio id=t-ov name=tab checked>"
        "<input type=radio id=t-ddti name=tab>"
        "<input type=radio id=t-sig name=tab>"
        "<nav class=tabnav>"
        "<label for=t-ov>OVERVIEW</label>"
        "<label for=t-ddti>CENSORSHIP · DDTI</label>"
        "<label for=t-sig>SIGNALS</label>"
        "<span class=mode><span class='dot g'></span>LIVE · CHINA DIGITAL TIMES</span>"
        "</nav>"
        f"<section class=pane id=p-ov>{overview}</section>"
        f"<section class=pane id=p-ddti>{ddti}</section>"
        f"<section class=pane id=p-sig>{signals}</section>"
        "</div>"
    )

    foot = (f"PALIMPSEST · the censor as a sensor · source: China Digital Times ({n_feeds} feed"
            f"{'s' if n_feeds != 1 else ''} reachable) · {stamp} · novelty/NEW vs persisted history "
            f"(data/cdt_history.json) · open-source build. <span class=rl>↻ re-run "
            f"`python3 demo/palimpsest_demo.py` to refresh</span>")
    with open(out, "w", encoding="utf-8") as f:
        f.write(_page("Palimpsest · CN", head, body, foot))


# --- entrypoint --------------------------------------------------------------

def run_live(open_browser, proxy=None):
    print("Palimpsest — live CDT pull" + (f"  [egress via proxy]" if proxy else ""))
    print("-" * 52)
    items, reachable = [], 0
    for url in CDT_FEEDS:
        got = fetch_feed(url, proxy=proxy)
        if got:
            reachable += 1
            items.extend(got)
            print(f"  ✓ {len(got):>3} items  {url}")
    articles = parse_articles(items)
    if not articles:
        # Nothing reachable means nothing to rank. No made-up data stands in for a
        # live reading, and no report is written that could be mistaken for one.
        print("\nNo China Digital Times feed was reachable (egress blocked?). Nothing was "
              "ranked and no report was written: this demo never substitutes made-up "
              "data for a live reading.")
        return 2

    history = load_history()
    ranked = score_terms(articles, history)
    save_history(history, ranked)
    econ = economic_stress(articles)

    print(f"\narticles ingested : {len(articles)}   topics tracked : {len(ranked)}")
    print("\ntop censored-attention topics:")
    for r in ranked[:10]:
        flag = " [NEW]" if r["is_new"] else ""
        print(f"  {r['term'][:34]:<34} {r['domain']:<11} threat {r['threat']:>5.2f} "
              f"(att {r['attention']:.2f} nov {r['novelty']:.2f}){flag}")
    print(f"\neconomic-stress index : {econ['pct']}%  ({econ['n_econ_articles']} econ-flagged articles)")
    for r in econ["ranked"][:6]:
        print(f"  {r['term'][:28]:<28} weight {r['weight']:.2f}")

    out = os.path.join(HERE, "report.html")
    render_live(ranked, len(articles), reachable, out, econ)
    print(f"\ndashboard -> {out}")
    if open_browser:
        try: webbrowser.open("file://" + out)
        except Exception: pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="Palimpsest — censorship-attention monitor (zero-dependency demo)")
    ap.add_argument("--source", choices=["live"], default="live",
                    help="live = pull CDT RSS (the only source; there is no synthetic mode)")
    ap.add_argument("--no-open", action="store_true", help="do not open the browser")
    ap.add_argument("--proxy", default=os.environ.get("PALIMPSEST_PROXY"),
                    help="route egress through this proxy (or set PALIMPSEST_PROXY) — "
                         "the optional in-country egress seam")
    args = ap.parse_args(argv)
    return run_live(open_browser=not args.no_open, proxy=args.proxy) or 0


if __name__ == "__main__":
    sys.exit(main())
