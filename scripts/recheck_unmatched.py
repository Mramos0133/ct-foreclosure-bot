"""Let discovery look again at dockets it once saw and did not match.

THE BUG THIS FIXES. processed_dockets records every docket discovery has
examined, matched or not, and the next run skips anything already there.
For a matched case that is right -- it is on the sheet and gets rechecked
through the update path. For an UNMATCHED one it is permanently wrong: a
case with no judgment motion yet is recorded matched=0, and the dedup then
guarantees it is never looked at again, however far the case later
progresses. The cases that were too early when first seen are exactly the
ones that become the best leads.

Found on 2026-12-15 from real evidence: five Waterbury properties posted
for public auction on 01/09 and 01/16/2027 were absent from the sheet.
Four of them had been examined in July and August 2026 and recorded
matched=0, before they had a judgment. They have since reached judgment
and been posted for sale, and no number of full statewide runs could ever
have found them. 3380 dockets were in that state.

Checkpoint.clear_unmatched_dockets() was written for precisely this and
had no callers anywhere in the project.

WHAT IT COSTS. Every docket cleared is re-examined by the next discovery
pass at roughly one throttled request each, and any that now match cost a
full scrape on top. Clearing all 3380 adds hours to a run, so the default
is age-based: only dockets last examined more than --older-than days ago
are cleared, which is the population whose status has had time to change.
Re-examining something seen last week buys nothing.

  python3 scripts/recheck_unmatched.py --dry-run
  python3 scripts/recheck_unmatched.py --older-than 30
  python3 scripts/recheck_unmatched.py --towns Waterbury --older-than 0
"""
import argparse
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ct_foreclosure_bot.checkpoint import Checkpoint

REPO = Path(__file__).resolve().parent.parent


def parse_args():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--checkpoint-db", default="statewide_checkpoint.sqlite3")
    p.add_argument("--older-than", type=int, default=30,
                   help="Only clear unmatched dockets last examined more than this many "
                        "days ago (default 30). 0 clears them regardless of age.")
    p.add_argument("--towns", nargs="*",
                   help="Limit to these towns. Default: every town.")
    p.add_argument("--dry-run", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    db = REPO / args.checkpoint_db
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.older_than)

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = list(con.execute(
        "SELECT docket_no, town, processed_at FROM processed_dockets WHERE matched = 0"))
    total_cases = con.execute("SELECT COUNT(*) FROM case_results").fetchone()[0]
    con.close()

    def too_old(stamp: str) -> bool:
        if args.older_than <= 0:
            return True
        try:
            return datetime.fromisoformat(stamp) < cutoff
        except (TypeError, ValueError):
            return True  # unparseable timestamp: treat as stale, it is old bookkeeping

    want_towns = set(args.towns) if args.towns else None
    targets = [(d, t, p) for d, t, p in rows
               if too_old(p) and (want_towns is None or t in want_towns)]

    print(f"cases on the sheet                    : {total_cases}")
    print(f"unmatched dockets on record           : {len(rows)}")
    print(f"  ...matching the filters, to re-look : {len(targets)}")
    if args.older_than > 0:
        print(f"  (filter: last examined before {cutoff.date()}"
              f"{', towns ' + ', '.join(sorted(want_towns)) if want_towns else ''})")

    by_month: dict[str, int] = {}
    by_town: dict[str, int] = {}
    for _d, t, p in targets:
        by_month[str(p)[:7]] = by_month.get(str(p)[:7], 0) + 1
        by_town[t or "?"] = by_town.get(t or "?", 0) + 1
    if by_month:
        print("\n  by month last examined:")
        for k in sorted(by_month):
            print(f"    {k}   {by_month[k]}")
    if by_town:
        top = sorted(by_town.items(), key=lambda kv: -kv[1])[:12]
        print("\n  busiest towns:")
        for t, n in top:
            print(f"    {t:<20} {n}")

    est_min = len(targets) * 2.5 / 60
    print(f"\n  re-examining these costs at least ~{est_min:.0f} min of throttled requests,")
    print("  plus a full scrape for each one that now matches.")

    if args.dry_run:
        print("\ndry run -- nothing cleared")
        return 0
    if not targets:
        print("\nnothing to clear")
        return 0

    # clear_unmatched_dockets takes SQL LIKE patterns and only ever deletes
    # rows with matched = 0, so exact docket numbers are safe to pass: a
    # matched docket can never be removed by it even if one were listed.
    cp = Checkpoint(str(db))
    try:
        cleared = 0
        batch = [d for d, _t, _p in targets]
        for i in range(0, len(batch), 500):
            cleared += cp.clear_unmatched_dockets(batch[i:i + 500])
    finally:
        cp.close()
    print(f"\ncleared {cleared} unmatched dockets -- the next discovery pass will "
          f"examine them again")
    print("Run scripts/start_fresh_update.py then the usual run_leg loop to pick them up.")
    return 0


sys.exit(main())
