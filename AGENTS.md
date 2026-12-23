# Agent notes — sar_d4h_client

Shared D4H Team Manager API v3 helpers for SAR tooling. Raw / unreleased.

## Boundaries

- **Do edit here** for reusable D4H HTTP, context, roster indexing, attendance, and name-key helpers.
- **Do not put here** Connect Rocket sync rules, CalTopo audit UX, org YAML loaders, or one-off CLI flags.
- Prefer a new method on `D4HClient` only when a second consumer would call the same endpoint the same way.

## Workspace

Consumers install this package editable (`pip install -e ../sar_d4h_client`). Source is not copied into those repos. Open `sar_d4h_client` in the same multi-root workspace so agents can read and patch the real client files.

## Layout

- `d4h_client.py` — `D4HClient`, `D4HAPIError`
- `d4h_costing.py` — `D4HCostingClient`, `D4HCostingError` (undocumented costing AJAX web API)
- `name_utils.py` — name normalization / match keys
- `d4h_probe.py` — read-only probe script
- `README.md` — human install/usage

## Auth reminder

`D4H_PAT` is required. Context: args → `D4H_CONTEXT`/`D4H_CONTEXT_ID` → `whoami`. If `D4H_CONTEXT` is set without `D4H_CONTEXT_ID`, `resolve_context(required_context=...)` enforces that type instead of falling back. Optional `D4H_BASE_URL` and `D4H_USER_AGENT` override defaults. All list helpers use `get_paginated()` (including `totalSize == -1`), and `_request()` retries `429`/`503` honoring `Retry-After` while capturing `x-trace-id` on `D4HAPIError`. Team exclusions for operational roster come from `exclude_teams=` or `D4HClient.EXCLUDED_TEAMS`; do not import consumer `sar_config` into this package.

## D4H API v3 & Costing Architecture Reference

- **Official API v3 Documentation**: [D4H Team Manager API v3 Docs](https://api.team-manager.us.d4h.com/v3/docs)
  - [Activity Attendance Endpoint Docs](https://api.team-manager.us.d4h.com/v3/docs#tag/Activity-Attendance/paths/~1v3~1%7Bcontext%7D~1%7BcontextId%7D~1attendance/get)

### Key Learnings & Data Mappings

1. **Costing Line Items vs. Member ID (`member2activity`)**:
   - In the web costing Knockout model (`custom_costing_array.member` / `existing_data.member`):
     - `entity_type`: `"member2activity"`
     - `entity_id`: Refers to the **ActivityAttendance record ID** (`attendance.id`), **NOT** the member ID.
     - `description`: Contains member name but frequently has position/role text appended by D4H (e.g., `"Bradley (SAR)"` vs. `"Bradley"`).
   - **Never group member costing by name alone**.

2. **Definitive Member Resolution Chain**:
   - To link a costing record back to a real member:
     ```
     Costing entity_id (Attendance ID)
       → GET /v3/{context}/{contextId}/attendance?activity_id={id}
       → Match record id == entity_id
       → Extract attendance.member.id (Definitive Member ID)
       → Look up canonical name in GET /v3/{context}/{contextId}/members (Roster)
     ```

3. **Query Parameter Quirks in API v3**:
   - `GET /incidents`, `GET /events`, `GET /exercises`:
     - Accept `after` and `before` ISO 8601 timestamps (e.g. `2024-01-01T00:00:00.000Z`).
     - Support pagination with `size` and `page`.
   - `GET /attendance`:
     - Requires `activity_id`.
     - Does **NOT** accept `after` or `before` (returns HTTP 400 ZodError `unrecognized_keys`).
