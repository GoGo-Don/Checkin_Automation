"""Minimal Airtable query helpers for a single base/table.

Env vars required:
- AIRTABLE_TOKEN
- AIRTABLE_BASE_ID
- AIRTABLE_TABLE_PROJECTS
- MENTOR_NAME
"""

import os
import time

import requests
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("AIRTABLE_TOKEN")
BASE_ID = os.getenv("AIRTABLE_BASE_ID")
TABLE = os.getenv("AIRTABLE_TABLE_PROJECTS")
MENTOR_NAME = os.getenv("MENTOR_NAME", "")

if not TOKEN or not BASE_ID or not TABLE:
    raise SystemExit(
        "Missing env vars: AIRTABLE_TOKEN, AIRTABLE_BASE_ID, AIRTABLE_TABLE_PROJECTS"
    )

API_BASE = f"https://api.airtable.com/v0/{BASE_ID}/{TABLE}"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}


class AirtableTable:
    """Lightweight Airtable table client."""

    def __init__(self, base_id: str, table: str, token: str):
        self.base_id = base_id
        self.table = table
        self.token = token
        self.api_base = f"https://api.airtable.com/v0/{self.base_id}/{self.table}"
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def _request(
        self, method: str, params: dict | list | None = None, url: str | None = None, **kwargs
    ):
        """Airtable request with simple 429 retry."""
        while True:
            request_url = url or self.api_base
            if method == "GET":
                resp = requests.get(
                    request_url,
                    headers=self.headers,
                    params=params,
                    timeout=30,
                    **kwargs,
                )
            else:
                resp = requests.request(
                    method,
                    request_url,
                    headers=self.headers,
                    params=params,
                    timeout=30,
                    **kwargs,
                )

            if resp.status_code == 429:
                retry_after = int(resp.headers.get("retry-after", "1"))
                time.sleep(retry_after)
                continue
            if not resp.ok:
                raise RuntimeError(f"Airtable error {resp.status_code}: {resp.text}")
            return resp.json()

    def query_all_records(
        self,
        filter_by_formula: str | None = None,
        view: str | None = None,
        fields: list[str] | None = None,
        page_size: int = 100,
    ):
        """
        Fetch all records from the table, paging until complete.

        Args:
            filter_by_formula: Airtable formula string for filtering results.
            view: Optional view name to constrain records.
            fields: Optional list of field names to return (saves bandwidth).
            page_size: Airtable page size (max 100).
        """
        records = []
        offset = None

        while True:
            params = {"pageSize": page_size}
            if filter_by_formula:
                params["filterByFormula"] = filter_by_formula
            if view:
                params["view"] = view
            if offset:
                params["offset"] = offset

            if fields:
                params_list = [(k, v) for k, v in params.items()]
                for f in fields:
                    params_list.append(("fields[]", f))
                data = self._request("GET", params=params_list)
            else:
                data = self._request("GET", params=params)

            records.extend(data.get("records", []))
            offset = data.get("offset")
            if not offset:
                break

        return records

    def create_record(self, fields: dict):
        """Create a single record. Override to enforce schemas."""
        payload = {"fields": fields}
        return self._request("POST", json=payload)

    def update_record(self, record_id: str, fields: dict):
        """Update a single record by id. Override to enforce schemas."""
        payload = {"fields": fields}
        url = f"{self.api_base}/{record_id}"
        return self._request("PATCH", params=None, json=payload, url=url)

    def delete_record(self, record_id: str):
        """Delete a single record by id."""
        url = f"{self.api_base}/{record_id}"
        return self._request("DELETE", params=None, url=url)

def test_func(records):
    """Example: group records by scholar and print a subset."""
    projects = {}
    scholar = "Aagam Jain"
    milestones = []
    for record in records:
        projects[record["fields"]["Scholar (from Project)"].strip()] = record["fields"][
            "Project Name (from Project)"
        ].strip()
        if record["fields"]["Scholar (from Project)"].strip() == scholar:
            milestones.append(record)
    print(milestones)


#if __name__ == "__main__":
#    # === 1) Query condition ===
#    # Example: find records where Status == "Pending"
#    owner = "Gaurang Garg"
#    filter_by_formula = f'{{Owner}} = "{owner}"'
#
#    table = AirtableTable(BASE_ID, TABLE, TOKEN)
#    # Optional controls for a smaller payload:
#    view = None
#    fields = ["Scholar (from Project)", "Project Name (from Project)"]
#
#    print("Querying...")
#    records = query_all_records(
#        filter_by_formula=filter_by_formula, view=view, fields=fields
#    )
#    print(f"Found {len(records)} records")
