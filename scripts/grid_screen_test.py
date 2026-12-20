"""Test whether the town search grid can replace per-case docket reads.

The recheck phase spends one request per matched case per pass purely to
read `docket_entry_count` -- and scripts/measure_volatility.py shows
70-74% of those reads find nothing changed. If a single town search could
reveal which cases moved, 169 requests would replace ~3,700, so the idea
is worth a cheap test before any rebuild.

WHAT THE TEST IS UP AGAINST. parse_results_table() documents the grid as
seven columns, confirmed against the live site:

  City/Town | Street Address | Zip Code | Case Name | Docket No. |
  Property Type | Disposition

There is no date column and no activity column, so `disposition` is the
only candidate signal, and in CT practice that names the case's FINAL
disposition rather than interim motion activity. Scored against the
labelled interval (Dec 02 -> Dec 16), only 33 of 827 cases that gained
docket entries had judgment_granted flip False->True -- so a
disposition-only screen has a ceiling near 4% of real movement. The
expected outcome here is that the hypothesis FAILS. It is tested anyway
because it is ~5 requests to find out, and because a negative result
settles it instead of leaving it as a maybe.

TWO STAGES.

  Stage A (--baseline PATH, one request per town). Records every
  docket's disposition and cross-tabs it against the labelled grew /
  unchanged sets. If disposition is blank or uniform across active
  cases, the hypothesis is dead here and stage B is unnecessary.

  Stage B (--compare PATH, one request per town, >= a week later).
  Diffs disposition against the stage A baseline. Any docket whose
  disposition moved is a candidate detection, printed with its docket
  number so the dockets themselves can be checked individually -- the
  grid cannot confirm what actually happened, only flag where to look.

Build the labels first, then run:

  python3 scripts/measure_volatility.py --write-ground-truth /tmp/gt.json
  CT_BOT_CHROMIUM_PATH=/opt/pw-browsers/chromium \
    python3 scripts/grid_screen_test.py --ground-truth /tmp/gt.json \
      --baseline /tmp/grid_a.json
  # ... a week later ...
  CT_BOT_CHROMIUM_PATH=/opt/pw-browsers/chromium \
    python3 scripts/grid_screen_test.py --ground-truth /tmp/gt.json \
      --compare /tmp/grid_a.json --baseline /tmp/grid_b.json

Default towns were chosen by measure_volatility's labels for carrying
enough of BOTH classes to be informative while still fitting one grid
page. Read-only: no checkpoint writes, throttled like every other
caller, and it never pages past the first result page.
"""
import argparse
import asyncio
import collections
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import async_playwright

from ct_foreclosure_bot.browser import launch_browser, new_context
from ct_foreclosure_bot.search import (
    _norm_town, parse_results_table, parse_total_records, submit_town_search,
)
from ct_foreclosure_bot.throttle import Throttle

# grew / unchanged counts over the Dec 02 -> Dec 16 labels
DEFAULT_TOWNS = ["East Haven", "Milford", "Torrington"]


def norm(d: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (d or "").upper())


async def fetch_town(page, throttle, town: str) -> dict:
    html = await submit_town_search(page, throttle, town)
    total = parse_total_records(html)
    rows = parse_results_table(html, town)
    kept = [r for r in rows if _norm_town(r.city_town) == _norm_town(town)]
    print(f"  {town:<16} {total:5d} records, {len(rows):4d} rows parsed, "
          f"{len(kept):4d} in-town")
    if total > len(rows):
        print(f"    note: {total - len(rows)} records beyond page 1 are NOT "
              f"read (this test never pages)")
    return {norm(r.docket_no): (r.disposition or "").strip() for r in kept}


