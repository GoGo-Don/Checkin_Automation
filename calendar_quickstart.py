"""Quickstart helpers for reading upcoming Google Calendar events.

Files required in the working directory:
- credentials.json (OAuth client secrets)
- token.json (created on first auth)
"""

import datetime
import os.path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# If modifying these scopes, delete the file token.json.
SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


class CalendarClient:
    """Small wrapper around the Google Calendar API service."""

    def __init__(self, scopes=None):
        """Initialize an authenticated Calendar API service."""
        self.scopes = scopes or SCOPES
        self.service = self._build_service()

    def _build_service(self):
        """Create the Google Calendar API service with OAuth credentials."""
        creds = None
        # token.json stores the user's access/refresh tokens after first auth.
        if os.path.exists("token.json"):
            creds = Credentials.from_authorized_user_file("token.json", self.scopes)
        # If there are no (valid) credentials available, let the user log in.
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    "credentials.json", self.scopes
                )
                creds = flow.run_local_server(port=0)
            # Save the credentials for the next run
            with open("token.json", "w") as token:
                token.write(creds.to_json())

        try:
            return build("calendar", "v3", credentials=creds)
        except HttpError as error:
            print(f"An error occurred: {error}")
            return None

    def list_calendars(self):
        """Return calendars visible to the user."""
        if not self.service:
            return []
        try:
            result = self.service.calendarList().list().execute()
            return result.get("items", [])
        except HttpError as error:
            print(f"An error occurred: {error}")
            return []

    def get_upcoming_events(self, n=10, calendar_id="primary"):
        """Return the next n upcoming events for a calendar."""
        if not self.service:
            return []
        try:
            now = datetime.datetime.now(tz=datetime.timezone.utc).isoformat()
            events_result = (
                self.service.events()
                .list(
                    calendarId=calendar_id,
                    timeMin=now,
                    maxResults=n,
                    singleEvents=True,
                    orderBy="startTime",
                )
                .execute()
            )
            return events_result.get("items", [])
        except HttpError as error:
            print(f"An error occurred: {error}")
            return []

    def get_event(self, event_id: str, calendar_id: str = "primary") -> dict | None:
        """Fetch a single event by ID."""
        if not self.service:
            return None
        try:
            return self.service.events().get(calendarId=calendar_id, eventId=event_id).execute()
        except HttpError as error:
            print(f"An error occurred fetching event {event_id}: {error}")
            return None

    def patch_event_description(self, event_id: str, description: str, calendar_id: str = "primary"):
        """Patch only the description field of a calendar event, without notifying invitees."""
        if not self.service:
            return
        try:
            self.service.events().patch(
                calendarId=calendar_id,
                eventId=event_id,
                sendUpdates="none",
                body={"description": description},
            ).execute()
        except HttpError as error:
            print(f"An error occurred patching event {event_id}: {error}")

    def print_upcoming_events(self, n=10, calendar_id="primary"):
        """Print the next n upcoming events for a calendar."""
        events = self.get_upcoming_events(n=n, calendar_id=calendar_id)
        if not events:
            print("No upcoming events found.")
            return
        print(f"Getting the upcoming {n} events")
        for event in events:
            start = event["start"].get("dateTime", event["start"].get("date"))
            print(start, event["summary"])
