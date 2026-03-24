"""Check if each scholar/project from Airtable has a calendar meeting this week.

Usage:
    python scholar_meeting_status.py
    python scholar_meeting_status.py --calendar-id primary
"""

from __future__ import annotations

import argparse
import datetime as dt
from collections import Counter
from typing import Iterable

from airtable_query_update import AirtableTable, BASE_ID, TABLE, TOKEN, MENTOR_NAME
from calendar_quickstart import CalendarClient

SCHOLAR_FIELD = "Project"   # "Scholar Name - Project Title"; Scholar field holds linked IDs only
DEV_OWNER_FIELD = "Dev Owner"
PROGRESS_FIELD = "Progress %"  # stored as decimal: 1 = 100%


def normalize(text: str) -> str:
    return " ".join(text.lower().strip().split())


def get_scholar_projects(table: AirtableTable) -> list[tuple[str, str]]:
    """Return list of (scholar_name, project_title) for all matching incomplete projects."""
    if not MENTOR_NAME:
        raise SystemExit("Missing env var: MENTOR_NAME")
    # Progress % is stored as decimal (1 = 100%), so < 1 means incomplete
    filter_formula = (
        f"AND("
        f'FIND(LOWER("{MENTOR_NAME}"), LOWER({{{DEV_OWNER_FIELD}}}))'
        f", {{{PROGRESS_FIELD}}} < 1"
        f")"
    )
    records = table.query_all_records(
        filter_by_formula=filter_formula,
        fields=[SCHOLAR_FIELD],
    )
    results = []
    for record in records:
        fields = record.get("fields", {})
        project = fields.get(SCHOLAR_FIELD)
        if not isinstance(project, str):
            continue
        parts = project.split(" - ", 1)
        scholar = parts[0].strip()
        title = parts[1].strip() if len(parts) > 1 else ""
        if not scholar:
            continue
        results.append((scholar, title))

    return sorted(results, key=lambda x: x[0].lower())


def get_current_week_bounds(tz: dt.tzinfo, week_delta: int = 0) -> tuple[dt.datetime, dt.datetime]:
    now = dt.datetime.now(tz=tz)
    # Week runs Tuesday–Monday; (weekday - 1) % 7 gives days since last Tuesday
    days_since_tuesday = (now.weekday() - 1) % 7
    start_of_week = (now - dt.timedelta(days=days_since_tuesday)).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    start_of_week += dt.timedelta(weeks=week_delta)
    end_of_week = start_of_week + dt.timedelta(days=7)
    return start_of_week, end_of_week


