"""Measure how much of each update pass is wasted, offline, from git history.

The recheck phase costs one request per matched case per pass -- see
update_run.recheck_matched_case(), which fetches the docket and then
short-circuits when `len(docket.entries) <= old_result.docket_entry_count`.
That read happens whether or not anything changed, so the interesting
question is what fraction of it is wasted, and whether the waste is
predictable.

Both are answerable with no network at all, because the checkpoint is
committed on every autosave: `git log -- statewide_checkpoint.sqlite3`
carries 200+ snapshots across several real passes. Diffing
docket_entry_count between two end-of-pass snapshots says exactly which
cases moved in that window.

Measured 2026-12-20 over three end-of-pass snapshots:

  Nov 15 -> Dec 02 (17d): 909/3021 grew (30%), 2112 wasted reads (70%)
  Dec 02 -> Dec 16 (14d): 827/3145 grew (26%), 2318 wasted reads (74%)
  mover rate: 374/wk and 414/wk -- two independent intervals, consistent

And the waste IS predictable. Training on the first interval and scoring
on the held-out second:

  grew in prior interval      -> 45.1% grow again  (n=909)
  did not grow in prior       -> 17.6% grow again  (n=2112)

which beats every stored heuristic field tried (last_material_event_date
age, assistance_state, key_date proximity). Combining prior growth with
the heuristic tier spans 6.9% (dormant+quiet) to 72.2% (imminent+grew),
a 10x spread against 4.4x for the heuristic alone.

This matters because docket_entry_count is ALREADY persisted, so a
volatility-based recheck cadence needs no new collection and no site
access to design -- only the previous pass's count kept alongside the
current one, which these snapshots can seed retroactively.

  python3 scripts/measure_volatility.py
  python3 scripts/measure_volatility.py --write-ground-truth gt.json

--write-ground-truth emits {docket_no: {grew, entries_before/after, ...}}
for the last interval, which scripts/grid_screen_test.py scores a live
search grid against. Read-only: touches no checkpoint and no network.
"""
import argparse
import collections
import datetime
import json
import subprocess
import sqlite3
import sys
import tempfile
from pathlib import Path

CHECKPOINT = "statewide_checkpoint.sqlite3"

# End-of-pass commits, one per completed statewide run. Picked as the
# first (newest) snapshot on each run's final date -- mid-run autosaves
# have only part of the book rechecked and would understate movement.
DEFAULT_DATES = ["2026-11-15", "2026-12-02", "2026-12-16"]

FACTUAL = [
    "judgment_granted", "judgment_date", "judgment_type", "key_date",
    "key_date_label", "lead_bucket", "on_auction_site", "last_material_event",
    "last_material_event_date", "assistance_state", "continuance_count",
    "non_appearing",
]


