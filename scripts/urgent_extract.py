"""Build the compact call-list that gets uploaded to Google Drive.

Why a small extract rather than the workbook: the Drive connector takes
file contents inline only -- there is no upload-from-path -- so the 1.9 MB
statewide_leads.xlsx would cost roughly 652,000 tokens to send, and a
CSV of the whole HOT sheet is no better. This cut is ~9 KB, which fits.

It is deliberately the *urgent* slice, not a truncation: HOT cases whose
sale date or law day falls within --days (default 45), which is the set
that is actually actionable this month. The full list stays available as
the workbook in git and as the chat attachment.

  python3 scripts/urgent_extract.py --output urgent.csv
  python3 scripts/urgent_extract.py --days 30 --output urgent.csv
"""
import argparse
import csv
import sys
from pathlib import Path

KEEP = ["Town", "Street Address", "Key Date", "Key Date Type",
        "Days to Key Date", "Judgment Type"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workbook", default="statewide_leads.xlsx")
    ap.add_argument("--days", type=int, default=45,
                    help="include HOT cases whose key date is this many days out or fewer")
    ap.add_argument("--output", required=True)
    args = ap.parse_args()

    from openpyxl import load_workbook
    wb = load_workbook(args.workbook, read_only=True)
    hdr = [c.value for c in next(wb["HOT"].iter_rows(min_row=1, max_row=1))]
    missing = [k for k in KEEP if k not in hdr]
    if missing:
        wb.close()
        raise SystemExit(f"workbook is missing expected columns: {missing}")
    idx = [hdr.index(k) for k in KEEP]
    di = hdr.index("Days to Key Date")

    rows = []
    for r in wb["HOT"].iter_rows(min_row=2, values_only=True):
        try:
            d = int(r[di])
        except (TypeError, ValueError):
            continue            # no key date on record: not actionable by date
        if 0 <= d <= args.days:  # negative = sale already held
            rows.append([("" if r[i] is None else r[i]) for i in idx])
    wb.close()
    rows.sort(key=lambda x: (int(x[KEEP.index("Days to Key Date")]), x[0]))

    out = Path(args.output)
    with out.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(KEEP)
        w.writerows(rows)
    size = out.stat().st_size
    print(f"{len(rows)} HOT cases within {args.days} days -> {out} "
          f"({size/1024:.0f} KB, ~{size//4:,} tokens to upload)")
    return 0


sys.exit(main())
