"""
D4H Team Manager API v3 client.

Raw/shared helper for SAR tooling. Install editable from sibling projects:

    pip install -e ../sar_d4h_client

Auth: pass pat= or set D4H_PAT. Context: pass context=/context_id=, or set
D4H_CONTEXT + D4H_CONTEXT_ID, else resolve via whoami (prefer organisation).
"""

from __future__ import annotations

import email.utils
import logging
import math
import os
import re
import time
from datetime import date, datetime, timezone
from typing import Any

import requests

from name_utils import name_match_keys

logger = logging.getLogger(__name__)

_GLOBAL_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_MAX_INT32 = 2147483647
_VALID_CONTEXTS = ("team", "organisation", "admin")
_SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
_RETRYABLE_TRANSPORT_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.ChunkedEncodingError,
)


class D4HClient:
    BASE_URL = "https://api.team-manager.ca.d4h.com/v3/"
    DEFAULT_USER_AGENT = "sar-d4h-client/0.1.0 (+https://github.com/Bradley-Parker/sar_d4h_client)"
    OPERATIONAL_STATUS = "OPERATIONAL"
    NON_OPERATIONAL_STATUS = "NON_OPERATIONAL"
    OBSERVER_STATUS = "OBSERVER"
    RETIRED_STATUS = "RETIRED"
    REMOVABLE_STATUSES = frozenset({NON_OPERATIONAL_STATUS, RETIRED_STATUS})
    DEFAULT_PAGE_SIZE = 1000
    DEFAULT_MAX_RETRIES = 4
    DEFAULT_TIMEOUT = 60
    # Default team-title substrings to drop from operational roster helpers.
    # Callers can override via get_operational_members(exclude_teams=...).
    EXCLUDED_TEAMS = ("Restigouche",)

    def __init__(
        self,
        pat: str | None = None,
        context: str | None = None,
        context_id: str | None = None,
        *,
        base_url: str | None = None,
        user_agent: str | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        session: requests.Session | None = None,
    ):
        self._pat = pat or os.environ.get("D4H_PAT", "")
        if not self._pat:
            raise ValueError("D4H PAT required: pass pat= or set D4H_PAT env var")

        self.base_url = (
            (base_url or os.environ.get("D4H_BASE_URL") or self.BASE_URL).strip().rstrip("/") + "/"
        )
        ua = (user_agent or os.environ.get("D4H_USER_AGENT") or self.DEFAULT_USER_AGENT).strip()
        self._headers = {
            "Authorization": f"Bearer {self._pat}",
            "User-Agent": ua,
        }
        self._max_retries = max(0, int(max_retries))
        self._session = session or requests.Session()

        arg_ctx = "" if context is None else str(context).strip()
        arg_ctx_id = "" if context_id is None else str(context_id).strip()
        if arg_ctx or arg_ctx_id:
            raw_ctx, target_id = arg_ctx, arg_ctx_id
        else:
            raw_ctx = os.environ.get("D4H_CONTEXT", "").strip()
            target_id = os.environ.get("D4H_CONTEXT_ID", "").strip()

        target_ctx = raw_ctx.lower()
        if target_ctx and target_ctx not in _VALID_CONTEXTS:
            raise ValueError(
                f"Invalid D4H context '{raw_ctx}'. Expected 'team' or 'organisation'."
            )

        if target_ctx and target_id:
            self.context = target_ctx
            self.context_id = target_id
        elif target_id and not target_ctx:
            raise ValueError(
                "D4H context ('team' or 'organisation') is required when context_id is provided."
            )
        elif target_ctx and not target_id:
            self.context, self.context_id = self.resolve_context(required_context=target_ctx)
        else:
            self.context, self.context_id = self.resolve_context()

    @staticmethod
    def _parse_retry_after(value: str | None) -> float | None:
        if not value:
            return None
        raw = value.strip()
        if not raw:
            return None
        try:
            seconds = float(raw)
        except ValueError:
            try:
                target = email.utils.parsedate_to_datetime(raw)
            except (TypeError, ValueError, IndexError):
                return None
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            seconds = (target - datetime.now(timezone.utc)).total_seconds()
        if seconds > 60.0:
            logger.warning(
                "Retry-After header requested %.1fs; clamping backoff to 60.0s (raw=%r).",
                seconds,
                value,
            )
        return max(0.0, min(seconds, 60.0))

    @staticmethod
    def _validate_positive_int(value: int | str | float, field_name: str) -> int:
        if isinstance(value, bool):
            raise ValueError(f"{field_name} must be a positive integer, got bool {value!r}.")
        if isinstance(value, int):
            parsed = value
        elif isinstance(value, float):
            if not (math.isfinite(value) and value.is_integer()):
                raise ValueError(
                    f"{field_name} must be a positive integer, got non-integral float {value!r}."
                )
            parsed = int(value)
        elif isinstance(value, str):
            try:
                parsed = int(value.strip(), 10)
            except ValueError as exc:
                raise ValueError(
                    f"{field_name} must be a positive integer, got {value!r}."
                ) from exc
        else:
            raise ValueError(f"{field_name} must be a positive integer, got {value!r}.")
        if parsed <= 0 or parsed > _MAX_INT32:
            raise ValueError(
                f"{field_name} must be between 1 and {_MAX_INT32}, got {parsed}."
            )
        return parsed

    @classmethod
    def _validate_team_identifier(
        cls,
        value: int | str,
        *,
        allow_global_id: bool = False,
    ) -> str:
        if allow_global_id and isinstance(value, str) and _GLOBAL_ID_RE.match(value.strip()):
            return value.strip()
        return str(cls._validate_positive_int(value, "team_id"))

    def _build_url(self, endpoint: str, *, nocontext: bool = False) -> str:
        if endpoint.startswith("/"):
            endpoint = endpoint[1:]
        if not nocontext:
            endpoint = f"{self.context}/{self.context_id}/{endpoint}"
        return self.base_url + endpoint

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        query: dict[str, Any] | None = None,
        json_data: Any = None,
        nocontext: bool = False,
        retry_unsafe: bool = False,
    ) -> requests.Response:
        url = self._build_url(endpoint, nocontext=nocontext)
        # D4H validates query booleans as "true"|"1"|"false"|"0"; requests would send "True"/"False".
        if query:
            query = {
                k: (str(v).lower() if isinstance(v, bool) else v)
                for k, v in query.items()
                if v is not None
            }
        # HTTP 429 is rejected before processing and is always safe to retry.
        # HTTP 503 and transport errors may be ambiguous on non-idempotent POST/PATCH,
        # so only retry them for safe methods or when the caller opts in via retry_unsafe=True.
        can_retry_ambiguous = (method.upper() in _SAFE_HTTP_METHODS) or retry_unsafe

        for attempt in range(self._max_retries + 1):
            try:
                resp = self._session.request(
                    method,
                    url,
                    headers=self._headers,
                    params=query,
                    json=json_data,
                    timeout=self.DEFAULT_TIMEOUT,
                )
            except _RETRYABLE_TRANSPORT_ERRORS as exc:
                if can_retry_ambiguous and attempt < self._max_retries:
                    delay = min(2.0 ** attempt, 30.0)
                    logger.info(
                        "Retrying %s %s (attempt %d/%d) after %.2fs due to %s: %s",
                        method,
                        url,
                        attempt + 1,
                        self._max_retries,
                        delay,
                        type(exc).__name__,
                        exc,
                    )
                    time.sleep(delay)
                    continue
                raise

            should_retry_status = resp.status_code == 429 or (
                resp.status_code == 503 and can_retry_ambiguous
            )
            if should_retry_status and attempt < self._max_retries:
                delay = self._parse_retry_after(resp.headers.get("Retry-After"))
                if delay is None:
                    delay = min(2.0 ** attempt, 30.0)
                logger.info(
                    "Retrying %s %s (attempt %d/%d) after %.2fs due to HTTP %d",
                    method,
                    url,
                    attempt + 1,
                    self._max_retries,
                    delay,
                    resp.status_code,
                )
                time.sleep(delay)
                continue

            if resp.status_code >= 400:
                trace_id = resp.headers.get("x-trace-id") or resp.headers.get("X-Trace-Id")
                raise D4HAPIError(
                    resp.status_code,
                    resp.text,
                    trace_id=trace_id,
                    request=f"{method.upper()} {url} params={query!r}",
                )

            return resp

        raise AssertionError("Unreachable retry loop exit")

    def get_request(
        self,
        endpoint: str,
        query: dict[str, Any] | None = None,
        *,
        nocontext: bool = False,
    ) -> Any:
        resp = self._request("GET", endpoint, query=query, nocontext=nocontext)
        payload = resp.json()

        # Return results list when paginated wrapper present
        if isinstance(payload, dict) and "results" in payload:
            total_size = payload.get("totalSize", 0)
            page_size = payload.get("pageSize", 0)
            results = payload["results"]
            if (
                isinstance(results, list)
                and page_size
                and len(results) >= page_size
                and (
                    (isinstance(total_size, int) and total_size > page_size)
                    or total_size == -1
                )
            ):
                raise D4HAPIError(
                    0,
                    f"Response truncated: totalSize={total_size} pageSize={page_size}. "
                    "Increase size param or use get_paginated().",
                )
            return results

        return payload

    def get_paginated(
        self,
        endpoint: str,
        query: dict[str, Any] | None = None,
        *,
        size: int = DEFAULT_PAGE_SIZE,
        nocontext: bool = False,
    ) -> list[dict[str, Any]]:
        """Fetch all pages of a paginated D4H list endpoint, handling totalSize == -1."""
        page_size_req = self._validate_positive_int(size, "size")
        base_query = dict(query or {})
        base_query.pop("page", None)
        base_query["size"] = page_size_req

        all_items: list[dict[str, Any]] = []
        seen_ids: set[Any] = set()
        page = 0

        while True:
            page_query = {**base_query, "page": page}
            resp = self._request("GET", endpoint, query=page_query, nocontext=nocontext)
            payload = resp.json()

            # Some unpaginated D4H endpoints return a bare JSON array with no page/pageSize/
            # totalSize wrapper metadata and cannot be paged further. Note that if an endpoint
            # ever silently capped a bare list to `size`, items beyond `size` would not be fetched.
            if isinstance(payload, list):
                return payload

            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise D4HAPIError(0, f"Expected paginated response for {endpoint}, got {type(payload)}")

            batch = payload["results"]
            total_size = payload.get("totalSize")
            reported_page_size = payload.get("pageSize")
            effective_page_size = (
                reported_page_size
                if isinstance(reported_page_size, int) and reported_page_size > 0
                else page_size_req
            )

            added_in_batch = 0
            for item in batch:
                if isinstance(item, dict) and "id" in item:
                    item_id = item["id"]
                    if item_id in seen_ids:
                        continue
                    seen_ids.add(item_id)
                all_items.append(item)
                added_in_batch += 1

            # Offset pagination under concurrent writes/deletions is best-effort per D4H docs.
            # Stop on a short/empty page, when unique items reach totalSize (so forward page drift
            # producing duplicate IDs does not terminate early), or if a full page adds no new items.
            if not batch or len(batch) < effective_page_size:
                break
            if added_in_batch == 0:
                logger.warning(
                    "Pagination for %s page %d returned %d items with 0 new unique IDs; stopping to avoid loop.",
                    endpoint,
                    page,
                    len(batch),
                )
                break
            if isinstance(total_size, int) and total_size >= 0 and len(all_items) >= total_size:
                break

            page += 1

        return all_items

    def post_request(
        self,
        endpoint: str,
        json_data: dict[str, Any] | list[Any] | None = None,
        query: dict[str, Any] | None = None,
        *,
        nocontext: bool = False,
        retry_unsafe: bool = False,
    ) -> Any:
        resp = self._request(
            "POST",
            endpoint,
            query=query,
            json_data=json_data,
            nocontext=nocontext,
            retry_unsafe=retry_unsafe,
        )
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
        retry_unsafe: bool = False,
    ) -> Any:
        resp = self._request(
            "PATCH",
            endpoint,
            query=query,
            json_data=json_data,
            nocontext=nocontext,
            retry_unsafe=retry_unsafe,
        )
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
        query: dict[str, Any] = {**extra_query}
        if status is not None:
            query["status"] = status
        return self.get_paginated("members", query=query, size=size)

    def list_tags(
        self,
        *,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        """List all tags in the current context."""
        return self.get_paginated("tags", query=extra_query, size=size)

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

    def _list_kind_activities(
        self,
        endpoint: str,
        *,
        after: str | None = None,
        before: str | None = None,
        draft_status: str | list[str] | None = None,
        tag_id: int | None = None,
        tag_bundle_id: int | None = None,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {**extra_query}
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
        return self.get_paginated(endpoint, query=query, size=size)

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
        return self._list_kind_activities(
            "events",
            after=after,
            before=before,
            draft_status=draft_status,
            tag_id=tag_id,
            tag_bundle_id=tag_bundle_id,
            size=size,
            **extra_query,
        )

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
        return self._list_kind_activities(
            "exercises",
            after=after,
            before=before,
            draft_status=draft_status,
            tag_id=tag_id,
            tag_bundle_id=tag_bundle_id,
            size=size,
            **extra_query,
        )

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
        return self._list_kind_activities(
            "incidents",
            after=after,
            before=before,
            draft_status=draft_status,
            tag_id=tag_id,
            tag_bundle_id=tag_bundle_id,
            size=size,
            **extra_query,
        )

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
        validated_team_id = self._validate_team_identifier(team_id, allow_global_id=False)
        validated_activity_id = self._validate_positive_int(activity_id, "activity_id")
        validated_tag_ids = list(
            dict.fromkeys(self._validate_positive_int(t, "tag_id") for t in tag_ids)
        )
        normalized_kind = self.normalize_activity_kind(kind)
        endpoint = f"team/{validated_team_id}/{normalized_kind}/{validated_activity_id}/tags"
        return self.post_request(
            endpoint,
            json_data={"tagIds": validated_tag_ids},
            nocontext=True,
            retry_unsafe=True,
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
        validated_team_id = self._validate_team_identifier(team_id, allow_global_id=True)
        validated_activity_id = self._validate_positive_int(activity_id, "activity_id")
        normalized_kind = self.normalize_activity_kind(kind)
        endpoint = f"team/{validated_team_id}/{normalized_kind}/{validated_activity_id}/publish"
        return self.post_request(
            endpoint,
            json_data={"published": bool(published)},
            nocontext=True,
            retry_unsafe=True,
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
        validated_team_id = self._validate_team_identifier(team_id, allow_global_id=True)
        validated_activity_id = self._validate_positive_int(activity_id, "activity_id")
        normalized_kind = self.normalize_activity_kind(kind)
        endpoint = f"team/{validated_team_id}/{normalized_kind}/{validated_activity_id}/approval"
        return self.post_request(
            endpoint,
            json_data={"approval": bool(approval)},
            nocontext=True,
            retry_unsafe=True,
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

    def get_context_whoami(self) -> dict[str, Any]:
        """Retrieve credential access details for the active context."""
        return self.get_request("whoami")

    def get_context_permissions(self) -> dict[str, dict[str, bool]]:
        """Return the context permissions mapping from GET /v3/{context}/{contextId}/whoami."""
        resp = self.get_context_whoami()
        if not isinstance(resp, dict):
            return {}
        context_block = resp.get("context")
        if not isinstance(context_block, dict):
            return {}
        permissions = context_block.get("permissions")
        return permissions if isinstance(permissions, dict) else {}

    @staticmethod
    def has_permission(permissions: dict[str, Any], resource: str, action: str) -> bool:
        """Safely check whether permissions[resource][action] is truthy."""
        if not isinstance(permissions, dict):
            return False
        block = permissions.get(resource)
        if not isinstance(block, dict):
            return False
        return bool(block.get(action))

    def list_custom_fields(
        self,
        *,
        target_resource_type: str | list[str] | None = None,
        archived: bool | None = None,
        restricted: str | None = None,
        member_privacy: str | None = None,
        size: int = DEFAULT_PAGE_SIZE,
        **extra_query: Any,
    ) -> list[dict[str, Any]]:
        """List custom field definitions in the current context."""
        query: dict[str, Any] = {**extra_query}
        if target_resource_type is not None:
            query["target_resource_type"] = target_resource_type
        if archived is not None:
            query["archived"] = archived
        if restricted is not None:
            query["restricted"] = restricted
        if member_privacy is not None:
            query["member_privacy"] = member_privacy
        return self.get_paginated("custom-fields", query=query, size=size)

    def get_custom_field(self, custom_field_id: int | str) -> dict[str, Any]:
        """Retrieve one custom field definition by numeric ID."""
        validated_id = self._validate_positive_int(custom_field_id, "custom_field_id")
        return self.get_request(f"custom-fields/{validated_id}")

    @staticmethod
    def extract_custom_field_value(resource: dict[str, Any], custom_field_id: int | str) -> Any:
        """Extract the value for custom_field_id from a resource's customFieldValues list."""
        target = str(custom_field_id)
        items = resource.get("customFieldValues")
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                continue
            cf = item.get("customField")
            if not isinstance(cf, dict):
                continue
            cf_id = cf.get("id")
            if cf_id is not None and str(cf_id) == target:
                return item.get("value")
        return None

    @staticmethod
    def _pick_single_context(
        candidates: list[tuple[str, str]],
        label: str,
        *,
        require_present: bool = False,
    ) -> tuple[str, str]:
        if not candidates:
            if require_present:
                raise ValueError(f"No {label} contexts available in whoami.")
            raise ValueError("No organisation or team contexts in whoami.")
        if len(candidates) > 1:
            raise ValueError(
                f"Multiple {label} contexts ({len(candidates)}). "
                "Pass context= and context_id= explicitly."
            )
        return candidates[0]

    def resolve_context(
        self,
        *,
        prefer_organisation: bool = True,
        required_context: str | None = None,
    ) -> tuple[str, str]:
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

        if required_context is not None:
            req = required_context.strip().lower()
            if req == "organisation":
                return self._pick_single_context(org_contexts, "organisation", require_present=True)
            if req == "team":
                return self._pick_single_context(team_contexts, "team", require_present=True)
            raise ValueError(
                f"Cannot auto-resolve context '{required_context}'. Pass context_id= explicitly."
            )

        if prefer_organisation and org_contexts:
            return self._pick_single_context(org_contexts, "organisation")
        if team_contexts:
            return self._pick_single_context(team_contexts, "team")

        raise ValueError("No organisation or team contexts in whoami.")

    def get_member(self, member_id: int | str) -> dict[str, Any]:
        return self.get_request(f"members/{member_id}")

    def update_member(
        self,
        member_id: int | str,
        payload: dict[str, Any],
        *,
        retry_unsafe: bool = False,
    ) -> dict[str, Any]:
        """Update a member via PATCH /v3/{context}/{contextId}/members/{member_id}."""
        validated_id = self._validate_positive_int(member_id, "member_id")
        return self.patch_request(
            f"members/{validated_id}",
            json_data=payload,
            retry_unsafe=retry_unsafe,
        )

    def set_member_custom_field(
        self,
        member_id: int | str,
        custom_field_id: int | str,
        value: str | list[int] | None,
    ) -> dict[str, Any]:
        """Set or clear (value=None) one custom field on a member without touching others."""
        validated_member_id = self._validate_positive_int(member_id, "member_id")
        validated_field_id = self._validate_positive_int(custom_field_id, "custom_field_id")
        if isinstance(value, list):
            if not value:
                raise ValueError(
                    "custom field option list cannot be empty; pass None to clear the field."
                )
            validated_value: str | list[int] | None = [
                self._validate_positive_int(option_id, "custom_field_option_id")
                for option_id in value
            ]
        else:
            validated_value = value
        return self.update_member(
            validated_member_id,
            {"customFieldValues": [{"id": validated_field_id, "value": validated_value}]},
            retry_unsafe=True,
        )

    # --- Attendance helpers ---

    def get_all_attendees(self, incident_id: int | str) -> list[dict[str, Any]]:
        return self.get_paginated(
            "attendance",
            query={
                "activity_id": incident_id,
                "status": "ATTENDING",
                "order": "desc",
            },
            size=self.DEFAULT_PAGE_SIZE,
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
    def __init__(
        self,
        status_code: int,
        body: str,
        *,
        trace_id: str | None = None,
        request: str | None = None,
    ):
        self.status_code = status_code
        self.body = body
        self.trace_id = trace_id
        self.request = request
        trace = f" (x-trace-id: {trace_id})" if trace_id else ""
        req = f" [{request}]" if request else ""
        super().__init__(f"D4H API {status_code}{trace}{req}: {body[:2000]}")
