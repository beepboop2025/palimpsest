# Palimpsest — 10-second demo

This is the smallest honest slice of Palimpsest: a single standard-library Python
file that turns public Chinese-censorship data into a ranked, readable signal — and
opens a dashboard — with **no install, no API key, no database, no account.**

```bash
python3 palimpsest_demo.py                 # live: pull China Digital Times, rank by attention × novelty
python3 palimpsest_demo.py --no-open       # don't auto-open the browser
```

It prints a ranked board to the terminal and writes `report.html` (a dark-terminal
dashboard) next to this file. When no feed can be reached it says so, ranks nothing
and writes no report: it never substitutes made-up data for a live reading.

## What you are looking at

The demo pulls the China Digital Times RSS feed (an independent, public
censorship-tracking outlet) and reads the editorial topic tags it attaches to each
flagged article. It ranks those topics by **attention** (time-decayed volume) ×
**novelty** (how much a topic is bursting versus its own trailing baseline). This is
the reachable two-thirds of the **DDTI** (Deletion-Differential Threat Index):
*selectivity* (what is being targeted) and *novelty* (what is newly sensitive).

It also computes a **censorship-derived economic-stress index** — the share of
censored attention touching the economy. The thesis is transparency, not markets:
official statistics can be edited, but the public's lived experience of the economy
can only be *deleted*, so censorship on these themes is a leading accountability
signal.

The third DDTI leg, **velocity** (deletion detection: a feed at two times, what
vanished, censorship versus an ordinary user deletion), needs direct observation of
real public posts. It runs only in `censorwatch/` (feature-flagged); this demo does
not imitate it with invented posts.

## How this relates to the full platform

| This demo | The platform |
| --- | --- |
| One stdlib file | Multi-source OSINT collectors (`collectors/`), persisted index (`processors/`) |
| In-memory CDT pull | Durable DDTI time-series + alert stream |
| No velocity leg | `censorwatch/` direct-observation velocity leg (feature-flagged) |
| English term buckets | 62-term Chinese censorship gazetteer + self-evolving discovery |

See the top-level [README](../README.md), [docs/METHODOLOGY.md](../docs/METHODOLOGY.md),
and [SAFETY.md](../SAFETY.md).

## Safety

This demo only reads already-public data (CDT). It never
deanonymizes anyone, never asks anyone inside China to act, and watches the censor,
never the censored. The XML parser rejects DOCTYPE/ENTITY declarations to block
XXE/billion-laughs without any third-party dependency.
