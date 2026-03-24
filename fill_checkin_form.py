"""Parse checkin email content and fill the Airtable Weekly Check-in Form.

Uses the saved Firefox session from inspect_form.py --login.

Can be imported into checkin_summary_status.py or run standalone:
    python fill_checkin_form.py --help
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
from pathlib import Path

from playwright.sync_api import sync_playwright, Page, TimeoutError as PWTimeoutError
from playwright_stealth import Stealth

FORM_URL = "https://airtable.com/app1e9Kp1UzXAvgMB/pag0WSH4ZUb7IyE77"
USER_DATA_DIR = str(Path(__file__).parent / ".browser_session")

DEFAULT_DURATION = "0:30"
DEFAULT_CHECKIN_TIME = "12:00pm"
DEFAULT_MENTOR_ACTIONS = "Support and mentor the scholar to complete this week's tasks"


def next_tuesday(from_date: dt.date | None = None) -> dt.date:
    """Return the date of the next Tuesday (never today, always at least 7 days if today is Tuesday)."""
    base = from_date or dt.date.today()
    days = ((1 - base.weekday()) % 7) or 7
    return base + dt.timedelta(days=days)


# ─── Content parsing ──────────────────────────────────────────────────────────

def _section_text(content: str, start_pattern: str, end_patterns: list[str]) -> str:
    """Extract text between a start heading and the first matching end heading."""
    start = re.search(start_pattern, content, re.IGNORECASE)
    if not start:
        return ""
    end_pos = len(content)
    for pat in end_patterns:
        m = re.search(pat, content[start.end():], re.IGNORECASE)
        if m:
            end_pos = min(end_pos, start.end() + m.start())
    return content[start.end():end_pos].strip()


def parse_checkin_content(content: str, scholar_first: str, mentor_first: str) -> dict:
    """
    Parse extracted checkin email content into structured fields.

    Returns:
        quick_recap      – the Quick recap paragraph
        full_notes       – Quick recap + all Summary subsections (for Check-in Notes)
        scholar_actions  – next-step bullet lines attributed to the scholar
        mentor_actions   – next-step bullet lines attributed to the mentor
        duration         – extracted duration string if found, else ""
    """
    section_headings = [r"\bnext steps\b", r"\bsummary\b", r"\bquick recap\b"]

    quick_recap = _section_text(content, r"\bquick recap\b", [r"\bnext steps\b", r"\bsummary\b"])

    next_steps_raw = _section_text(content, r"\bnext steps\b", [r"\bsummary\b"])

    # Everything from Summary onwards (may have multiple subsections)
    summary_match = re.search(r"(?m)^\s*summary\s*$", content, re.IGNORECASE)
    summary_text = content[summary_match.start():].strip() if summary_match else ""

    # Split next steps by name prefix  "Yi: ..." / "Gaurang: ..."
    scholar_lines, mentor_lines, other_lines = [], [], []
    for line in next_steps_raw.splitlines():
        stripped = line.strip(" \t•-–*")
        if not stripped:
            continue
        if re.match(rf"^{re.escape(scholar_first)}\s*:", stripped, re.IGNORECASE):
            task = re.sub(rf"^{re.escape(scholar_first)}\s*:\s*", "", stripped, flags=re.IGNORECASE)
            scholar_lines.append(f"- {task}")
        elif re.match(rf"^{re.escape(mentor_first)}\s*:", stripped, re.IGNORECASE):
            task = re.sub(rf"^{re.escape(mentor_first)}\s*:\s*", "", stripped, flags=re.IGNORECASE)
            mentor_lines.append(f"- {task}")
        else:
            other_lines.append(f"- {stripped}")

    # Unattributed next steps go to scholar by default
    scholar_lines.extend(other_lines)

    # Try to extract duration from common Zoom patterns e.g. "45 minutes", "1 hour 3 min"
    duration = ""
    dur_match = re.search(
        r"(?:duration|length)[:\s]+(\d+\s*(?:h(?:our)?s?)?(?:\s*\d+\s*(?:min(?:ute)?s?)?)?)",
        content, re.IGNORECASE
    )
    if dur_match:
        raw = dur_match.group(1).strip()
        # Normalise to h:mm
        hrs = re.search(r"(\d+)\s*h", raw, re.IGNORECASE)
        mins = re.search(r"(\d+)\s*m", raw, re.IGNORECASE)
        h = int(hrs.group(1)) if hrs else 0
        m = int(mins.group(1)) if mins else int(re.search(r"(\d+)", raw).group(1)) if not hrs else 0
        duration = f"{h}:{m:02d}"

    full_notes_parts = []
    if quick_recap:
        full_notes_parts.append(f"Quick Recap\n\n{quick_recap}")
    if summary_text:
        full_notes_parts.append(summary_text)
    full_notes = "\n\n".join(full_notes_parts)

    return {
        "quick_recap": quick_recap,
        "full_notes": full_notes,
        "scholar_actions": "\n".join(scholar_lines),
        "mentor_actions": "\n".join(mentor_lines),
        "duration": duration,
    }


# ─── Form filling ─────────────────────────────────────────────────────────────

def _type_into_search_and_pick(page: Page, search_term: str):
    """Type into whatever search input is currently focused/open and click the first result."""
    page.wait_for_timeout(800)
    page.keyboard.type(search_term, delay=60)
    page.wait_for_timeout(1500)
    first_option = page.locator("[role='option']").first
    first_option.wait_for(timeout=5000)
    first_option.click()
    page.wait_for_timeout(500)


def fill_form(
    page: Page,
    project_name: str,       # "Scholar Name - Project Title"
    mentor_name: str,
    date: dt.date | None,    # None = leave field blank (user fills manually)
    parsed: dict,
    duration: str = "",      # override parsed duration if provided
    next_checkin_date: dt.date | None = None,
    auto_submit: bool = False,
):
    """
    Fill the Weekly Check-in Form for one scholar/project.

    Reloads the page first for a clean state.
    Pauses for confirmation before submitting unless auto_submit=True.
    """
    page.goto(FORM_URL, wait_until="load", timeout=60000)
    page.wait_for_timeout(3000)
    page.bring_to_front()

    try:
        return _fill_form_inner(page, project_name, mentor_name, date, parsed, duration, next_checkin_date, auto_submit)
    except Exception as e:
        page.screenshot(path="form_error.png", full_page=True)
        print(f"  ERROR: {e}")
        print("  Screenshot at point of failure saved to form_error.png")
        raise


def _dismiss_any_picker(page: Page):
    """Press Escape and click body to close any open date picker or dropdown."""
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    page.locator("body").click(position={"x": 10, "y": 10})
    page.wait_for_timeout(300)


def _fill_rich_text(page: Page, tutorial_id: str, text: str):
    """Fill an Airtable Quill rich-text editor by its data-tutorial-selector-id."""
    editor = page.locator(f"[data-tutorial-selector-id='{tutorial_id}'] [contenteditable='true']").first
    editor.scroll_into_view_if_needed()
    editor.click()
    page.wait_for_timeout(200)
    # Clear any existing content (Ctrl+A → Delete) before typing
    page.keyboard.press("Control+a")
    page.keyboard.press("Backspace")
    page.wait_for_timeout(200)
    page.keyboard.insert_text(text)
    page.wait_for_timeout(300)
    _dismiss_any_picker(page)


def _screenshot_step(page: Page, name: str):
    path = f"form_step_{name}.png"
    page.screenshot(path=path, full_page=True)
    print(f"  [screenshot] {path}")


def _fill_form_inner(
    page: Page,
    project_name: str,
    mentor_name: str,
    date: dt.date | None,
    parsed: dict,
    duration: str,
    next_checkin_date: dt.date | None,
    auto_submit: bool,
):
    form = page.locator("main, [role='main'], form").first

    # ── 1. Meeting Status → "Check-in Happened" ───────────────────────────────
    print("  [1] Setting Meeting Status...")
    status_box = form.locator("[role='combobox']").first
    status_box.scroll_into_view_if_needed()
    status_box.click()
    page.wait_for_timeout(800)
    page.locator("[role='option']", has_text="Check-in Happened").first.click()
    page.wait_for_timeout(2500)  # wait for conditional fields to render
    _screenshot_step(page, "1_meeting_status")

    # ── 2. Project ────────────────────────────────────────────────────────────
    print("  [2] Setting Project...")
    scholar_first = project_name.split()[0]

    # Remove any pre-filled project by clicking its × / delete button
    delete_selector = "[aria-label='Delete'], [aria-label='Remove'], [title='Delete'], [title='Remove']"
    removed = 0
    while form.locator(delete_selector).count() > 0:
        form.locator(delete_selector).first.click()
        page.wait_for_timeout(400)
        removed += 1
    if removed:
        print(f"     removed {removed} pre-filled project(s)")

    add_project_btn = form.locator("text=Add project")
    if add_project_btn.count() > 0:
        add_project_btn.first.scroll_into_view_if_needed()
        add_project_btn.first.click()
    else:
        form.locator("[role='button']").filter(has_text=scholar_first).first.click()
    _type_into_search_and_pick(page, scholar_first)
    _screenshot_step(page, "2_project")

    # ── 3. Mentor ─────────────────────────────────────────────────────────────
    print("  [3] Setting Mentor...")
    mentor_first = mentor_name.split()[0]
    mentor_already_set = form.locator(f"text={mentor_first}").count() > 0
    if mentor_already_set:
        print(f"     already set to {mentor_first}, skipping")
    elif form.locator("text=Add member").count() > 0:
        form.locator("text=Add member").first.scroll_into_view_if_needed()
        form.locator("text=Add member").first.click()
        _type_into_search_and_pick(page, mentor_first)
        _dismiss_any_picker(page)
    _screenshot_step(page, "3_mentor")

    # ── 4. Date + Time of Check-in ──────────────────────────────────────────
    if date:
        print(f"  [4] Setting Date of Check-in: {date.isoformat()}")
        date_input = form.locator("input[placeholder='mmmm d, yyyy']").first
        date_input.scroll_into_view_if_needed()
        date_input.click(click_count=3)
        date_input.type(date.strftime("%B %-d, %Y"), delay=50)
        page.wait_for_timeout(500)
        _dismiss_any_picker(page)
    else:
        print("  [4] Date of Check-in — no calendar date found, leaving blank")

    # Time input (in the same row as date) — default 12:00pm
    checkin_time = parsed.get("checkin_time", "") or DEFAULT_CHECKIN_TIME
    time_inputs = form.locator("input[placeholder*='h:mm']")
    if time_inputs.count() > 0:
        print(f"  [4b] Setting Time: {checkin_time}")
        time_input = time_inputs.first
        time_input.click(click_count=3)
        time_input.type(checkin_time, delay=50)
        page.wait_for_timeout(500)
        _dismiss_any_picker(page)
    _screenshot_step(page, "4_date")

    # Apply defaults
    effective_next_checkin = next_checkin_date or (next_tuesday(date) if date else None)
    effective_mentor_actions = parsed["mentor_actions"] or DEFAULT_MENTOR_ACTIONS
    effective_duration = duration or parsed.get("duration", "") or DEFAULT_DURATION

    # ── 5. Duration ───────────────────────────────────────────────────────────
    dur = effective_duration
    dur_input = page.locator("[data-tutorial-selector-id='pageCellLabelPairDuration'] input").first
    if dur_input.count() > 0:
        print(f"  [5] Setting Duration: {dur}")
        dur_input.scroll_into_view_if_needed()
        dur_input.click(click_count=3)
        dur_input.type(dur, delay=50)
        page.wait_for_timeout(300)
        _dismiss_any_picker(page)
    else:
        print("  [5] Duration field not found — skipping")

    _screenshot_step(page, "5_duration")

    # ── 6. Check-in Notes ─────────────────────────────────────────────────────
    print("  [6] Filling Check-in Notes...")
    _fill_rich_text(page, "pageCellLabelPairCheckInNotes", parsed["full_notes"])
    _screenshot_step(page, "6_checkin_notes")

    # ── 7. Internal Notes — leave blank ──────────────────────────────────────

    # ── 8. Action Item (Scholars) ────────────────────────────────────────────
    print("  [8] Filling Action Items (Scholars)...")
    _fill_rich_text(page, "pageCellLabelPairActionItemScholars", parsed["scholar_actions"])
    _screenshot_step(page, "8_scholar_actions")

    # ── 9. Action Item (Yours) ───────────────────────────────────────────────
    print("  [9] Filling Action Items (Yours)...")
    _fill_rich_text(page, "pageCellLabelPairActionItemYours", effective_mentor_actions)
    _screenshot_step(page, "9_mentor_actions")

    # ── 10. Next Check-in Date ────────────────────────────────────────────────
    if effective_next_checkin:
        print(f"  [10] Setting Next Check-in Date: {effective_next_checkin.isoformat()}")
        # "Have you planned the next check-in?" is the first combobox after the heading
        next_checkin_combo = page.locator("text='Next Check-in Date'").locator("xpath=following::div[@role='combobox'][1]")
        next_checkin_combo.scroll_into_view_if_needed()
        next_checkin_combo.click()
        page.wait_for_timeout(800)
        page.locator("[role='option']", has_text="Yes").first.click()
        page.wait_for_timeout(2000)  # wait for conditional date field to render

        # Fill the new date input that appeared after selecting Yes
        next_date_input = page.locator("input[placeholder='mmmm d, yyyy']").last
        next_date_input.scroll_into_view_if_needed()
        next_date_input.click(click_count=3)
        next_date_input.type(effective_next_checkin.strftime("%B %-d, %Y"), delay=50)
        page.wait_for_timeout(500)
        _dismiss_any_picker(page)
        _screenshot_step(page, "10_next_checkin_date")

    # ── 11. Confirm & submit ──────────────────────────────────────────────────
    page.screenshot(path="form_prefill.png", full_page=True)
    print("  Pre-submit screenshot saved to form_prefill.png")

    if not auto_submit:
        answer = input("  Submit form? [y/N]: ").strip().lower()
        if answer != "y":
            print("  Skipped.")
            return False

    page.get_by_role("button", name="Submit").click()
    page.wait_for_timeout(3000)
    page.screenshot(path="form_submitted.png", full_page=True)
    print("  Submitted. Screenshot saved to form_submitted.png")
    return True


# ─── Browser context helper ───────────────────────────────────────────────────

def make_browser_context(playwright, headless: bool = True):
    launch_kwargs = dict(user_data_dir=USER_DATA_DIR, headless=headless)
    context = playwright.firefox.launch_persistent_context(**launch_kwargs)
    return context


# ─── Standalone CLI ───────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Fill the Airtable Weekly Check-in Form from a saved summary file.")
    parser.add_argument("summary_file", help="Path to a saved .md summary file")
    parser.add_argument("--scholar", required=True, help="Scholar full name")
    parser.add_argument("--project", required=True, help="Project title (as in Airtable)")
    parser.add_argument("--mentor", required=True, help="Mentor full name")
    parser.add_argument("--date", help="Check-in date YYYY-MM-DD (defaults to file name date)")
    parser.add_argument("--duration", default="", help="Duration in h:mm format")
    parser.add_argument("--auto-submit", action="store_true", help="Submit without confirmation prompt")
    parser.add_argument("--visible", action="store_true", help="Show browser window")
    args = parser.parse_args()

    content = Path(args.summary_file).read_text(encoding="utf-8")
    scholar_first = args.scholar.split()[0]
    mentor_first = args.mentor.split()[0]
    parsed = parse_checkin_content(content, scholar_first, mentor_first)

    if args.date:
        date = dt.date.fromisoformat(args.date)
    else:
        # Try to get date from filename e.g. 2026-03-23.md
        stem = Path(args.summary_file).stem
        try:
            date = dt.date.fromisoformat(stem)
        except ValueError:
            date = dt.date.today()

    print(f"Scholar:          {args.scholar}")
    print(f"Project:          {args.project}")
    print(f"Date:             {date.isoformat()}")
    print(f"Duration:         {args.duration or parsed['duration'] or '(not found)'}")
    print(f"Scholar actions:  {len(parsed['scholar_actions'].splitlines())} items")
    print(f"Mentor actions:   {len(parsed['mentor_actions'].splitlines())} items")
    print(f"Notes length:     {len(parsed['full_notes'])} chars")

    with sync_playwright() as p:
        context = make_browser_context(p, headless=not args.visible)
        page = context.new_page()
        Stealth().apply_stealth_sync(page)
        fill_form(
            page,
            project_name=args.project,
            mentor_name=args.mentor,
            date=date,
            parsed=parsed,
            duration=args.duration,
            auto_submit=args.auto_submit,
        )
        context.close()


if __name__ == "__main__":
    main()
