# sar_d4h_client

Shared **D4H Team Manager API v3** client for internal SAR tooling.

Raw / unreleased — not on PyPI. Requires Python 3.9+. Install via editable path or git URL.

## In scope / out of scope

| In this repo | Not in this repo |
|--------------|------------------|
| Auth, context, HTTP `get_request` | Connect Rocket sync policy |
| Member/team/attendance endpoints | CalTopo audit UI / matching rules |
| Operational roster helpers | Org YAML (`sar_config`) |
| Cross-system name key helpers | Consumer CLI scripts |

Business logic stays in consumer projects. Prefer extending this client only when another project would reuse the same API call.

## Consumers

| Project | Path (sibling) |
|---------|----------------|
| CR D4H Auto Sync | `../CR D4H Auto Sync` |
| caltopo-d4h-role-sync | `../caltopo-d4h-role-sync` |
| D4H-Sync-MFC | `../D4H-Sync-MFC` |

Open those folders **and** this repo in one Cursor / VS Code multi-root workspace when changing the client from a consumer task.

## Install (sibling project)

```bash
pip install -e ../sar_d4h_client
```

Or list in the consumer `requirements.txt`:

```
-e ../sar_d4h_client
```

## Modules

| Module | Role |
|--------|------|
| `d4h_client.py` | `D4HClient`, `D4HAPIError` (Official D4H API v3) |
| `d4h_costing.py` | `D4HCostingClient`, `D4HCostingError` (undocumented costing AJAX web API) |
| `d4h_costing_poc.py` | CLI PoC to retrieve and edit activity costing (event 355917) |
| `name_utils.py` | `normalize_name_loose`, `name_match_keys`, `names_loosely_match` |
| `d4h_probe.py` | Read-only auth / roster shape check (run as a script) |

## D4H API v3 & Costing Data Architecture

