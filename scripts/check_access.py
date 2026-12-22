"""Check whether the court site will serve THE CLIENT THIS PROJECT USES.

Saturday's check fetched the home page with curl, got HTTP 200, and
concluded the 403 block had lifted. It had not. On 2026-12-22, against
the same URL in the same minute:

    curl     -> HTTP 200
    chromium -> HTTP 403  "Connecticut Judicial Branch - Access Denied"
                "Your request was blocked by the Connecticut Judicial
                 Branch's security controls."
                Security Reference Number: 20261222...

The block is CLIENT-SPECIFIC. Everything this project does runs through
Playwright/Chromium, so a curl 200 says nothing about whether a run can
work -- and reporting it as "access restored" sent a scheduled task off
to run diagnostics that could not possibly succeed. Always probe with the
browser.

**A curl 200 IS NOT PERMISSION.** The site named this client and refused
it, with a reference number. Reaching the same pages with a different
HTTP client would be circumventing that refusal, not discovering that we
are allowed in. Do NOT rewrite any part of this project onto curl,
requests, httpx or anything else to get around a browser 403, and do not
treat the curl result as the real status. The legitimate route is
Judicial Branch support with the reference number -- the owner's call.

Exit codes, so a scheduled task can branch without parsing prose:
    0  served  -- the browser got a usable page
    3  blocked -- the browser got 403 / Access Denied
    4  down    -- 5xx, origin unreachable (transient, retry is fine)
    5  unclear -- anything else; read the output

  CT_BOT_CHROMIUM_PATH=/opt/pw-browsers/chromium python3 scripts/check_access.py

Makes exactly ONE request. It does not crawl, does not try alternate
paths, and must never be given a retry loop that spaces requests to slip
under a threshold.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import async_playwright

from ct_foreclosure_bot.browser import launch_browser, new_context
from ct_foreclosure_bot.search import SEARCH_URL

BLOCK_MARKERS = ("access denied", "security controls", "was blocked")


async def probe() -> int:
    async with async_playwright() as p:
        browser = await launch_browser(p, headless=True)
        try:
            page = await (await new_context(browser)).new_page()
            try:
                resp = await page.goto(SEARCH_URL, wait_until="domcontentloaded",
                                       timeout=45000)
            except Exception as e:
                print(f"REQUEST FAILED: {type(e).__name__}: {str(e)[:200]}")
                return 5
            status = resp.status if resp else 0
            title = await page.title()
            try:
                body = (await page.inner_text("body"))[:400]
            except Exception:
                body = ""
            print(f"url    : {page.url}")
            print(f"status : HTTP {status}")
            print(f"title  : {title}")

            blocked = (status == 403
                       or any(m in title.lower() for m in BLOCK_MARKERS)
                       or any(m in body.lower() for m in BLOCK_MARKERS))
            if blocked:
                print("\nVERDICT: BLOCKED -- the browser client is refused.")
                ref = [ln.strip() for ln in body.splitlines()
                       if "20" in ln and len(ln.strip()) > 12]
                for ln in ref[-2:]:
                    print(f"  {ln}")
                print("\nDo NOT switch clients to get around this, and do not")
                print("report a curl 200 as access. See this file's docstring.")
                return 3
            if 500 <= status < 600:
                print("\nVERDICT: DOWN -- origin unreachable. Transient; retry is fine.")
                return 4
            if status == 200:
                form = await page.locator(
                    "#ctl00_ContentPlaceHolder1_ddlCaseType").count()
                print(f"search form present: {'yes' if form else 'NO'}")
                if form:
                    print("\nVERDICT: SERVED -- the browser got a usable search form.")
                    return 0
                print("\nVERDICT: UNCLEAR -- 200 but no search form. Inspect before running.")
                return 5
            print("\nVERDICT: UNCLEAR -- unexpected status.")
            return 5
        finally:
            await browser.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(probe()))
