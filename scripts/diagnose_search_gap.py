"""Find out why some posted-for-auction cases never appear in a town search.

On 2026-12-18, after the dedup fix recovered 456 cases, 37 of the 186
statewide pending-sale postings were still absent from the sheet -- and
every one of them for the same reason: no town search has ever returned
that docket, so it never reached processed_dockets at all. That is not a
dedup or rule-matching problem; discovery simply never sees them.

search.submit_town_search() hard-codes case_status="Active Cases". The
leading suspect is that a case which has reached judgment and been posted
for public auction is no longer carried as "Active" by the site, so the
very cases furthest along -- the most urgent leads -- are filtered out of
discovery by the search form itself.

This prints the real options of each dropdown, then runs the same town
search under each Case Status value and reports which of the known-missing
dockets each one returns. Read-only: no checkpoint writes.

  CT_BOT_CHROMIUM_PATH=/opt/pw-browsers/chromium \
    python3 scripts/diagnose_search_gap.py --town Waterbury
"""
import argparse
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import async_playwright

from ct_foreclosure_bot.browser import launch_browser, new_context
from ct_foreclosure_bot.search import (
    SEARCH_URL, _norm_town, open_search_form, parse_results_table,
    parse_total_records, submit_town_search,
)
from ct_foreclosure_bot.throttle import Throttle

# Waterbury postings Matt read off the official listing that discovery has
# never returned. 6093439 is 89 Elmwood Ave, still missing after the
# dedup fix; the rest were recovered and are here as controls -- a status
# that finds the controls but not 6093439 tells us something different
# from one that finds none of them.
PROBE = {
    "UWYCV266093439S": "89 Elmwood Ave (still missing)",
    "UWYCV266097008S": "231 Gaylord Dr (recovered)",
    "UWYCV266096234S": "155 Orange St (recovered)",
    "UWYCV256090221S": "30 Sharon Rd #8 (recovered)",
    "UWYCV266096959S": "178 Hope St (recovered)",
}


def norm(d: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", d.upper())


async def dropdown_options(page) -> None:
    for label, sel in (
        ("Case Type", "#ctl00_ContentPlaceHolder1_ddlCaseType"),
        ("Property Type", "#ctl00_ContentPlaceHolder1_ddlPropertyType"),
        ("Case Status", "#ctl00_ContentPlaceHolder1_ddlCaseStatus"),
    ):
        opts = await page.eval_on_selector_all(
            f"{sel} option", "els => els.map(e => e.label || e.textContent.trim())")
        print(f"  {label:<14}: {opts}")


async def try_status(page, throttle, town, status) -> None:
    html = await submit_town_search(page, throttle, town, case_status=status)
    total = parse_total_records(html)
    rows = parse_results_table(html, town)
    kept = [r for r in rows if _norm_town(r.city_town) == _norm_town(town)]
    found = {norm(r.docket_no) for r in rows}
    print(f"\n  Case Status = {status!r}")
    print(f"    records reported     : {total}")
    print(f"    rows on page 1       : {len(rows)}  (exact-town {len(kept)})")
    for dk, what in PROBE.items():
        mark = "FOUND" if norm(dk) in found else "  -  "
        print(f"      {mark}  {dk:<18} {what}")


async def run(town: str) -> int:
    throttle = Throttle(min_delay=2.0, max_delay=3.0)
    async with async_playwright() as p:
        browser = await launch_browser(p, headless=True)
        context = await new_context(browser)
        page = await context.new_page()
        try:
            await open_search_form(page, throttle)
            print(f"search form dropdowns ({SEARCH_URL}):")
            await dropdown_options(page)

            opts = await page.eval_on_selector_all(
                "#ctl00_ContentPlaceHolder1_ddlCaseStatus option",
                "els => els.map(e => e.label || e.textContent.trim())")
            print(f"\nprobing {town} under each Case Status value "
                  f"(page 1 only -- enough to tell presence from absence):")
            for status in opts:
                try:
                    await try_status(page, throttle, town, status)
                except Exception as exc:  # noqa: BLE001
                    print(f"\n  Case Status = {status!r} -> FAILED {exc!r}")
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
