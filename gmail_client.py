"""Gmail client for reading emails by label.

Files required in the working directory:
- credentials.json (OAuth client secrets)
- gmail_token.json (created on first auth; separate from calendar token)
"""

from __future__ import annotations

import base64
import os.path
import re

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
TOKEN_FILE = "gmail_token.json"


class GmailClient:
    """Small wrapper around the Gmail API service."""

    def __init__(self):
        self.service = self._build_service()

    def _build_service(self):
        creds = None
        if os.path.exists(TOKEN_FILE):
            creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    "credentials.json", SCOPES
                )
                creds = flow.run_local_server(port=0)
            with open(TOKEN_FILE, "w") as f:
                f.write(creds.to_json())
        try:
            return build("gmail", "v1", credentials=creds)
        except HttpError as error:
            print(f"An error occurred: {error}")
            return None

    def find_label_id(self, label_name: str) -> str | None:
        """Return the label ID for a given label name (case-insensitive)."""
        if not self.service:
            return None
        try:
            result = self.service.users().labels().list(userId="me").execute()
            for label in result.get("labels", []):
                if label["name"].lower() == label_name.lower():
                    return label["id"]
            return None
        except HttpError as error:
            print(f"An error occurred: {error}")
            return None

    def list_labels(self) -> list[dict]:
        """Return all labels visible to the user."""
        if not self.service:
            return []
        try:
            result = self.service.users().labels().list(userId="me").execute()
            return result.get("labels", [])
        except HttpError as error:
            print(f"An error occurred: {error}")
            return []

    def get_messages(
        self,
        label_ids: list[str] | None = None,
        query: str = "",
        max_results: int = 100,
    ) -> list[dict]:
        """Return full message objects matching the given label IDs and/or query."""
        if not self.service:
            return []
        try:
            messages = []
            page_token = None
            while True:
                params: dict = {"userId": "me", "maxResults": min(max_results, 500)}
                if label_ids:
                    params["labelIds"] = label_ids
                if query:
                    params["q"] = query
                if page_token:
                    params["pageToken"] = page_token

                result = self.service.users().messages().list(**params).execute()
                batch = result.get("messages", [])
                messages.extend(batch)
                page_token = result.get("nextPageToken")
                if not page_token or len(messages) >= max_results:
                    break

            # Fetch full details for each message
            full_messages = []
            for msg in messages[:max_results]:
                full = self.service.users().messages().get(
                    userId="me", id=msg["id"], format="full"
                ).execute()
                full_messages.append(full)
            return full_messages
        except HttpError as error:
            print(f"An error occurred: {error}")
            return []


def get_header(message: dict, name: str) -> str:
    """Extract a header value from a Gmail message."""
    headers = message.get("payload", {}).get("headers", [])
    for h in headers:
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def get_body_text(message: dict) -> str:
    """Extract plain-text body from a Gmail message, recursing into nested multipart parts."""
    def _decode(data: str) -> str:
        return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")

    def _find_part(part: dict, mime: str) -> str | None:
        """Recursively search for the first part matching mime type."""
        if part.get("mimeType") == mime:
            data = part.get("body", {}).get("data", "")
            return _decode(data) if data else None
        for subpart in part.get("parts", []):
            result = _find_part(subpart, mime)
            if result is not None:
                return result
        return None

    payload = message.get("payload", {})

    # Prefer plain text; fall back to HTML with tags stripped
    text = _find_part(payload, "text/plain")
    if text:
        return text

    html = _find_part(payload, "text/html")
    if html:
        return re.sub(r"<[^>]+>", " ", html)

    return ""
