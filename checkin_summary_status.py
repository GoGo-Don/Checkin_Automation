"""Check how many checkin summary emails exist this week for each scholar,
and save the extracted content locally organised by scholar and date.

Usage:
    python checkin_summary_status.py                     # save summaries only
    python checkin_summary_status.py --dry-run           # print mappings, save/fill nothing
    python checkin_summary_status.py --fill-forms        # save + fill Airtable forms
    python checkin_summary_status.py --fill-forms --visible   # same, with visible browser
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import textwrap
from email.utils import parsedate_to_datetime
from pathlib import Path

from airtable_query_update import AirtableTable, BASE_ID, TABLE, TOKEN, MENTOR_NAME
from gmail_client import GmailClient, get_header, get_body_text
from scholar_meeting_status import (
    get_scholar_projects,
    get_current_week_bounds,
    normalize,
    get_event_date,
    get_event_duration,
    get_next_checkin_date,
    find_matching_events,
    iter_week_events,
    event_search_blob,
)
from calendar_quickstart import CalendarClient
from fill_checkin_form import parse_checkin_content, fill_form, make_browser_context, next_tuesday, DEFAULT_DURATION, DEFAULT_MENTOR_ACTIONS
from playwright.sync_api import sync_playwright
from playwright_stealth import Stealth

LABEL_NAME = "Check in Summaries"
SUMMARIES_DIR = Path(__file__).parent / "checkin_summaries"
MIN_WORDS = 200


# ─── Email fetching ───────────────────────────────────────────────────────────

def get_week_checkin_emails(gmail: GmailClient, label_name: str, debug: bool = False, week_delta: int = 0) -> list[dict]:
    """Return all emails under the given label received in the target week (Tue–Mon)."""
    local_tz = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
    start_of_week, end_of_week = get_current_week_bounds(local_tz, week_delta=week_delta)

    after = start_of_week.strftime("%Y/%m/%d")
    before = end_of_week.strftime("%Y/%m/%d")
    query = f"after:{after} before:{before}"

    if debug:
        print(f"[debug] Gmail query: label={repr(label_name)}  q={repr(query)}")

    label_id = gmail.find_label_id(label_name)
    if not label_id:
        print(f"Label '{label_name}' not found. Available labels:")
        for lbl in sorted(gmail.list_labels(), key=lambda l: l["name"]):
            print(f"  {lbl['name']}")
        return []

    return gmail.get_messages(label_ids=[label_id], query=query)


# ─── Content extraction ───────────────────────────────────────────────────────

def extract_checkin_content(body: str) -> str:
    """Extract from 'Meeting summary' heading, stripping branding above and Zoom footer below."""
    match = re.search(r"meeting summary", body, re.IGNORECASE)
    if not match:
        return ""
    content = body[match.start():]

    footer_patterns = [
        r"AI can make mistakes[\.\s]",
        r"Please rate the accuracy",
        r"Edit summary",
        r"Thank you,\s*\n\s*Zoom",
        r"Zoom Support Team",
        r"support\.zoom\.us",
        r"Zoom\.com",
        r"55 Almaden Blvd",
    ]
    earliest = len(content)
    for pattern in footer_patterns:
        m = re.search(pattern, content, re.IGNORECASE)
        if m and m.start() < earliest:
            earliest = m.start()

    return content[:earliest].strip()


def has_legit_content(body: str) -> bool:
    content = extract_checkin_content(body)
    if not content:
        return False
    lower = content.lower()
    return "next steps" in lower or bool(re.search(r"\bsummary\b", lower))


def email_subject_matches(scholar: str, email: dict) -> bool:
    """Strong match: scholar's first name appears in the subject line."""
    first_name = normalize(scholar.split()[0])
    subject = normalize(get_header(email, "subject"))
    return first_name in subject


def email_body_matches(scholar: str, email: dict) -> bool:
    """Weak match: scholar's first name appears in the extracted checkin content."""
    first_name = normalize(scholar.split()[0])
    content = normalize(extract_checkin_content(get_body_text(email)))
    return first_name in content


def assign_emails_to_scholars(
    scholar_projects: list[tuple[str, str]],
    legit_emails: list[dict],
) -> dict[tuple[str, str], list[dict]]:
    """
    Assign emails to scholars using subject-first, exclusive matching.

    Pass 1: claim emails whose subject contains the scholar's first name.
            Once claimed, that email is removed from the pool.
    Pass 2: for scholars that got nothing in pass 1, try body matching
            against only the unclaimed emails.
    """
    claimed: set[str] = set()   # email ids already assigned
    assignments: dict[tuple[str, str], list[dict]] = {sp: [] for sp in scholar_projects}

    # Pass 1 — subject matches (strong signal, exclusive)
    for sp in scholar_projects:
        scholar, _ = sp
        for email in legit_emails:
            eid = email["id"]
            if eid not in claimed and email_subject_matches(scholar, email):
                assignments[sp].append(email)
                claimed.add(eid)

    # Pass 2 — body matches against unclaimed emails only
    unclaimed = [e for e in legit_emails if e["id"] not in claimed]
    for sp in scholar_projects:
        scholar, _ = sp
        if assignments[sp]:
            continue  # already matched in pass 1
        for email in unclaimed:
            if email_body_matches(scholar, email):
                assignments[sp].append(email)
                # Don't mark as claimed here — body matches are weak and
                # multiple scholars could legitimately share an email

    return assignments