def snapshot_commit(date: str) -> str:
    out = subprocess.run(
        ["git", "log", "--format=%h %ad", "--date=short", "--", CHECKPOINT],
        capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        h, _, d = line.partition(" ")
        if d.strip() == date:
            return h
    raise SystemExit(f"no {CHECKPOINT} snapshot committed on {date}")


def load(date: str, tmp: Path) -> dict:
    commit = snapshot_commit(date)
    dest = tmp / f"{date}.sqlite3"
    with open(dest, "wb") as f:
        subprocess.run(["git", "show", f"{commit}:{CHECKPOINT}"],
                       stdout=f, check=True)
    con = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
    rows = {}
    for (raw,) in con.execute("SELECT data FROM case_results"):
        r = json.loads(raw)
        rows[r["docket_no"]] = r
    con.close()
    print(f"  {date}  {commit}  {len(rows)} cases")
    return rows


def ec(r) -> int:
    return r.get("docket_entry_count") or 0


def pdate(s):
    if not s:
        return None
    for f in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.datetime.strptime(str(s).strip(), f).date()
        except ValueError:
            pass
    return None


def tier(r, ref: datetime.date) -> str:
    """Heuristic attention tier, from stored fields only."""
    kd, ev = pdate(r.get("key_date")), pdate(r.get("last_material_event_date"))
    days = (kd - ref).days if kd else None
    age = (ref - ev).days if ev else 9999
    if (days is not None and 0 <= days <= 45) or r.get("on_auction_site"):
        return "T0 imminent"
    if days is not None and days > 45:
        return "T2 scheduled-distant"
    if r.get("assistance_state") == "open" or age <= 90:
        return "T1 active"
    if age <= 365:
        return "T3 slow"
    return "T4 dormant"


def interval(a_date, A, b_date, B) -> dict:
    days = (datetime.date.fromisoformat(b_date)
            - datetime.date.fromisoformat(a_date)).days
    common = set(A) & set(B)
    grew = {k for k in common if ec(B[k]) > ec(A[k])}
    factual = [k for k in common
               if any(A[k].get(f) != B[k].get(f) for f in FACTUAL)]
    n = len(common)
    print(f"\n--- {a_date} -> {b_date}  ({days} days) ---")
    print(f"  cases in both snapshots      : {n:5d}")
    print(f"  docket entry count GREW      : {len(grew):5d}  ({100*len(grew)/n:4.1f}%)")
    print(f"  ... NO growth (wasted reads) : {n-len(grew):5d}  ({100*(n-len(grew))/n:4.1f}%)")
    print(f"  any factual field changed    : {len(factual):5d}  ({100*len(factual)/n:4.1f}%)")
    print(f"  => movers per 7 days         : {len(grew)*7.0/days:5.0f}")
    return {"common": common, "grew": grew, "days": days}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dates", nargs="+", default=DEFAULT_DATES,
                    help="end-of-pass snapshot dates, oldest first (>=2)")
    ap.add_argument("--write-ground-truth", metavar="PATH",
                    help="write the last interval's labels for grid_screen_test.py")
    args = ap.parse_args()
    if len(args.dates) < 2:
        ap.error("need at least two dates")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        print("snapshots:")
        snaps = {d: load(d, tmp) for d in args.dates}

        ivals = []
        for a, b in zip(args.dates, args.dates[1:]):
            ivals.append((a, b, interval(a, snaps[a], b, snaps[b])))

        if len(ivals) >= 2:
            (_, _, i1), (adate, _, i2) = ivals[-2], ivals[-1]
            common = i1["common"] & i2["common"]
            g1, g2 = i1["grew"] & common, i2["grew"] & common
            print(f"\n=== does prior growth predict future growth? "
                  f"(held out: last interval, n={len(common)}) ===")
            print(f"  base rate                   : {100*len(g2)/len(common):4.1f}%")
            for label, grp in (("grew in prior interval", g1),
                               ("did NOT grow in prior ", common - g1)):
                hit = len(grp & g2)
                print(f"  {label}      : n={len(grp):5d}  "
                      f"grew again {hit:5d}  ({100*hit/len(grp):4.1f}%)")

            # Tier from the state at the START of the predicted interval.
            # Tiering on the end state would leak the very movement being
            # predicted (key_date and on_auction_site both shift with it).
            ref = datetime.date.fromisoformat(adate)
            print("\n=== combined: heuristic tier x prior growth ===")
            cells = collections.defaultdict(set)
            for k in common:
                cells[(tier(snaps[adate][k], ref), k in g1)].add(k)
            print(f"  {'cell':34s} {'n':>5s} {'grew%':>7s}")
            for t in ("T0 imminent", "T1 active", "T2 scheduled-distant",
                      "T3 slow", "T4 dormant"):
                for prior in (True, False):
                    grp = cells[(t, prior)]
                    if len(grp) < 25:
                        continue
                    rate = 100 * len(grp & g2) / len(grp)
                    lbl = f"{t} / {'grew' if prior else 'quiet'} before"
                    print(f"  {lbl:34s} {len(grp):5d} {rate:6.1f}%")

        if args.write_ground_truth:
            a, b, iv = ivals[-1]
            A, B = snaps[a], snaps[b]
            truth = {
                k: {
                    "town": B[k].get("town"),
                    "grew": k in iv["grew"],
                    "entries_before": ec(A[k]),
                    "entries_after": ec(B[k]),
                    "bucket_before": A[k].get("lead_bucket"),
                    "bucket_after": B[k].get("lead_bucket"),
                    "judgment_granted_before": A[k].get("judgment_granted"),
                    "judgment_granted_after": B[k].get("judgment_granted"),
                }
                for k in iv["common"]
            }
            Path(args.write_ground_truth).write_text(
                json.dumps({"from": a, "to": b, "cases": truth},
                           indent=1, sort_keys=True))
            grew_n = sum(1 for v in truth.values() if v["grew"])
            print(f"\nground truth written: {args.write_ground_truth}")
            print(f"  {len(truth)} labelled dockets ({grew_n} grew, "
                  f"{len(truth)-grew_n} unchanged), interval {a} -> {b}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