def stage_a(seen: dict, truth: dict) -> None:
    vals = collections.Counter(seen.values())
    print(f"\n=== Stage A: is `disposition` usable at all? ===")
    print(f"  {len(seen)} dockets seen, {len(vals)} distinct disposition values")
    for v, n in vals.most_common(12):
        print(f"    {n:5d}  {v!r}")
    blank = vals.get("", 0)
    print(f"  blank: {blank} ({100*blank/len(seen) if seen else 0:.0f}%)")
    if len(vals) <= 1:
        print("  VERDICT: uniform -- carries no per-case signal. Hypothesis dead.")
        return

    overlap = {d: v for d, v in seen.items() if d in truth}
    print(f"\n=== Stage A: disposition vs labelled movement "
          f"({len(overlap)} dockets overlap the labels) ===")
    if not overlap:
        print("  no overlap with the labelled set -- cannot score. Try other towns.")
        return
    tab = collections.defaultdict(lambda: [0, 0])
    for d, v in overlap.items():
        tab[v][0 if truth[d]["grew"] else 1] += 1
    print(f"  {'disposition':44s} {'grew':>6s} {'unchg':>6s} {'grew%':>7s}")
    for v, (g, u) in sorted(tab.items(), key=lambda kv: -(kv[1][0] + kv[1][1])):
        tot = g + u
        print(f"  {(v or '(blank)')[:44]:44s} {g:6d} {u:6d} {100*g/tot:6.1f}%")
    rates = [g / (g + u) for g, u in tab.values() if g + u >= 20]
    if len(rates) >= 2 and (max(rates) - min(rates)) >= 0.15:
        print("  VERDICT: disposition separates the classes -- worth stage B.")
    else:
        print("  VERDICT: no meaningful separation. A disposition-only screen "
              "would not tell movers from quiet cases.")


def stage_b(seen: dict, prev: dict, truth: dict) -> None:
    common = set(seen) & set(prev)
    moved = {d for d in common if seen[d] != prev[d]}
    print(f"\n=== Stage B: did disposition change since the baseline? ===")
    print(f"  {len(common)} dockets in both grid reads")
    print(f"  disposition changed on {len(moved)} "
          f"({100*len(moved)/len(common) if common else 0:.1f}%)")
    if not moved:
        print("  VERDICT: nothing moved. Either no case changed disposition in")
        print("  this window, or the field does not track docket activity --")
        print("  these are indistinguishable from the grid alone. Check a few")
        print("  dockets known to have grown to tell them apart.")
        return
    print("\n  candidate detections (verify each against its docket):")
    for d in sorted(moved):
        t = truth.get(d)
        tag = ""
        if t:
            tag = (f"  [labelled: {'grew' if t['grew'] else 'unchanged'} "
                   f"{t['entries_before']}->{t['entries_after']}]")
        print(f"    {d:22s} {prev[d]!r} -> {seen[d]!r}{tag}")


async def run(args) -> int:
    truth = {}
    if args.ground_truth:
        raw = json.loads(Path(args.ground_truth).read_text())
        cases = raw.get("cases", raw)
        truth = {norm(k): v for k, v in cases.items()}
        print(f"labels: {len(truth)} dockets "
              f"({raw.get('from','?')} -> {raw.get('to','?')})")

    prev = {}
    if args.compare:
        prev = json.loads(Path(args.compare).read_text()).get("dispositions", {})
        print(f"baseline: {len(prev)} dockets from {args.compare}")

    throttle = Throttle(min_delay=args.min_delay, max_delay=args.min_delay + 1.0)
    seen = {}
    print(f"\nfetching {len(args.towns)} town grids "
          f"({len(args.towns)} requests, {args.min_delay}s apart):")
    async with async_playwright() as p:
        browser = await launch_browser(p, headless=True)
        try:
            context = await new_context(browser)
            page = await context.new_page()
            for town in args.towns:
                seen.update(await fetch_town(page, throttle, town))
        finally:
            await browser.close()

    if not seen:
        print("\nno rows parsed from any town -- the grid did not come back as "
              "expected. Nothing can be concluded; do NOT read this as "
              "'no cases'.")
        return 1

    stage_a(seen, truth)
    if prev:
        stage_b(seen, prev, truth)

    if args.baseline:
        Path(args.baseline).write_text(json.dumps(
            {"towns": args.towns, "dispositions": seen}, indent=1, sort_keys=True))
        print(f"\nbaseline written: {args.baseline} ({len(seen)} dockets)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--towns", nargs="+", default=DEFAULT_TOWNS)
    ap.add_argument("--ground-truth", help="labels from measure_volatility.py")
    ap.add_argument("--baseline", help="write this run's dispositions here")
    ap.add_argument("--compare", help="an earlier --baseline file, for stage B")
    ap.add_argument("--min-delay", type=float, default=2.0,
                    help="seconds between requests (floor 2.0, do not lower)")
    args = ap.parse_args()
    if args.min_delay < 2.0:
        ap.error("--min-delay must stay >= 2.0")
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
