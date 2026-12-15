"""Walk the whole pending-sale listing and report EVERY town's parse count.

fetch_statewide_auction_listing() folds each town's result into one dict
with `listing.update(...)` and only raises when the grand total is zero.
A town whose detail page fails to parse therefore contributes nothing and
says nothing -- the statewide figure just comes back smaller, which is
indistinguishable from "fewer properties are posted this week".

That is the shape of the 2026-12-15 discrepancy: the run parsed 85 sales
statewide, yet Waterbury's own page carries 14 and six of them were
absent from the parse. The row parser is fine (checked directly), so this
walks all towns and prints each one's count to find where the sales are
being lost.

Read-only. One throttled request per town, ~81 towns.

  CT_BOT_CHROMIUM_PATH=/opt/pw-browsers/chromium \
    python3 scripts/diagnose_auction_walk.py
"""
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

from ct_foreclosure_bot.auction_site import (
    BASE_URL, INDEX_URL, _fetch, _find_sales_table, _parse_town_detail,
)
from ct_foreclosure_bot.browser import launch_browser, new_context
from ct_foreclosure_bot.throttle import Throttle


async def run() -> int:
    throttle = Throttle(min_delay=2.0, max_delay=3.0)
    async with async_playwright() as p:
        browser = await launch_browser(p, headless=True)
        context = await new_context(browser)
        try:
            index_html = await _fetch(context, throttle, INDEX_URL)
            soup = BeautifulSoup(index_html, "html.parser")
            anchors = soup.find_all("a", href=re.compile(r"PendPostbyTownDetails"))
            towns = [(a.get_text(strip=True), a.get("href", "").strip()) for a in anchors]
            print(f"towns on the index page: {len(towns)}\n")

            total, zero_towns, failures = 0, [], []
            seen_dockets: dict[str, str] = {}
            collisions = []
            for name, href in towns:
                try:
                    html = await _fetch(context, throttle, f"{BASE_URL}/{href}")
                except Exception as exc:  # noqa: BLE001
                    failures.append((name, repr(exc)))
                    print(f"  {name:<22} FETCH FAILED {exc!r}")
                    continue
                parsed = _parse_town_detail(html)
                tbl = _find_sales_table(BeautifulSoup(html, "html.parser"))
                note = ""
                if not parsed:
                    zero_towns.append((name, len(html), tbl is not None))
                    note = f"  <- ZERO ({len(html)} bytes, table={'found' if tbl is not None else 'MISSING'})"
                for dk in parsed:
                    if dk in seen_dockets and seen_dockets[dk] != name:
                        collisions.append((dk, seen_dockets[dk], name))
                    seen_dockets[dk] = name
                total += len(parsed)
                print(f"  {name:<22} {len(parsed):>3}{note}")

            print(f"\nsum of per-town counts      : {total}")
            print(f"distinct dockets overall    : {len(seen_dockets)}")
            print(f"towns parsing to zero       : {len(zero_towns)}")
            for n, b, t in zero_towns:
                print(f"    {n:<22} {b} bytes, table {'found' if t else 'MISSING'}")
            print(f"fetch failures              : {len(failures)}")
            for n, e in failures:
                print(f"    {n:<22} {e}")
            if collisions:
                print(f"dockets claimed by 2+ towns : {len(collisions)}")
                for dk, a, b in collisions[:10]:
                    print(f"    {dk}  {a} / {b}")
        finally:
            await context.close()
            await browser.close()
    return 0


sys.exit(asyncio.run(run()))
