"""Diagnose whether the pending-sale detail tables are paged.

Written 2026-12-15 after Matt's own reading of the listing showed at
least 14 Waterbury postings while fetch_live_sales parsed only 12, and
five dockets he could see were absent from the parse. _parse_town_detail
reads the rows of a single fetched page with no pagination handling, so
paging is the leading suspect -- but that is an inference from the code,
and the point of this script is to confirm it against the live page
rather than act on a guess.

Read-only: fetches the index and one town's detail page and prints what
the markup actually contains (row counts, any pager control, the dockets
parsed). Touches no checkpoint.

  CT_BOT_CHROMIUM_PATH=/opt/pw-browsers/chromium \
    python3 scripts/diagnose_auction_paging.py --town Waterbury
"""
import argparse
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

from ct_foreclosure_bot.auction_site import (
    BASE_URL, INDEX_URL, _fetch, _find_sales_table, _parse_town_detail,
    _parse_town_links,
)
from ct_foreclosure_bot.browser import launch_browser, new_context
from ct_foreclosure_bot.throttle import Throttle


def describe(html: str, label: str) -> None:
    soup = BeautifulSoup(html, "html.parser")
    table = _find_sales_table(soup)
    print(f"\n--- {label} ({len(html)} bytes) ---")
    if table is None:
        print("  NO sales table found")
        return

    # Rows belonging to THIS table, not to tables nested inside it.
    own_rows = [tr for tr in table.find_all("tr")
                if tr.find_parent("table") is table]
    nested = len(table.find_all("tr")) - len(own_rows)
    data_rows = [tr for tr in own_rows if len(tr.find_all("td")) >= 4]
    print(f"  rows in this table      : {len(own_rows)}  (plus {nested} in nested tables)")
    print(f"  rows with >= 4 cells    : {len(data_rows)}  <- what the parser keeps")
    parsed = _parse_town_detail(html)
    print(f"  dockets parsed          : {len(parsed)}")

    # A GridView pager is a row whose cell holds links calling __doPostBack
    # with a "Page$" argument; the page numbers tell us how much is unseen.
    pager_links = table.find_all("a", href=re.compile(r"Page\$", re.I))
    if pager_links:
        pages = sorted({a.get_text(strip=True) for a in pager_links})
        print(f"  PAGER FOUND             : {len(pager_links)} links -> pages {pages}")
        print("  => the table is PAGED and the parser only ever sees page 1")
    else:
        print("  pager                   : none found in the table")

    # Also look for a pager anywhere on the page, in case it sits outside.
    outside = [a for a in soup.find_all("a", href=re.compile(r"Page\$", re.I))
               if a not in pager_links]
    if outside:
        print(f"  pager links OUTSIDE the table: {len(outside)}")

    for row in data_rows[:40]:
        cells = [c.get_text(strip=True) for c in row.find_all("td")]
        print(f"     {cells[1][:22]:<22} {cells[2][:20]:<20} {cells[3][:40]}")


async def run(town: str) -> int:
    throttle = Throttle(min_delay=2.0, max_delay=3.0)
    async with async_playwright() as p:
        browser = await launch_browser(p, headless=True)
        context = await new_context(browser)
        try:
            index_html = await _fetch(context, throttle, INDEX_URL)
            links = _parse_town_links(index_html)
            print(f"town links on the index page: {len(links)}")
            soup = BeautifulSoup(index_html, "html.parser")
            want = None
            for a in soup.find_all("a", href=re.compile(r"PendPostbyTownDetails")):
                if town.lower() in a.get_text(strip=True).lower():
                    want = a.get("href", "").strip()
                    print(f"matched index link for {town!r}: {a.get_text(strip=True)!r}")
                    break
            if want is None:
                print(f"{town!r} is not on the index page. Town names present:")
                for a in soup.find_all("a", href=re.compile(r"PendPostbyTownDetails"))[:200]:
                    print("   ", a.get_text(strip=True))
                return 1
            detail_html = await _fetch(context, throttle, f"{BASE_URL}/{want}")
            describe(detail_html, f"{town} detail page")
        finally:
            await context.close()
            await browser.close()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--town", default="Waterbury")
    return asyncio.run(run(ap.parse_args().town))


sys.exit(main())
