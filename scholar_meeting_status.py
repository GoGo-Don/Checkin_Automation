"""Check if each unique scholar from Airtable has a calendar meeting this week.

Usage:
    python scholar_meeting_status.py
    python scholar_meeting_status.py --calendar-id primary
"""

from __future__ import annotations

import argparse
import datetime as dt
from typing import Iterable

from airtable_query_update import AirtableTable, BASE_ID, TABLE, TOKEN
from calendar_quickstart import CalendarClient

SCHOLAR_FIELD = "Scholar (from Project)"


def normalize(text: str) -> str:
    return " ".join(text.lower().strip().split())


def get_unique_scholars(table: AirtableTable) -> list[str]:
    records = table.query_all_records(fields=[SCHOLAR_FIELD])
    scholars: dict[str, str] = {}

    for record in records:
        fields = record.get("fields", {})
        scholar = fields.get(SCHOLAR_FIELD)
        if not isinstance(scholar, str):
            continue
        scholar = scholar.strip()
        if not scholar:
            continue

        key = normalize(scholar)
        if key not in scholars:
            scholars[key] = scholar

    return sorted(scholars.values(), key=lambda s: s.lower())


def get_current_week_bounds(tz: dt.tzinfo) -> tuple[dt.datetime, dt.datetime]:
    now = dt.datetime.now(tz=tz)
    start_of_week = (now - dt.timedelta(days=now.weekday())).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    end_of_week = start_of_week + dt.timedelta(days=7)
    return start_of_week, end_of_week


def iter_week_events(client: CalendarClient, calendar_id: str, tz: dt.tzinfo) -> Iterable[dict]:
    if not client.service:
        return []

    start_of_week, end_of_week = get_current_week_bounds(tz)
    time_min = start_of_week.astimezone(dt.timezone.utc).isoformat()
    time_max = end_of_week.astimezone(dt.timezone.utc).isoformat()

    page_token = None
    events: list[dict] = []

    while True:
        params = {
            "calendarId": calendar_id,
            "timeMin": time_min,
            "maxResults": 2500,
            "singleEvents": True,
            "orderBy": "startTime",
        }
        params["timeMax"] = time_max
        if page_token:
            params["pageToken"] = page_token

        response = client.service.events().list(**params).execute()
        events.extend(response.get("items", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return events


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


def scholar_has_meeting(scholar: str, event_blobs: list[str]) -> bool:
    needle = normalize(scholar)
    return any(needle in blob for blob in event_blobs)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Report whether each unique Airtable scholar has a meeting this week."
    )
    parser.add_argument("--calendar-id", default="primary", help="Google Calendar ID")
    args = parser.parse_args()

    table = AirtableTable(BASE_ID, TABLE, TOKEN)
    scholars = get_unique_scholars(table)

    local_tz = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
    start_of_week, end_of_week = get_current_week_bounds(local_tz)
    calendar = CalendarClient()
    events = list(iter_week_events(calendar, calendar_id=args.calendar_id, tz=local_tz))
    event_blobs = [event_search_blob(event) for event in events]

    week_end_inclusive = (end_of_week - dt.timedelta(days=1)).date().isoformat()
    timezone_label = start_of_week.tzname() or str(local_tz)
    print(f"Week scanned: {start_of_week.date().isoformat()} to {week_end_inclusive} ({timezone_label})")
    print(f"Unique scholars found: {len(scholars)}")
    print(f"Events scanned this week: {len(events)}")
    print()

    for scholar in scholars:
        status = "BOOKED" if scholar_has_meeting(scholar, event_blobs) else "NOT BOOKED"
        print(f"{status:10} {scholar}")


if __name__ == "__main__":
    main()
