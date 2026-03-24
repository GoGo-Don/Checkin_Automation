# Athena Check-in Automation

Scripts that automate the weekly check-in tracking workflow for Athena scholars: checking whether meetings are scheduled, fetching Zoom summary emails from Gmail, and filling out Airtable check-in forms.

---

## Setup

### 1. Environment variables

Create a `.env` file in this directory:

```
AIRTABLE_TOKEN=your_airtable_personal_access_token
AIRTABLE_BASE_ID=your_base_id
AIRTABLE_TABLE_PROJECTS=your_table_name_or_id
MENTOR_NAME=Your Full Name
```

### 2. Google OAuth credentials

Place `credentials.json` (OAuth 2.0 client secrets from Google Cloud Console) in this directory.
Two separate token files will be created on first run:
- `token.json` — Google Calendar access
- `gmail_token.json` — Gmail read access

### 3. Browser session (for form filling)

Authenticate with the Airtable form once so Playwright can reuse the session:

```bash
python inspect_form.py --login
```

This opens a visible Firefox window. Log in to Airtable if prompted, then press Enter in the terminal. The session is saved to `.browser_session/`.

### 4. Dependencies

```bash
pip install requests python-dotenv google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client playwright playwright-stealth
playwright install firefox
```

---

## Main Scripts

### `checkin_summary_status.py` — The primary weekly workflow

Fetches Zoom check-in summary emails from Gmail, saves them locally per scholar, and optionally fills out Airtable check-in forms automatically.

```bash
# Save summaries only (default)
python checkin_summary_status.py

# Preview what would be filled without saving anything
python checkin_summary_status.py --dry-run

# Save summaries AND fill Airtable forms (asks per scholar)
python checkin_summary_status.py --fill-forms

# Fill forms with a visible browser window
python checkin_summary_status.py --fill-forms --visible

# Fill and auto-submit without confirmation prompts
python checkin_summary_status.py --fill-forms --auto-submit

# Check a different week
python checkin_summary_status.py --week-delta -1   # last week
python checkin_summary_status.py --week-delta 1    # next week

# Use a different Gmail label (default: "Check in Summaries")
python checkin_summary_status.py --label "My Label"

# Print diagnostic info (raw email counts, Gmail query, etc.)
python checkin_summary_status.py --debug
```

**What it does:**
1. Pulls all incomplete scholar/project entries from Airtable where you are the Dev Owner.
2. Fetches emails from the configured Gmail label in the current week (Tuesday–Monday).
3. Assigns emails to scholars by matching the scholar's first name in the subject line (strong match) or email body (weak/fallback match).
4. Saves the extracted Zoom meeting summary as a `.md` file under `checkin_summaries/<Scholar_Name>/YYYY-MM-DD.md`.
5. Optionally opens a headless Firefox browser and fills the Airtable Weekly Check-in Form for each scholar.

**Form fields filled automatically:**
| Field | Source |
|---|---|
| Meeting Status | Always set to "Check-in Happened" |
| Project | Matched from Airtable |
| Mentor | From `MENTOR_NAME` env var |
| Date of Check-in | From Google Calendar event |
| Duration | From calendar event; falls back to `0:30` |
| Check-in Notes | Quick Recap + Summary sections from email |
| Action Item (Scholar) | Lines attributed to scholar in "Next Steps" |
| Action Item (Yours) | Lines attributed to mentor; default if none found |
| Next Check-in Date | Next recurring calendar instance; defaults to next Tuesday |

---

### `scholar_meeting_status.py` — Check calendar bookings

Reports whether each of your scholars has a check-in meeting booked for the target week, and tags calendar events with `Athena Project: Scholar - Project Title` for future matching.

```bash
# Check current week (Tuesday–Monday)
python scholar_meeting_status.py

# Check a specific calendar
python scholar_meeting_status.py --calendar-id primary

# Check a different week
python scholar_meeting_status.py --week-delta -1   # last week
python scholar_meeting_status.py --week-delta 1    # next week
```

**Output:**
```
Week scanned (Tue–Mon): 2026-03-24 to 2026-03-30 (EDT)
Scholar/project entries: 8
Events scanned this week: 47

BOOKED     Alice Chen (ML Model for Climate Prediction)
NOT BOOKED Bob Smith (Web App for Nonprofit)
...

Summary: 7/8 scholars have a check-in booked this week.
```

**Event matching logic:**
1. Events tagged `Athena Project: Scholar - Project Title` in their description → definitive match.
2. Events tagged with a *different* `Athena Project:` entry → excluded.
3. Untagged events → fallback to first-name match (plus project keywords if two scholars share a first name).

After matching, the script patches the calendar event description to add the tag, so future runs use the faster definitive path.

---

## Support Scripts

### `fill_checkin_form.py` — Standalone form filler

Can be imported by `checkin_summary_status.py` or run directly to fill a form from a saved `.md` summary file.

```bash
python fill_checkin_form.py path/to/summary.md \
    --scholar "Alice Chen" \
    --project "ML Model for Climate Prediction" \
    --mentor "Your Name" \
    --date 2026-03-25 \
    --duration 0:45 \
    --visible \
    --auto-submit
```

| Option | Description |
|---|---|
| `summary_file` | Path to a `.md` checkin summary file (positional) |
| `--scholar` | Scholar's full name (required) |
| `--project` | Project title as it appears in Airtable (required) |
| `--mentor` | Mentor's full name (required) |
| `--date` | Check-in date in `YYYY-MM-DD` format; defaults to filename date |
| `--duration` | Duration in `h:mm` format; auto-detected from content if omitted |
| `--auto-submit` | Submit without confirmation prompt |
| `--visible` | Show the browser window |

### `inspect_form.py` — Debug the Airtable form

Prints all visible field labels, inputs, and dropdowns in the form. Useful when the form changes and automation needs updating.

```bash
python inspect_form.py           # headless, reuses saved session
python inspect_form.py --login   # visible window — interact manually, then press Enter
```

### `airtable_query_update.py` — Airtable client

`AirtableTable` class used by the other scripts. Handles pagination and rate-limit retries automatically.

### `calendar_quickstart.py` — Google Calendar client

`CalendarClient` class. Handles OAuth flow and token refresh. Requires `credentials.json`; writes `token.json` on first auth.

### `gmail_client.py` — Gmail client

`GmailClient` class. Read-only Gmail access. Requires `credentials.json`; writes `gmail_token.json` on first auth.

---

## File layout

```
automation/
├── checkin_summary_status.py   # Main weekly workflow
├── scholar_meeting_status.py   # Calendar booking checker
├── fill_checkin_form.py        # Airtable form filler (standalone + library)
├── airtable_query_update.py    # Airtable API client
├── calendar_quickstart.py      # Google Calendar client
├── gmail_client.py             # Gmail client
├── inspect_form.py             # Form inspection/debug tool
├── checkin_summaries/          # Saved email summaries (gitignored)
│   └── Scholar_Name/
│       └── YYYY-MM-DD.md
├── .env                        # Secrets (gitignored)
├── credentials.json            # Google OAuth secrets (gitignored)
├── token.json                  # Calendar OAuth token (gitignored)
├── gmail_token.json            # Gmail OAuth token (gitignored)
└── .browser_session/           # Playwright Firefox session (gitignored)
```