def get_email_date(email: dict) -> dt.date:
    date_str = get_header(email, "date")
    try:
        return parsedate_to_datetime(date_str).date()
    except Exception:
        return dt.date.today()


# ─── Local storage ────────────────────────────────────────────────────────────

def scholar_folder(scholar: str) -> Path:
    folder = SUMMARIES_DIR / scholar.replace(" ", "_")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def save_summary(scholar: str, date: dt.date, content: str) -> Path:
    path = scholar_folder(scholar) / f"{date.isoformat()}.md"
    path.write_text(content, encoding="utf-8")
    return path


def approve_short_summary(scholar: str, date: dt.date, content: str, word_count: int) -> bool:
    print()
    print(f"  {'─' * 60}")
    print(f"  SHORT SUMMARY ({word_count} words) — {scholar} / {date.isoformat()}")
    print(f"  {'─' * 60}")
    preview = content[:400].replace("\n", "\n  ")
    print(f"  {preview}")
    if len(content) > 400:
        print(f"  ... [{len(content) - 400} more chars]")
    print(f"  {'─' * 60}")
    return input("  Save this summary? [y/N]: ").strip().lower() == "y"


# ─── Dry-run display ──────────────────────────────────────────────────────────

def print_field_mapping(scholar: str, project_title: str, date: dt.date, content: str, next_checkin_date: dt.date | None = None):
    """Print a full breakdown of what would be sent to each form field."""
    scholar_first = scholar.split()[0]
    mentor_first = MENTOR_NAME.split()[0] if MENTOR_NAME else ""
    parsed = parse_checkin_content(content, scholar_first, mentor_first)

    sep = "═" * 64
    thin = "─" * 64
    def box(label, value):
        print(f"  {thin}")
        print(f"  FIELD: {label}")
        print(f"  {thin}")
        if value:
            for line in textwrap.wrap(value, width=60) if "\n" not in value else value.splitlines():
                print(f"    {line}")
        else:
            print("    (empty)")

    print(f"\n  {sep}")
    print(f"  SANITY CHECK — {scholar} ({project_title})")
    print(f"  {sep}")
    box("Projects",             f"{scholar} - {project_title}")
    box("Meeting Status",       "Check-in Happened")
    box("Mentor",               MENTOR_NAME)
    box("Date of Check-in",     date.strftime("%B %-d, %Y"))
    box("Duration",             parsed["duration"] or f"{DEFAULT_DURATION} (default)")
    box("Check-in Notes",       parsed["full_notes"][:600] + ("…" if len(parsed["full_notes"]) > 600 else ""))
    box("Internal Notes",       "(left blank)")
    box("Action Item (Scholar)", parsed["scholar_actions"])
    box("Action Item (Yours)",  parsed["mentor_actions"] or f"{DEFAULT_MENTOR_ACTIONS} (default)")
    effective_next = next_checkin_date or next_tuesday(date)
    box("Next Check-in Date",   effective_next.strftime("%B %-d, %Y") + ("" if next_checkin_date else " (default: next Tuesday)"))
    print(f"  {sep}\n")


