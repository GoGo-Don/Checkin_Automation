"""Inspect the Airtable checkin form and print all visible field labels.

--login: opens a real Firefox window. Set the form to the state you want
         (e.g. select Meeting Status = Check-in Happened so conditional fields appear),
         then press Enter. The script captures everything visible in the form.

Subsequent runs (no --login flag) reuse the saved session headlessly.

Usage:
    python inspect_form.py --login   # visible window, interact manually first
    python inspect_form.py           # headless, reuses saved session
"""

import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

FORM_URL = "https://airtable.com/app1e9Kp1UzXAvgMB/pag0WSH4ZUb7IyE77"
USER_DATA_DIR = str(Path(__file__).parent / ".browser_session")


def dump_form_state(page):
    """Print all labels, inputs and select-like elements scoped to the form body (excludes sidebar)."""

    # Airtable renders the form in a <main> or a top-level content wrapper;
    # exclude the left sidebar by scoping to the largest non-nav container.
    form = page.locator("main, [role='main'], form").first

    print("\n=== Visible field labels ===")
    labels = form.locator("label, [class*='label' i], [class*='fieldName' i]").all_text_contents()
    seen = set()
    for t in labels:
        t = t.strip()
        if t and t not in seen:
            seen.add(t)
            print(f"  - {repr(t)}")

    print("\n=== Inputs / textareas ===")
    for el in form.locator("input, textarea").all():
        ph = el.get_attribute("placeholder") or ""
        al = el.get_attribute("aria-label") or ""
        tag = el.evaluate("e => e.tagName.toLowerCase()")
        print(f"  <{tag}> placeholder={repr(ph)} aria-label={repr(al)}")

    print("\n=== Dropdown / select triggers (role=button or combobox) ===")
    for el in form.locator("[role='button'], [role='combobox'], [aria-haspopup]").all():
        txt = el.inner_text().strip()
        role = el.get_attribute("role") or ""
        if txt:
            print(f"  role={repr(role)} text={repr(txt[:80])}")

    print("\n=== Full visible text in form (for debugging) ===")
    print(form.inner_text()[:2000])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--login", action="store_true",
                        help="Open visible Firefox window; interact with form, then press Enter")
    args = parser.parse_args()

    headless = not args.login

    with sync_playwright() as p:
        launch_kwargs = dict(user_data_dir=USER_DATA_DIR, headless=headless)
        if not headless:
            context = p.firefox.launch_persistent_context(channel="firefox", **launch_kwargs)
        else:
            context = p.firefox.launch_persistent_context(**launch_kwargs)

        page = context.new_page()
        Stealth().apply_stealth_sync(page)

        print(f"Opening {FORM_URL} ...")
        page.goto(FORM_URL, wait_until="load", timeout=60000)
        page.wait_for_timeout(4000)

        if args.login:
            print("\nSet the form to the state you want to inspect")
            print("(e.g. select Meeting Status = Check-in Happened so all fields appear)")
            print("Then press Enter here...")
            input()
            page.wait_for_timeout(1000)

        page.screenshot(path="form_screenshot.png", full_page=True)
        print("Screenshot saved to form_screenshot.png")

        dump_form_state(page)
        context.close()


if __name__ == "__main__":
    main()