def iter_week_events(
    client: CalendarClient, calendar_id: str, tz: dt.tzinfo, week_delta: int = 0
) -> Iterable[dict]:
    if not client.service:
        return []

    start_of_week, end_of_week = get_current_week_bounds(tz, week_delta=week_delta)
    time_min = start_of_week.astimezone(dt.timezone.utc).isoformat()
    time_max = end_of_week.astimezone(dt.timezone.utc).isoformat()

    page_token = None
    events: list[dict] = []

    while True:
        params = {
            "calendarId": calendar_id,
            "timeMin": time_min,
            "timeMax": time_max,
            "maxResults": 2500,
            "singleEvents": True,
            "orderBy": "startTime",
        }
        if page_token:
            params["pageToken"] = page_token

        response = client.service.events().list(**params).execute()
        events.extend(response.get("items", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return events


def get_event_duration(event: dict) -> str:
    """Return event duration as 'h:mm', or '' if unavailable."""
    start_raw = event.get("start", {}).get("dateTime", "")
    end_raw = event.get("end", {}).get("dateTime", "")
    if not start_raw or not end_raw:
        return ""
    delta = dt.datetime.fromisoformat(end_raw) - dt.datetime.fromisoformat(start_raw)
    total_mins = int(delta.total_seconds() // 60)
    h, m = divmod(total_mins, 60)
    return f"{h}:{m:02d}"


def get_event_date(event: dict) -> dt.date:
    """Return the local date of a calendar event's start time."""
    start = event.get("start", {})
    raw = start.get("dateTime") or start.get("date", "")
    if not raw:
        return dt.date.today()
    if "T" in raw:
        return dt.datetime.fromisoformat(raw).date()
    return dt.date.fromisoformat(raw)


def get_next_checkin_date(
    client: CalendarClient, event: dict, calendar_id: str
) -> dt.date | None:
    """Return the date of the next recurring instance after the given event, or None."""
    if not client.service:
        return None
    recurring_id = event.get("recurringEventId")
    if not recurring_id:
        return None

    event_date = get_event_date(event)
    time_min = (
        dt.datetime.combine(event_date + dt.timedelta(days=1), dt.time.min)
        .astimezone(dt.timezone.utc)
        .isoformat()
    )
    try:
        result = client.service.events().instances(
            calendarId=calendar_id,
            eventId=recurring_id,
            timeMin=time_min,
            maxResults=1,
        ).execute()
        instances = result.get("items", [])
        if instances:
            return get_event_date(instances[0])
    except Exception:
        pass
    return None


def event_search_blob(event: dict) -> str:
    parts: list[str] = []

    summary = event.get("summary")
    if isinstance(summary, str):
        parts.append(summary)

    description = event.get("description")
    if isinstance(description, str):
        parts.append(description)

    location = event.get("location")
    if isinstance(location, str):
        parts.append(location)

    attendees = event.get("attendees", [])
    if isinstance(attendees, list):
        for attendee in attendees:
            if not isinstance(attendee, dict):
                continue
            display_name = attendee.get("displayName")
            email = attendee.get("email")
            if isinstance(display_name, str):
                parts.append(display_name)
            if isinstance(email, str):
                parts.append(email)

    return normalize(" ".join(parts))


PROJECT_TAG = "Athena Project"


def find_matching_events(
    scholar: str,
    project_title: str,
    is_duplicate: bool,
    events: list[dict],
    event_blobs: list[str],
) -> list[dict]:
    """Return calendar events that match this scholar.

    Priority:
    1. Events tagged with 'Athena Project: {scholar} - {project_title}' → definitive match.
    2. Events tagged with a *different* 'Athena Project:' entry → excluded.
    3. Untagged events → fall back to first-name match (+ project keywords for duplicates).
    """
    tag_line = normalize(f"{PROJECT_TAG}: {scholar} - {project_title}")
    tag_prefix = normalize(f"{PROJECT_TAG}:")

    first_name = normalize(scholar.split()[0])
    project_keywords = [normalize(w) for w in project_title.split() if len(w) > 3] if is_duplicate else []

    matched = []
    for event, blob in zip(events, event_blobs):
        # Check for definitive tag match
        if tag_line in blob:
            matched.append(event)
            continue

        # Exclude if tagged for a different scholar's project
        if tag_prefix in blob:
            continue

        # Untagged fallback: first-name (+ project keywords for duplicates)
        if first_name not in blob:
            continue
        if is_duplicate and not any(kw in blob for kw in project_keywords):
            continue
        matched.append(event)
    return matched


def patch_project_into_events(
    matched_events: list[dict],
    scholar: str,
    project_title: str,
    calendar: CalendarClient,
    calendar_id: str,
) -> None:
    """Add 'Athena Project: Scholar - Title' to the description of each matched event (idempotent).

    For recurring events, patches the master event so all occurrences are updated.
    Already-tagged events are skipped. No email notifications are sent to invitees.
    """
    tag_line = f"{PROJECT_TAG}: {scholar} - {project_title}"
    patched_masters: set[str] = set()

    for event in matched_events:
        recurring_id = event.get("recurringEventId")

        if recurring_id:
            # Patch the master event once so all occurrences inherit the change
            if recurring_id in patched_masters:
                continue
            master = calendar.get_event(recurring_id, calendar_id=calendar_id)
            if not master:
                continue
            existing = master.get("description") or ""
            if tag_line not in existing:
                new_description = f"{existing}\n{tag_line}".strip()
                calendar.patch_event_description(recurring_id, new_description, calendar_id=calendar_id)
            patched_masters.add(recurring_id)
        else:
            existing = event.get("description") or ""
            if tag_line in existing:
                continue
            new_description = f"{existing}\n{tag_line}".strip()
            calendar.patch_event_description(event["id"], new_description, calendar_id=calendar_id)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report whether each Airtable scholar/project has a meeting this week."
    )
    parser.add_argument("--calendar-id", default="primary", help="Google Calendar ID")
    parser.add_argument("--week-delta", type=int, default=0,
                        help="Week offset (0=current, -1=last week, +1=next week)")
    args = parser.parse_args()

    table = AirtableTable(BASE_ID, TABLE, TOKEN)
    scholar_projects = get_scholar_projects(table)

    # Detect scholars whose full name appears more than once (e.g. two Jai Goels)
    name_counts = Counter(name for name, _ in scholar_projects)
    duplicates = {name for name, count in name_counts.items() if count > 1}

    local_tz = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
    start_of_week, end_of_week = get_current_week_bounds(local_tz, week_delta=args.week_delta)
    calendar = CalendarClient()
    events = list(iter_week_events(calendar, calendar_id=args.calendar_id, tz=local_tz, week_delta=args.week_delta))
    event_blobs = [event_search_blob(event) for event in events]

    week_end_inclusive = (end_of_week - dt.timedelta(days=1)).date().isoformat()
    timezone_label = start_of_week.tzname() or str(local_tz)
    print(f"Week scanned (Tue–Mon): {start_of_week.date().isoformat()} to {week_end_inclusive} ({timezone_label})")
    print(f"Scholar/project entries: {len(scholar_projects)}")
    print(f"Events scanned this week: {len(events)}")
    print()

    booked_count = 0
    for scholar, project_title in scholar_projects:
        is_dup = scholar in duplicates
        matched = find_matching_events(scholar, project_title, is_dup, events, event_blobs)
        status = "BOOKED" if matched else "NOT BOOKED"
        label = f"{scholar} ({project_title})" if project_title else scholar
        print(f"{status:10} {label}")
        if matched:
            booked_count += 1
            patch_project_into_events(matched, scholar, project_title, calendar, args.calendar_id)

    print()
    print(f"Summary: {booked_count}/{len(scholar_projects)} scholars have a check-in booked this week.")


if __name__ == "__main__":
    main()
