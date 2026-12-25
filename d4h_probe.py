"""
Read-only D4H API probe.

Usage:
    set D4H_PAT=your_token
    python d4h_probe.py

Loads .env from the current working directory if present (does not override
existing environment variables).
"""

from __future__ import annotations

import json
import os
import sys
from collections import defaultdict
from pathlib import Path

from d4h_client import D4HAPIError, D4HClient

# Optional known org team titles (NBGSARA). Used only to flag unexpected names.
EXPECTED_TEAMS = {
    "North West Ground Search and Rescue - RSC 1",
    "Acadie-Chaleur Ground Search and Rescue - RSC 3 & 4",
    "Miramichi Ground Search and Rescue - RSC 5",
    "Tri-County GSAR - RSC 6 & 7",
    "Greater Fundy Ground Search and Rescue - RSC 8",
    "River Valley Ground Search and Rescue - RSC 9",
    "Charlotte County Ground Search and Rescue - RSC 10",
    "York Sunbury Search and Rescue - RSC 11",
    "Carleton Ground Search and Rescue - RSC 12",
}


def _load_env(env_path: Path | None = None) -> None:
    path = env_path or Path.cwd() / ".env"
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def summarize_member(member: dict, team_title: str) -> dict:
    email = (member.get("email") or {}).get("value", "")
    return {
        "id": member.get("id"),
        "name": member.get("name"),
        "email": email,
        "team_id": (member.get("owner") or {}).get("id"),
        "team": team_title,
        "mobile": D4HClient._phone_value(member.get("mobile")),
        "startsAt": member.get("startsAt"),
        "status": member.get("status"),
    }


def main() -> int:
    _load_env()

    try:
        client = D4HClient(
            pat=os.environ.get("D4H_PAT"),
            context=os.environ.get("D4H_CONTEXT") or None,
            context_id=os.environ.get("D4H_CONTEXT_ID") or None,
        )
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    print(f"Context: {client.context}/{client.context_id}")
    print()

    try:
        all_operational = client.list_members(status=D4HClient.OPERATIONAL_STATUS)
        print(f"GET members?size=1000&status=OPERATIONAL: {len(all_operational)}")
    except D4HAPIError as exc:
        print(f"list_members failed: {exc}", file=sys.stderr)
        return 1

    excluded = D4HClient.EXCLUDED_TEAMS
    roster = client.get_operational_members(
        joined_before_today=True,
        exclude_teams=excluded,
    )
    print(f"After exclude {excluded} + join-before-today filter: {len(roster)}")
    print()

    team_ids = sorted(
        {
            (m.get("owner") or {}).get("id")
            for m in all_operational
            if (m.get("owner") or {}).get("id") is not None
        }
    )
    team_titles = client.get_team_id_to_title(team_ids)

    by_team: dict[str, list[dict]] = defaultdict(list)
    for member in all_operational:
        team_id = str((member.get("owner") or {}).get("id", "unknown"))
        by_team[team_id].append(member)

    print("OPERATIONAL per team:")
    for team_id in sorted(by_team, key=lambda tid: team_titles.get(tid, tid)):
        title = team_titles.get(team_id, f"<unknown {team_id}>")
        flag = "" if title in EXPECTED_TEAMS else "  ** unexpected team **"
        print(f"  {team_id:>4}  {title}: {len(by_team[team_id])}{flag}")
    print(f"  TOTAL: {len(all_operational)}")
    print()

    print("Sample per team:")
    for team_id in sorted(by_team, key=lambda tid: team_titles.get(tid, tid)):
        sample = by_team[team_id][0]
        title = team_titles.get(team_id, str(team_id))
        print(f"--- {title} ---")
        print(json.dumps(summarize_member(sample, title), indent=2))
        print()

    print("Member permissions (context whoami):")
    try:
        permissions = client.get_context_permissions()
        member_perms = permissions.get("Member") if isinstance(permissions, dict) else None
        if isinstance(member_perms, dict):
            print(json.dumps(member_perms, indent=2, sort_keys=True))
        else:
            print("  (not present in context whoami response)")
    except D4HAPIError as exc:
        print(f"  get_context_permissions failed: {exc}")
    print()

    print("Member custom fields (unarchived):")
    try:
        fields = client.list_custom_fields(target_resource_type="Member", archived=False)
        if not fields:
            print("  (none)")
        for field in fields:
            owner = field.get("owner") or {}
            owner_label = f"{owner.get('resourceType', '?')}:{owner.get('id', '?')}"
            print(
                f"  {field.get('id'):>6}  {field.get('title')!r} "
                f"type={field.get('type')} restricted={field.get('restricted')} owner={owner_label}"
            )
    except D4HAPIError as exc:
        print(f"  list_custom_fields failed: {exc}")
    print()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