# ─── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fetch checkin summary emails and save them locally per scholar."
    )
    parser.add_argument("--label", default=LABEL_NAME, help="Gmail label name")
    parser.add_argument("--debug", action="store_true", help="Print diagnostic info")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print field mappings only — do not save files or fill forms")
    parser.add_argument("--fill-forms", action="store_true",
                        help="Fill Airtable checkin forms after saving")
    parser.add_argument("--auto-submit", action="store_true",
                        help="Submit forms without confirmation prompt")
    parser.add_argument("--visible", action="store_true",
                        help="Show browser window when filling forms")
    parser.add_argument("--week-delta", type=int, default=0,
                        help="Week offset (0=current, -1=last week, +1=next week)")
    args = parser.parse_args()

    table = AirtableTable(BASE_ID, TABLE, TOKEN)
    scholar_projects = get_scholar_projects(table)

    local_tz = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
    start_of_week, end_of_week = get_current_week_bounds(local_tz, week_delta=args.week_delta)
    week_end_inclusive = (end_of_week - dt.timedelta(days=1)).date().isoformat()
    timezone_label = start_of_week.tzname() or str(local_tz)

    print(f"Week scanned (Tue–Mon): {start_of_week.date().isoformat()} to {week_end_inclusive} ({timezone_label})")
    print(f"Scholar/project entries: {len(scholar_projects)}")
    if args.dry_run:
        print("  *** DRY RUN — nothing will be saved or submitted ***")

    gmail = GmailClient()
    emails = get_week_checkin_emails(gmail, args.label, debug=args.debug, week_delta=args.week_delta)

    if args.debug:
        print(f"[debug] Raw emails fetched: {len(emails)}")
        for e in emails:
            subj = get_header(e, "subject")
            body = get_body_text(e)
            content = extract_checkin_content(body)
            legit = has_legit_content(body)
            print(f"  subject={repr(subj[:60])}  legit={legit}  content_preview={repr(content[:120])}")

    legit_emails = [e for e in emails if has_legit_content(get_body_text(e))]
    print(f"Checkin emails this week: {len(emails)}  |  with legit content: {len(legit_emails)}")
    print()

    # Load calendar events once for date lookups
    calendar = CalendarClient()
    cal_events = list(iter_week_events(calendar, calendar_id="primary", tz=local_tz, week_delta=args.week_delta))
    cal_blobs = [event_search_blob(e) for e in cal_events]
    from collections import Counter as _Counter
    _name_counts = _Counter(name for name, _ in scholar_projects)
    _duplicates = {name for name, count in _name_counts.items() if count > 1}

    assignments = assign_emails_to_scholars(scholar_projects, legit_emails)
    to_fill: list[tuple[str, str, dt.date, str, dt.date | None, str]] = []

    for scholar, project_title in scholar_projects:
        all_matches = assignments[(scholar, project_title)]
        display_label = f"{scholar} ({project_title})" if project_title else scholar
        flag = "  OK" if all_matches else "MISSING"
        print(f"{flag}  [{len(all_matches)}]  {display_label}")

        if not all_matches:
            continue

        # Get calendar event for this scholar to extract dates
        is_dup = scholar in _duplicates
        cal_matched = find_matching_events(scholar, project_title, is_dup, cal_events, cal_blobs)
        cal_event = cal_matched[0] if cal_matched else None
        cal_date = get_event_date(cal_event) if cal_event else None
        cal_duration = get_event_duration(cal_event) if cal_event else ""
        next_date = get_next_checkin_date(calendar, cal_event, "primary") if cal_event else None

        # Keep only the most recent email per scholar to avoid duplicates
        best = max(all_matches, key=get_email_date)
        body = get_body_text(best)
        content = extract_checkin_content(body)
        # Use calendar event date; None means the date field will be left blank
        date = cal_date
        word_count = len(content.split())

        if args.dry_run:
            print_field_mapping(scholar, project_title, date, content, next_date)
            continue

        date_str = date.isoformat() if date else get_email_date(best).isoformat()
        save_path = scholar_folder(scholar) / f"{date_str}.md"
        if save_path.exists():
            print(f"         already saved: {save_path}")
            to_fill.append((scholar, project_title, date, content, next_date, cal_duration))
            continue

        if word_count < MIN_WORDS:
            approved = approve_short_summary(scholar, date, content, word_count)
            if not approved:
                print(f"         skipped (not approved)")
                continue

        path = save_summary(scholar, date or get_email_date(best), content)
        print(f"         saved ({word_count} words): {path}")
        to_fill.append((scholar, project_title, date, content, next_date, cal_duration))

    if args.dry_run or not args.fill_forms or not to_fill:
        return

    print(f"\n{'─'*60}")
    print(f"Filling {len(to_fill)} Airtable checkin form(s)...")
    with sync_playwright() as p:
        context = make_browser_context(p, headless=not args.visible)
        page = context.new_page()
        Stealth().apply_stealth_sync(page)
        for scholar, project_title, date, content, next_date, cal_duration in to_fill:
            scholar_first = scholar.split()[0]
            mentor_first = MENTOR_NAME.split()[0] if MENTOR_NAME else ""
            parsed = parse_checkin_content(content, scholar_first, mentor_first)
            full_project = f"{scholar} - {project_title}" if project_title else scholar
            date_str = date.isoformat() if date else "(no calendar date)"
            print(f"\n  → {scholar} ({project_title}) / {date_str}")
            print(f"     duration: {cal_duration or '(not found, using default)'}")
            print(f"     next check-in: {next_date.isoformat() if next_date else 'not found'}")
            if not args.auto_submit:
                answer = input("     Fill form for this scholar? [y/N]: ").strip().lower()
                if answer != "y":
                    print("     Skipped.")
                    continue
            fill_form(
                page,
                project_name=full_project,
                mentor_name=MENTOR_NAME,
                date=date,
                parsed=parsed,
                duration=cal_duration,
                next_checkin_date=next_date,
                auto_submit=args.auto_submit,
            )
        context.close()


if __name__ == "__main__":
    main()