Official D4H API Reference:
- [D4H Team Manager API v3 Documentation](https://api.team-manager.us.d4h.com/v3/docs)
- [Activity Attendance Endpoint](https://api.team-manager.us.d4h.com/v3/docs#tag/Activity-Attendance/paths/~1v3~1%7Bcontext%7D~1%7BcontextId%7D~1attendance/get)

### Costing Web State vs API v3 Attendance Mapping

D4H Team Manager does not expose activity costing via REST API v3. Costing is managed via the legacy web interface (`/team/{activity_type}/edit/{id}/costing/`).

| Field in Costing Model | Meaning / Underlying API Entity |
|------------------------|----------------------------------|
| `entity_type: "member2activity"` | Denotes an activity attendance link in D4H's internal database |
| `entity_id` | **ActivityAttendance ID** (`attendance.id`), **NOT the Member ID**! |
| `description` | Line label. D4H often appends role/position text, e.g. `"Bradley (SAR)"` or `"Smith, John (Searcher)"` |
| `distance` | Kilometers claimed |
| `cost_per_distance` | Mileage reimbursement rate (e.g. `0.58`) |
| `meals` | Meal claim dollar total |
| `cost_per_use` | Equipment / per-use expense |
| `duration` | Hours (decimal) |

### Definitive Member Resolution Chain

Because D4H alters the `description` field with position tags across different incidents, never group member costing by `description` alone. Instead, map the attendance record:

```text
Costing Line Item
  └── entity_id: 7833719 (Attendance ID)
        │
        ▼ (Query API v3: GET /v3/{context}/{contextId}/attendance?activity_id={incident_id})
  ActivityAttendance Record (id: 7833719)
        └── member: { id: 34683 } (Definitive Member ID)
              │
              ▼ (Lookup in cached GET /v3/{context}/{contextId}/members)
  Member Roster Record
        └── name: "Bradley" (Canonical Member Name)
```

### API v3 Query Parameters & Filtering Notes

- **Date Filtering on Activities**: `GET /incidents`, `GET /events`, and `GET /exercises` support `after` and `before` ISO 8601 query parameters (e.g. `after=2024-01-01T00:00:00.000Z&before=2024-03-31T23:59:59.999Z`).
- **Attendance Querying**: `GET /attendance` requires `activity_id`. It **does not** support `after` or `before` (passing them produces a 400 ZodError `unrecognized_keys`).

## Usage

```python
from d4h_client import D4HClient, D4HAPIError
from name_utils import name_match_keys, normalize_name_loose

client = D4HClient()  # D4H_PAT required; context via args, env, or whoami
roster = client.get_operational_members(
    exclude_teams=("Restigouche",),  # or omit for D4HClient.EXCLUDED_TEAMS
)
```

### Public surface (common)

| API | Purpose |
|-----|---------|
| `D4HClient(...)` | Auth (`User-Agent`, `base_url`), `Session`, `429`/`503` `Retry-After` backoff, context resolution |
| `get_request` / `post_request` / `patch_request` | Core HTTP helpers (`x-trace-id` captured on errors) |
| `get_paginated` | Full multi-page list fetching (handles `totalSize == -1` and duplicate IDs) |
| `list_members` / `get_member` / `update_member` | Paginated member listing, single-member fetch, and member PATCH update |
| `list_custom_fields` / `get_custom_field` / `set_member_custom_field` / `extract_custom_field_value` | Custom field definitions, value extraction, and single-field member PATCH |
| `list_tags` | Paginated tag catalog listing |
| `list_events` / `list_exercises` / `list_incidents` / `list_activities` | Paginated activity queries with date, status, and tag filters |
| `set_activity_tags` / `set_activity_published` / `set_activity_approval` | Team-scoped activity write endpoints with ID validation |
| `get_members_by_email` / `get_members_by_name_keys` | Indexes for matching |
| `get_team` / `get_team_id_to_title` | Team metadata |
| `whoami` / `get_context_whoami` / `get_context_permissions` / `has_permission` / `resolve_context` | Context discovery and permission checks |
| `get_operational_members` | Normalized operational roster |
| `get_all_attendees` / `get_attendee_member_details` | Paginated incident attendance |
| `member_email` / `member_name` | Field helpers |
| `D4HAPIError` | HTTP / payload errors (with `trace_id`) |
| `name_utils.*` | Loose “Last, First” ↔ “First Last” keys |

### Env vars

| Variable | Purpose |
|----------|---------|
| `D4H_PAT` | API personal access token (required for API v3) |
| `D4H_CONTEXT` | Optional, e.g. `organisation` or `team` (enforces that context type if `D4H_CONTEXT_ID` is unset) |
| `D4H_CONTEXT_ID` | Optional context id (requires `D4H_CONTEXT`) |
| `D4H_BASE_URL` | Optional API v3 base URL override (default: `https://api.team-manager.ca.d4h.com/v3/`) |
| `D4H_USER_AGENT` | Optional identifying `User-Agent` header override |
| `D4H_SESSION_COOKIES` | Web session cookies string (for undocumented costing Web API) |
| `D4H_USERNAME` | Web login username (alternative to session cookies) |
| `D4H_PASSWORD` | Web login password (alternative to session cookies) |
| `D4H_SUBDOMAIN` | D4H team subdomain (default: `nbgsara` or `yorksunbury`) |

Context resolution order: constructor args → env vars → `whoami` (prefer organisation unless `D4H_CONTEXT=team` / `context="team"` is specified).

### Behavior Changes in `0.1.0`

- **Truncation raises in `get_request()`**: Previously, `get_request()` silently returned page 0 when `totalSize == -1` with a full page. It now raises `D4HAPIError` whenever a paginated response is truncated (`totalSize > pageSize` or `totalSize == -1` with a full page). All built-in list helpers (`list_members`, `list_tags`, `list_events`, `list_exercises`, `list_incidents`, `list_activities`, `get_all_attendees`, and callers like `get_members_by_email` / `get_members_by_name_keys`) now use `get_paginated()`. External callers querying paginated list endpoints directly should switch to `get_paginated()`.
- **Retry & idempotency semantics**: `GET` (and other safe methods) retry HTTP `429`, HTTP `503`, and transient transport errors (`ConnectionError`, `Timeout`, `ChunkedEncodingError`) with backoff. Generic `post_request()` / `patch_request()` retry HTTP `429` (rejected before processing) by default, and only retry HTTP `503` or transport errors when `retry_unsafe=True` (enabled on the state-setting `set_activity_tags`, `set_activity_published`, and `set_activity_approval` helpers).

### Probe & Costing PoC

From this directory (or any cwd with a usable `.env`):

```bash
# Read-only API v3 roster probe
python d4h_probe.py

# Activity Costing PoC (retrieves & updates costing for test event 355917)
python d4h_costing_poc.py --event-id 355917 --dry-run
python d4h_costing_poc.py --event-id 355917

# Direct one-way push (bypasses GET fetch requirement)
python d4h_costing_poc.py --event-id 355917 --force-push

# Probe whether API keys/PATs can bridge to web app routes
python d4h_costing_poc.py --probe-auth-bridge --sleep-seconds 3.0
```

Loads `.env` from the current working directory if present (does not override existing env vars).

## Web Application Authentication Architecture (Scheme C Specification)

Because D4H Activity Costing is not exposed in API v3 and the legacy web app enforces `HttpOnly=True` session cookies, web applications wrapping D4H costing must bridge authentication responsibly.


### Web App Cookie Issuance & Security
- The acquired D4H session cookies are packaged and stored with the authenticated user:
  - Stored in a server-side session store OR in an encrypted, signed client cookie.
  - Flags: `HttpOnly=True`, `Secure=True`, `SameSite=Strict`.
  - **TTL Limit**: Maximum **24 hours** or browser session (whichever is shorter).
- The web app re-verifies session validity periodically via `client.validate_session()`.

---

## Developer / CLI Workflow: cURL Header Parser & 24h Session Cache

For CLI tools and technical testing before full web UI deployment:
- `D4HCostingClient.parse_cookies_from_curl(curl_text)` extracts the session tokens (`d4h-private-login-*`, `d4h-csrf-*`, `AWSALB`) directly from a DevTools `"Copy as cURL"` string.
- If no active web session exists, `d4h_costing_poc.py` prompts the user to paste their cURL string, validates the cookies against D4H, and caches them to `.d4h_session_cache.json` with a 24-hour expiration. Subsequent runs automatically use the cached session until it expires.
