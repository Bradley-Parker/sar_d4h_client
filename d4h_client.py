"""
D4H Team Manager API v3 client.

Raw/shared helper for SAR tooling. Install editable from sibling projects:

    pip install -e ../sar_d4h_client

Auth: pass pat= or set D4H_PAT. Context: pass context=/context_id=, or set
D4H_CONTEXT + D4H_CONTEXT_ID, else resolve via whoami (prefer organisation).
"""

from __future__ import annotations

import os
from datetime import date, datetime
from typing import Any

import requests

from name_utils import name_match_keys


class D4HClient:
    BASE_URL = "https://api.team-manager.ca.d4h.com/v3/"
    OPERATIONAL_STATUS = "OPERATIONAL"
    NON_OPERATIONAL_STATUS = "NON_OPERATIONAL"
    OBSERVER_STATUS = "OBSERVER"
    RETIRED_STATUS = "RETIRED"
    REMOVABLE_STATUSES = frozenset({NON_OPERATIONAL_STATUS, RETIRED_STATUS})
    DEFAULT_PAGE_SIZE = 1000
    # Default team-title substrings to drop from operational roster helpers.
    # Callers can override via get_operational_members(exclude_teams=...).
    EXCLUDED_TEAMS = ("Restigouche",)

    def __init__(
        self,
        pat: str | None = None,
        context: str | None = None,
        context_id: str | None = None,
    ):
        self._pat = pat or os.environ.get("D4H_PAT", "")
        if not self._pat:
            raise ValueError("D4H PAT required: pass pat= or set D4H_PAT env var")

        self._headers = {"Authorization": f"Bearer {self._pat}"}

        if context and context_id:
            self.context = context
            self.context_id = str(context_id)
        else:
            env_context = os.environ.get("D4H_CONTEXT", "").strip()
            env_context_id = os.environ.get("D4H_CONTEXT_ID", "").strip()
            if env_context and env_context_id:
                self.context = env_context
                self.context_id = env_context_id
            else:
                self.context, self.context_id = self.resolve_context()

    def get_request(
        self,
        endpoint: str,
        query: dict[str, Any] | None = None,
        *,
        nocontext: bool = False,
    ) -> Any:
        if endpoint.startswith("/"):
            endpoint = endpoint[1:]

        if not nocontext:
            endpoint = f"{self.context}/{self.context_id}/{endpoint}"

        resp = requests.get(
            self.BASE_URL + endpoint,
            headers=self._headers,
            params=query,
            timeout=60,
        )
        try:
            resp.raise_for_status()
        except requests.exceptions.HTTPError:
            raise D4HAPIError(resp.status_code, resp.text) from None

        payload = resp.json()

        # Return results list when paginated wrapper present
        if isinstance(payload, dict) and "results" in payload:
            total_size = payload.get("totalSize", 0)
            page_size = payload.get("pageSize", 0)
            results = payload["results"]
            if total_size and page_size and total_size > page_size and len(results) >= page_size:
                raise D4HAPIError(
                    0,
                    f"Response truncated: totalSize={total_size} pageSize={page_size}. "
                    "Increase size param or add paging.",
                )
            return results

        return payload

    def post_request(
        self,
        endpoint: str,
        json_data: dict[str, Any] | list[Any] | None = None,
        query: dict[str, Any] | None = None,
        *,
        nocontext: bool = False,
    ) -> Any:
        if endpoint.startswith("/"):
            endpoint = endpoint[1:]

        if not nocontext:
            endpoint = f"{self.context}/{self.context_id}/{endpoint}"

        resp = requests.post(
            self.BASE_URL + endpoint,
            headers=self._headers,
            params=query,
            json=json_data,
            timeout=60,
        )
        try:
            resp.raise_for_status()
        except requests.exceptions.HTTPError:
            raise D4HAPIError(resp.status_code, resp.text) from None

        if resp.content:
            try:
                return resp.json()
            except ValueError:
                return resp.text
        return None

    def patch_request(
        self,
        endpoint: str,
        json_data: dict[str, Any] | list[Any] | None = None,
        query: dict[str, Any] | None = None,
        *,
        nocontext: bool = False,
    ) -> Any:
        if endpoint.startswith("/"):
            endpoint = endpoint[1:]

        if not nocontext:
            endpoint = f"{self.context}/{self.context_id}/{endpoint}"

        resp = requests.patch(
            self.BASE_URL + endpoint,
            headers=self._headers,
            params=query,
            json=json_data,
            timeout=60,
        )
        try:
            resp.raise_for_status()
        except requests.exceptions.HTTPError:
            raise D4HAPIError(resp.status_code, resp.text) from None

        if resp.content:
            try:
                return resp.json()
            except ValueError:
                return resp.text
        return None

    def list_members(
        self,
        *,
        status: str | None = OPERATIONAL_STATUS,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"size": size, **extra_query}
        if status is not None:
            query["status"] = status
        result = self.get_request("members", query=query)
        if not isinstance(result, list):
            raise D4HAPIError(0, f"Expected member list, got {type(result)}")
        return result

    def list_tags(
        self,
        *,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        """List all tags in the current context."""
        query: dict[str, Any] = {"size": size, **extra_query}
        result = self.get_request("tags", query=query)
        if not isinstance(result, list):
            raise D4HAPIError(0, f"Expected tag list, got {type(result)}")
        return result

    def get_tag_catalog(self) -> tuple[dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
        """
        Fetch all tags and return two dictionaries:
          - (lowercase title) -> tag dict
          - (tag id) -> tag dict
        """
        by_title: dict[str, dict[str, Any]] = {}
        by_id: dict[int, dict[str, Any]] = {}
        for tag in self.list_tags():
            t_id = tag.get("id")
            title = (tag.get("title") or "").strip()
            if t_id is not None:
                by_id[int(t_id)] = tag
            if title:
                by_title[title.lower()] = tag
        return by_title, by_id

    @staticmethod
    def normalize_activity_kind(kind: str) -> str:
        """Normalize kind to plural form ('event' -> 'events', etc.)."""
        k = kind.strip().lower()
        if k in ("event", "events"):
            return "events"
        if k in ("incident", "incidents"):
            return "incidents"
        if k in ("exercise", "exercises"):
            return "exercises"
        raise ValueError(f"Unknown activity kind: {kind}. Expected event, incident, or exercise.")

    def list_events(
        self,
        *,
        after: str | None = None,
        before: str | None = None,
        draft_status: str | list[str] | None = None,
        tag_id: int | None = None,
        tag_bundle_id: int | None = None,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        """List events with optional date, status, and tag filters."""
        query: dict[str, Any] = {"size": size, **extra_query}
        if after is not None:
            query["after"] = after
        if before is not None:
            query["before"] = before
        if draft_status is not None:
            query["draft_status"] = draft_status
        if tag_id is not None:
            query["tag_id"] = tag_id
        if tag_bundle_id is not None:
            query["tag_bundle_id"] = tag_bundle_id
        result = self.get_request("events", query=query)
        if not isinstance(result, list):
            raise D4HAPIError(0, f"Expected event list, got {type(result)}")
        return result

    def list_exercises(
        self,
        *,
        after: str | None = None,
        before: str | None = None,
        draft_status: str | list[str] | None = None,
        tag_id: int | None = None,
        tag_bundle_id: int | None = None,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        """List exercises with optional date, status, and tag filters."""
        query: dict[str, Any] = {"size": size, **extra_query}
        if after is not None:
            query["after"] = after
        if before is not None:
            query["before"] = before
        if draft_status is not None:
            query["draft_status"] = draft_status
        if tag_id is not None:
            query["tag_id"] = tag_id
        if tag_bundle_id is not None:
            query["tag_bundle_id"] = tag_bundle_id
        result = self.get_request("exercises", query=query)
        if not isinstance(result, list):
            raise D4HAPIError(0, f"Expected exercise list, got {type(result)}")
        return result

    def list_incidents(
        self,
        *,
        after: str | None = None,
        before: str | None = None,
        draft_status: str | list[str] | None = None,
        tag_id: int | None = None,
        tag_bundle_id: int | None = None,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        """List incidents with optional date, status, and tag filters."""
        query: dict[str, Any] = {"size": size, **extra_query}
        if after is not None:
            query["after"] = after
        if before is not None:
            query["before"] = before
        if draft_status is not None:
            query["draft_status"] = draft_status
        if tag_id is not None:
            query["tag_id"] = tag_id
        if tag_bundle_id is not None:
            query["tag_bundle_id"] = tag_bundle_id
        result = self.get_request("incidents", query=query)
        if not isinstance(result, list):
            raise D4HAPIError(0, f"Expected incident list, got {type(result)}")
        return result

    def list_activities(
        self,
        kind: str,
        *,
        after: str | None = None,
        before: str | None = None,
        draft_status: str | list[str] | None = None,
        tag_id: int | None = None,
        tag_bundle_id: int | None = None,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        """Dispatch query to list_events, list_incidents, or list_exercises."""
        normalized = self.normalize_activity_kind(kind)
        if normalized == "events":
            return self.list_events(
                after=after,
                before=before,
                draft_status=draft_status,
                tag_id=tag_id,
                tag_bundle_id=tag_bundle_id,
                size=size,
                **extra_query,
            )
        if normalized == "incidents":
            return self.list_incidents(
                after=after,
                before=before,
                draft_status=draft_status,
                tag_id=tag_id,
                tag_bundle_id=tag_bundle_id,
                size=size,
                **extra_query,
            )
        if normalized == "exercises":
            return self.list_exercises(
                after=after,
                before=before,
                draft_status=draft_status,
                tag_id=tag_id,
                tag_bundle_id=tag_bundle_id,
                size=size,
                **extra_query,
            )
        raise ValueError(f"Unsupported kind: {kind}")

    def set_activity_tags(
        self,
        team_id: int | str,
        kind: str,
        activity_id: int | str,
        tag_ids: list[int],
    ) -> dict[str, Any]:
        """
        Set the complete list of tag IDs on an activity (event, incident, exercise).
        Uses POST /v3/team/{teamId}/{kind}/{activityId}/tags
        """
        normalized_kind = self.normalize_activity_kind(kind)
        endpoint = f"team/{team_id}/{normalized_kind}/{activity_id}/tags"
        return self.post_request(
            endpoint,
            json_data={"tagIds": [int(t) for t in tag_ids]},
            nocontext=True,
        )

    def set_activity_published(
        self,
        team_id: int | str,
        kind: str,
        activity_id: int | str,
        published: bool,
    ) -> dict[str, Any]:
        """
        Change published status of an activity.
        Uses POST /v3/team/{teamId}/{kind}/{activityId}/publish
        """
        normalized_kind = self.normalize_activity_kind(kind)
        endpoint = f"team/{team_id}/{normalized_kind}/{activity_id}/publish"
        return self.post_request(
            endpoint,
            json_data={"published": bool(published)},
            nocontext=True,
        )

    def set_activity_approval(
        self,
        team_id: int | str,
        kind: str,
        activity_id: int | str,
        approval: bool,
    ) -> dict[str, Any]:
        """
        Change approval readiness of an activity.
        Uses POST /v3/team/{teamId}/{kind}/{activityId}/approval
        """
        normalized_kind = self.normalize_activity_kind(kind)
        endpoint = f"team/{team_id}/{normalized_kind}/{activity_id}/approval"
        return self.post_request(
            endpoint,
            json_data={"approval": bool(approval)},
            nocontext=True,
        )

    def get_members_by_email(self) -> dict[str, dict[str, Any]]:
        """All org members indexed by lowercase email."""
        index: dict[str, dict[str, Any]] = {}
        for member in self.list_members(status=None):
            email = self.member_email(member)
            if email:
                index[email] = member
        return index

    @staticmethod
    def member_email(member: dict[str, Any]) -> str:
        email_obj = member.get("email") or {}
        email = email_obj.get("value") if isinstance(email_obj, dict) else email_obj
        return (email or "").strip().lower()

    @staticmethod
    def member_name(member: dict[str, Any]) -> str:
        return (member.get("name") or "").strip()

    def get_members_by_name_keys(self) -> dict[str, list[dict[str, Any]]]:
        """All org members indexed by loose name match keys (values may repeat)."""
        index: dict[str, list[dict[str, Any]]] = {}
        for member in self.list_members(status=None):
            for key in name_match_keys(self.member_name(member)):
                index.setdefault(key, []).append(member)
        return index

    def get_team(self, team_id: int | str) -> dict[str, Any]:
        return self.get_request(f"teams/{team_id}")

    def get_team_id_to_title(
        self,
        team_ids: list[int | str] | None = None,
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        if not team_ids:
            return mapping
        for team_id in team_ids:
            key = str(team_id)
            try:
                team = self.get_team(team_id)
                mapping[key] = team.get("title") or team.get("name") or key
            except D4HAPIError:
                mapping[key] = key
        return mapping

    def whoami(self) -> dict[str, Any]:
        return self.get_request("whoami", nocontext=True)

    def resolve_context(self, *, prefer_organisation: bool = True) -> tuple[str, str]:
        whoami_response = self.whoami()

        org_contexts: list[tuple[str, str]] = []
        for officer in whoami_response.get("officers", []):
            owner = officer.get("owner")
            if owner and owner.get("resourceType") == "Organisation" and "id" in owner:
                org_contexts.append(("organisation", str(owner["id"])))

        team_contexts: list[tuple[str, str]] = []
        for member in whoami_response.get("members", []):
            owner = member.get("owner")
            if owner and owner.get("resourceType") == "Team" and "id" in owner:
                team_contexts.append(("team", str(owner["id"])))

        org_contexts = list(dict.fromkeys(org_contexts))
        team_contexts = list(dict.fromkeys(team_contexts))

        if prefer_organisation and org_contexts:
            if len(org_contexts) > 1:
                raise ValueError(
                    f"Multiple organisation contexts ({len(org_contexts)}). "
                    "Pass context= and context_id= explicitly."
                )
            return org_contexts[0]

        if team_contexts:
            if len(team_contexts) > 1:
                raise ValueError(
                    f"Multiple team contexts ({len(team_contexts)}). "
                    "Pass context= and context_id= explicitly."
                )
            return team_contexts[0]

        raise ValueError("No organisation or team contexts in whoami.")

    def get_member(self, member_id: int | str) -> dict[str, Any]:
        return self.get_request(f"members/{member_id}")

    # --- Attendance helpers ---

    def get_all_attendees(self, incident_id: int | str) -> list[dict[str, Any]]:
        return self.get_request(
            "attendance",
            query={
                "activity_id": incident_id,
                "status": "ATTENDING",
                "order": "desc",
                "size": self.DEFAULT_PAGE_SIZE,
            },
        )

    def get_attendee_member_details(
        self, incident_id: int | str
    ) -> list[dict[str, Any]]:
        details: list[dict[str, Any]] = []
        for attend in self.get_all_attendees(incident_id):
            member = self.get_member(attend["member"]["id"])
            details.append(
                {
                    "Attnd_Rcd": attend["id"],
                    "Name": member["name"],
                    "Email": member["email"]["value"],
                    "Start Time": attend["startsAt"],
                    "End Time": attend["endsAt"],
                    "Hours": round(attend["duration"] / 60, 1),
                    "Home Address": member.get("deprecatedAddress", "").replace(
                        "\r\n", ", "
                    ),
                }
            )
        return details

    # --- Operational roster helpers ---

    def get_operational_members(
        self,
        *,
        exclude_teams: tuple[str, ...] | None = None,
        joined_before_today: bool = True,
    ) -> list[dict[str, Any]]:
        """
        Fetch operational members as normalized roster dicts.

        Uses organisation/team context with size + status. By default excludes
        EXCLUDED_TEAMS title substrings and members whose startsAt is today+.
        """
        members = self.list_members(status=self.OPERATIONAL_STATUS)

        if joined_before_today:
            today = date.today()
            members = [
                m
                for m in members
                if self._parse_starts_at(m.get("startsAt")) is None
                or self._parse_starts_at(m.get("startsAt")) < today
            ]

        team_ids = sorted(
            {
                (row.get("owner") or {}).get("id")
                for row in members
                if (row.get("owner") or {}).get("id") is not None
            }
        )
        team_titles = self.get_team_id_to_title(team_ids)
        excluded = exclude_teams if exclude_teams is not None else self.EXCLUDED_TEAMS

        roster: list[dict[str, Any]] = []
        for row in members:
            normalized = self._normalize_member_for_sync(row, excluded, team_titles)
            if normalized:
                roster.append(normalized)
        return roster

    @staticmethod
    def _parse_starts_at(value: str | None) -> date | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        except ValueError:
            return None

    @staticmethod
    def _phone_value(block: Any) -> str:
        if isinstance(block, dict):
            return str(block.get("phone") or "").strip()
        return ""

    def _normalize_member_for_sync(
        self,
        member: dict[str, Any],
        excluded_teams: tuple[str, ...] = (),
        team_titles: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        team = self._extract_team_name(member, team_titles)
        if team and any(excl.lower() in team.lower() for excl in excluded_teams):
            return None

        email_obj = member.get("email") or {}
        email = email_obj.get("value") if isinstance(email_obj, dict) else email_obj
        phones = self._extract_phones(member)

        return {
            "Name": member.get("name", ""),
            "Email": email or "",
            "Team": team,
            "Mobile Phone": phones.get("mobile", ""),
            "Home Phone": phones.get("home", ""),
            "Work Phone": phones.get("work", ""),
            "startsAt": member.get("startsAt"),
            "_d4h_id": member.get("id"),
            "_team_id": (member.get("owner") or {}).get("id"),
        }

    def _extract_team_name(
        self,
        member: dict[str, Any],
        team_titles: dict[str, str] | None = None,
    ) -> str:
        owner = member.get("owner") or {}
        if isinstance(owner, dict) and owner.get("resourceType") == "Team":
            team_id = str(owner.get("id", ""))
            if team_titles and team_id in team_titles:
                return team_titles[team_id]
            return team_id
        return ""

    def _extract_phones(self, member: dict[str, Any]) -> dict[str, str]:
        return {
            "mobile": self._phone_value(member.get("mobile")),
            "home": self._phone_value(member.get("home")),
            "work": self._phone_value(member.get("work")),
        }


class D4HAPIError(Exception):
    def __init__(self, status_code: int, body: str):
        self.status_code = status_code
        self.body = body
        super().__init__(f"D4H API {status_code}: {body[:500]}")
