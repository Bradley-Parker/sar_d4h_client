from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import MagicMock, patch

import pytest
import requests

from d4h_client import D4HAPIError, D4HClient


def _mock_response(status_code: int = 200, json_data=None, text: str = "", headers: dict | None = None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.text = text
    resp.content = b"body" if (json_data is not None or text) else b""
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


def _make_client(session=None, **kwargs) -> D4HClient:
    kwargs.setdefault("pat", "test-pat")
    kwargs.setdefault("context", "team")
    kwargs.setdefault("context_id", "123")
    kwargs.setdefault("session", session or MagicMock())
    return D4HClient(**kwargs)


def test_default_user_agent_and_base_url():
    session = MagicMock()
    session.request.return_value = _mock_response(json_data={"ok": True})
    client = _make_client(session=session)

    client.get_request("teams/123")
    _, kwargs = session.request.call_args
    assert kwargs["headers"]["Authorization"] == "Bearer test-pat"
    assert "sar-d4h-client/" in kwargs["headers"]["User-Agent"]
    assert session.request.call_args.args[1] == "https://api.team-manager.ca.d4h.com/v3/team/123/teams/123"


def test_custom_user_agent_and_base_url_env(monkeypatch):
    monkeypatch.setenv("D4H_BASE_URL", "https://api.team-manager.us.d4h.com/v3")
    monkeypatch.setenv("D4H_USER_AGENT", "custom-app/1.0 (+https://example.com)")
    session = MagicMock()
    session.request.return_value = _mock_response(json_data={"ok": True})
    client = _make_client(session=session)

    client.get_request("whoami", nocontext=True)
    assert session.request.call_args.args[1] == "https://api.team-manager.us.d4h.com/v3/whoami"
    assert session.request.call_args.kwargs["headers"]["User-Agent"] == "custom-app/1.0 (+https://example.com)"


def test_partial_env_context_enforces_team(monkeypatch):
    monkeypatch.setenv("D4H_PAT", "test-pat")
    monkeypatch.setenv("D4H_CONTEXT", "team")
    monkeypatch.setenv("D4H_CONTEXT_ID", "")

    session = MagicMock()
    session.request.return_value = _mock_response(
        json_data={
            "officers": [{"owner": {"resourceType": "Organisation", "id": 1}}],
            "members": [{"owner": {"resourceType": "Team", "id": 42}}],
        }
    )

    client = D4HClient(session=session)
    assert (client.context, client.context_id) == ("team", "42")


def test_context_id_without_context_raises(monkeypatch):
    monkeypatch.setenv("D4H_PAT", "test-pat")
    monkeypatch.delenv("D4H_CONTEXT", raising=False)
    monkeypatch.delenv("D4H_CONTEXT_ID", raising=False)
    with pytest.raises(ValueError, match="context .* is required"):
        D4HClient(context_id="42", session=MagicMock())


def test_required_context_mismatch_raises(monkeypatch):
    monkeypatch.setenv("D4H_PAT", "test-pat")
    monkeypatch.setenv("D4H_CONTEXT", "team")
    monkeypatch.delenv("D4H_CONTEXT_ID", raising=False)

    session = MagicMock()
    session.request.return_value = _mock_response(
        json_data={
            "officers": [{"owner": {"resourceType": "Organisation", "id": 1}}],
            "members": [],
        }
    )
    with pytest.raises(ValueError, match="No team contexts"):
        D4HClient(session=session)


def test_get_paginated_positive_total_size_and_dedupe():
    session = MagicMock()
    session.request.side_effect = [
        _mock_response(json_data={"results": [{"id": 1}, {"id": 2}], "page": 0, "pageSize": 2, "totalSize": 3}),
        _mock_response(json_data={"results": [{"id": 2}, {"id": 3}], "page": 1, "pageSize": 2, "totalSize": 3}),
    ]
    client = _make_client(session=session)

    items = client.get_paginated("events", size=2)
    assert [i["id"] for i in items] == [1, 2, 3]
    assert session.request.call_count == 2
    assert session.request.call_args_list[0].kwargs["params"]["page"] == 0
    assert session.request.call_args_list[1].kwargs["params"]["page"] == 1


def test_get_paginated_handles_forward_page_drift_and_stops_on_all_duplicate_page(caplog):
    session = MagicMock()
    session.request.side_effect = [
        _mock_response(json_data={"results": [{"id": 1}, {"id": 2}], "page": 0, "pageSize": 2, "totalSize": 4}),
        _mock_response(json_data={"results": [{"id": 2}, {"id": 3}], "page": 1, "pageSize": 2, "totalSize": 4}),
        _mock_response(json_data={"results": [{"id": 4}], "page": 2, "pageSize": 2, "totalSize": 4}),
    ]
    client = _make_client(session=session)

    items = client.get_paginated("events", size=2)
    assert [i["id"] for i in items] == [1, 2, 3, 4]
    assert session.request.call_count == 3

    # Full page of only duplicate IDs stops cleanly with a warning instead of looping forever
    session.request.reset_mock()
    session.request.side_effect = [
        _mock_response(json_data={"results": [{"id": 1}, {"id": 2}], "page": 0, "pageSize": 2, "totalSize": 10}),
        _mock_response(json_data={"results": [{"id": 1}, {"id": 2}], "page": 1, "pageSize": 2, "totalSize": 10}),
    ]
    with caplog.at_level(logging.WARNING, logger="d4h_client"):
        items = client.get_paginated("events", size=2)
    assert [i["id"] for i in items] == [1, 2]
    assert session.request.call_count == 2
    assert "0 new unique IDs" in caplog.text


def test_get_paginated_unknown_total_size_minus_one():
    session = MagicMock()
    session.request.side_effect = [
        _mock_response(json_data={"results": [{"id": 10}, {"id": 11}], "page": 0, "pageSize": 2, "totalSize": -1}),
        _mock_response(json_data={"results": [{"id": 12}], "page": 1, "pageSize": 2, "totalSize": -1}),
    ]
    client = _make_client(session=session)

    items = client.get_paginated("tags", size=2)
    assert [i["id"] for i in items] == [10, 11, 12]
    assert session.request.call_count == 2


def test_get_request_raises_on_truncation_and_minus_one_full_page():
    session = MagicMock()
    client = _make_client(session=session)

    session.request.return_value = _mock_response(
        json_data={"results": [{"id": 1}, {"id": 2}], "page": 0, "pageSize": 2, "totalSize": 5}
    )
    with pytest.raises(D4HAPIError, match="truncated"):
        client.get_request("events")

    session.request.return_value = _mock_response(
        json_data={"results": [{"id": 1}, {"id": 2}], "page": 0, "pageSize": 2, "totalSize": -1}
    )
    with pytest.raises(D4HAPIError, match="truncated"):
        client.get_request("events")


def test_retry_on_429_numeric_and_503_http_date(caplog):
    future_date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=3), usegmt=True)
    session = MagicMock()
    session.request.side_effect = [
        _mock_response(status_code=429, text="slow down", headers={"Retry-After": "1.5"}),
        _mock_response(status_code=503, text="unavailable", headers={"Retry-After": future_date}),
        _mock_response(status_code=200, json_data={"ok": True}),
    ]
    client = _make_client(session=session, max_retries=3)

    with caplog.at_level(logging.INFO, logger="d4h_client"), patch("d4h_client.time.sleep") as mock_sleep:
        result = client.post_request(
            "team/123/events/1/tags",
            json_data={"tagIds": [1]},
            nocontext=True,
            retry_unsafe=True,
        )

    assert result == {"ok": True}
    assert mock_sleep.call_count == 2
    assert mock_sleep.call_args_list[0].args[0] == 1.5
    assert 0.0 <= mock_sleep.call_args_list[1].args[0] <= 4.0
    assert "HTTP 429" in caplog.text
    assert "HTTP 503" in caplog.text


def test_post_request_default_retries_429_only_not_503_or_transport_error():
    session = MagicMock()
    client = _make_client(session=session, max_retries=2)

    # 429 is rejected before processing and is retried on generic POST
    session.request.side_effect = [
        _mock_response(status_code=429, text="rate limit", headers={"Retry-After": "0.5"}),
        _mock_response(status_code=200, json_data={"id": 1}),
    ]
    with patch("d4h_client.time.sleep") as mock_sleep:
        assert client.post_request("events", json_data={"reference": "EV"}) == {"id": 1}
    assert session.request.call_count == 2
    mock_sleep.assert_called_once_with(0.5)

    # 503 is NOT retried by default on generic POST
    session.request.reset_mock()
    session.request.side_effect = [_mock_response(status_code=503, text="upstream down")]
    with patch("d4h_client.time.sleep") as mock_sleep:
        with pytest.raises(D4HAPIError) as exc_info:
            client.post_request("events", json_data={"reference": "EV"})
    assert exc_info.value.status_code == 503
    assert session.request.call_count == 1
    mock_sleep.assert_not_called()

    # Transport errors are NOT retried by default on generic POST
    session.request.reset_mock()
    session.request.side_effect = requests.exceptions.Timeout("read timed out")
    with patch("d4h_client.time.sleep") as mock_sleep:
        with pytest.raises(requests.exceptions.Timeout):
            client.post_request("events", json_data={"reference": "EV"})
    assert session.request.call_count == 1
    mock_sleep.assert_not_called()


@pytest.mark.parametrize(
    "exc",
    [
        requests.exceptions.ConnectionError("conn reset"),
        requests.exceptions.Timeout("timed out"),
        requests.exceptions.ChunkedEncodingError("chunk broken"),
    ],
)
def test_retries_transport_errors_on_get_and_idempotent_activity_writes(exc):
    session = MagicMock()
    client = _make_client(session=session, max_retries=2)

    # GET retries transient transport error
    session.request.side_effect = [exc, _mock_response(json_data={"id": 1})]
    with patch("d4h_client.time.sleep") as mock_sleep:
        assert client.get_request("teams/123") == {"id": 1}
    assert session.request.call_count == 2
    mock_sleep.assert_called_once_with(1.0)

    # set_activity_tags / set_activity_published opt in via retry_unsafe=True
    session.request.reset_mock()
    session.request.side_effect = [exc, _mock_response(json_data={"published": True})]
    with patch("d4h_client.time.sleep") as mock_sleep:
        assert client.set_activity_published(123, "events", 55, True) == {"published": True}
    assert session.request.call_count == 2
    mock_sleep.assert_called_once_with(1.0)


def test_parse_retry_after_logs_warning_when_clamped(caplog):
    with caplog.at_level(logging.WARNING, logger="d4h_client"):
        assert D4HClient._parse_retry_after("120") == 60.0
    assert "clamping backoff to 60.0s" in caplog.text


def test_no_retry_on_400_or_409_and_captures_trace_id():
    session = MagicMock()
    client = _make_client(session=session, max_retries=3)

    for code in (400, 409):
        session.request.reset_mock()
        session.request.return_value = _mock_response(
            status_code=code,
            text=f"error {code}",
            headers={"x-trace-id": f"trace-{code}"},
        )
        with patch("d4h_client.time.sleep") as mock_sleep:
            with pytest.raises(D4HAPIError) as exc_info:
                client.post_request("team/123/events/1/tags", json_data={"tagIds": [1]}, nocontext=True)

        assert session.request.call_count == 1
        mock_sleep.assert_not_called()
        assert exc_info.value.status_code == code
        assert exc_info.value.trace_id == f"trace-{code}"
        assert f"trace-{code}" in str(exc_info.value)


@pytest.mark.parametrize("bad_val", [1.9, -1.5, float("nan"), float("inf"), "1.9", "abc", True, 0, -5])
def test_validate_positive_int_rejects_non_integral_and_invalid_values(bad_val):
    with pytest.raises(ValueError, match="tag_id"):
        D4HClient._validate_positive_int(bad_val, "tag_id")


def test_write_helpers_validate_ids_and_dedupe_tag_ids():
    session = MagicMock()
    session.request.return_value = _mock_response(json_data={"id": 55})
    client = _make_client(session=session)

    with pytest.raises(ValueError, match="team_id"):
        client.set_activity_tags(0, "events", 55, [1])
    with pytest.raises(ValueError, match="team_id"):
        client.set_activity_tags(-1, "events", 55, [1])
    with pytest.raises(ValueError, match="activity_id"):
        client.set_activity_tags(123, "events", 0, [1])
    with pytest.raises(ValueError, match="tag_id"):
        client.set_activity_tags(123, "events", 55, [1, 0])
    with pytest.raises(ValueError, match="tag_id"):
        client.set_activity_tags(123, "events", 55, [1, -5])
    with pytest.raises(ValueError, match="tag_id"):
        client.set_activity_tags(123, "events", 55, [1.9])

    client.set_activity_tags(123, "events", 55, [1, 2, 1])
    assert session.request.call_args.args[1].endswith("/v3/team/123/events/55/tags")
    assert session.request.call_args.kwargs["json"] == {"tagIds": [1, 2]}

    # Global 32-char hex ID allowed for publish & approval, rejected for tags
    hex_id = "0123456789abcdef0123456789abcdef"
    with pytest.raises(ValueError, match="team_id"):
        client.set_activity_tags(hex_id, "events", 55, [1])
    client.set_activity_published(hex_id, "events", 55, False)
    assert session.request.call_args.args[1].endswith(f"/v3/team/{hex_id}/events/55/publish")
    client.set_activity_approval(hex_id, "incidents", 55, True)
    assert session.request.call_args.args[1].endswith(f"/v3/team/{hex_id}/incidents/55/approval")


def test_list_activities_forwards_extra_filters_and_get_tag_catalog_removed():
    session = MagicMock()
    session.request.return_value = _mock_response(
        json_data={"results": [{"id": 1}], "page": 0, "pageSize": 1000, "totalSize": 1}
    )
    client = _make_client(session=session)

    assert not hasattr(client, "get_tag_catalog")

    items = client.list_activities(
        "exercise",
        starts_after="2026-01-01T00:00:00Z",
        ends_before="2026-01-31T23:59:59Z",
        include_ongoing=True,
        team_id=123,
    )
    assert items == [{"id": 1}]
    assert session.request.call_args.args[1].endswith("/v3/team/123/exercises")
    assert session.request.call_args.kwargs["params"] == {
        "starts_after": "2026-01-01T00:00:00Z",
        "ends_before": "2026-01-31T23:59:59Z",
        "include_ongoing": "true",
        "team_id": 123,
        "size": 1000,
        "page": 0,
    }


def test_query_booleans_serialized_lowercase():
    from unittest.mock import MagicMock
    import d4h_client as m
    c = m.D4HClient.__new__(m.D4HClient)
    c._max_retries = 0
    c._headers = {}
    c._build_url = lambda *a, **k: "http://x/"
    resp = MagicMock(status_code=200)
    c._session = MagicMock()
    c._session.request.return_value = resp
    c._request("GET", "events", query={"include_ongoing": True, "deleted": False, "skip": None, "size": 5})
    assert c._session.request.call_args.kwargs["params"] == {
        "include_ongoing": "true", "deleted": "false", "size": 5,
    }


def test_get_context_whoami_permissions_and_has_permission():
    session = MagicMock()
    session.request.return_value = _mock_response(
        json_data={
            "context": {
                "permissions": {
                    "Member": {"READ": True, "UPDATE": False, "READ_SECURE": True},
                }
            }
        }
    )
    client = _make_client(session=session)

    raw = client.get_context_whoami()
    assert session.request.call_args.args[1] == "https://api.team-manager.ca.d4h.com/v3/team/123/whoami"
    assert "context" in raw

    perms = client.get_context_permissions()
    assert D4HClient.has_permission(perms, "Member", "READ") is True
    assert D4HClient.has_permission(perms, "Member", "UPDATE") is False
    assert D4HClient.has_permission(perms, "Member", "MISSING") is False
    assert D4HClient.has_permission(perms, "Unknown", "READ") is False
    assert D4HClient.has_permission({}, "Member", "READ") is False

    # Missing context/permissions returns {}
    session.request.return_value = _mock_response(json_data={})
    assert client.get_context_permissions() == {}
    session.request.return_value = _mock_response(json_data={"context": {"permissions": None}})
    assert client.get_context_permissions() == {}


def test_list_custom_fields_and_get_custom_field():
    session = MagicMock()
    session.request.side_effect = [
        _mock_response(
            json_data={"results": [{"id": 10, "title": "CalTopo ID"}, {"id": 11, "title": "Radio"}], "page": 0, "pageSize": 2, "totalSize": 3}
        ),
        _mock_response(
            json_data={"results": [{"id": 12, "title": "Badge"}], "page": 1, "pageSize": 2, "totalSize": 3}
        ),
    ]
    client = _make_client(session=session)

    fields = client.list_custom_fields(
        target_resource_type="Member",
        archived=False,
        restricted="UNRESTRICTED",
        member_privacy="VIEWABLE",
        size=2,
        sort="ordering",
    )
    assert [f["id"] for f in fields] == [10, 11, 12]
    assert session.request.call_count == 2
    assert session.request.call_args_list[0].args[1] == "https://api.team-manager.ca.d4h.com/v3/team/123/custom-fields"
    assert session.request.call_args_list[0].kwargs["params"] == {
        "target_resource_type": "Member",
        "archived": "false",
        "restricted": "UNRESTRICTED",
        "member_privacy": "VIEWABLE",
        "sort": "ordering",
        "size": 2,
        "page": 0,
    }

    session.request.reset_mock()
    session.request.side_effect = None
    session.request.return_value = _mock_response(json_data={"id": 42, "title": "CalTopo ID"})
    field = client.get_custom_field("42")
    assert field["id"] == 42
    assert session.request.call_args.args[1] == "https://api.team-manager.ca.d4h.com/v3/team/123/custom-fields/42"

    with pytest.raises(ValueError, match="custom_field_id"):
        client.get_custom_field(0)
    with pytest.raises(ValueError, match="custom_field_id"):
        client.get_custom_field("abc")


def test_extract_custom_field_value():
    member = {
        "id": 99,
        "customFieldValues": [
            {"customField": {"id": 1, "type": "NUMBER"}, "value": "123.45"},
            {"customField": {"id": 7, "type": "TEXT"}, "value": "ABC123"},
            {"customField": {"id": 8, "type": "MULTIPLE_CHOICE"}, "value": [10, 20]},
            {"customField": None, "value": "ignored"},
        ],
    }
    assert D4HClient.extract_custom_field_value(member, 7) == "ABC123"
    assert D4HClient.extract_custom_field_value(member, "7") == "ABC123"
    assert D4HClient.extract_custom_field_value(member, 8) == [10, 20]
    assert D4HClient.extract_custom_field_value(member, 999) is None
    assert D4HClient.extract_custom_field_value({}, 7) is None
    assert D4HClient.extract_custom_field_value({"customFieldValues": []}, 7) is None


def test_update_member_and_set_member_custom_field():
    session = MagicMock()
    session.request.return_value = _mock_response(json_data={"id": 55})
    client = _make_client(session=session, max_retries=2)

    # Generic update_member validates member_id and sends PATCH
    with pytest.raises(ValueError, match="member_id"):
        client.update_member(0, {"notes": "x"})
    client.update_member("55", {"notes": "updated"})
    assert session.request.call_args.args[0] == "PATCH"
    assert session.request.call_args.args[1] == "https://api.team-manager.ca.d4h.com/v3/team/123/members/55"
    assert session.request.call_args.kwargs["json"] == {"notes": "updated"}

    # set_member_custom_field string value + retry_unsafe=True (retries 503)
    session.request.side_effect = [
        _mock_response(status_code=503, text="temp unavailable"),
        _mock_response(status_code=200, json_data={"id": 55}),
    ]
    with patch("d4h_client.time.sleep") as mock_sleep:
        res = client.set_member_custom_field(55, "12", "ABC123")
    assert res == {"id": 55}
    assert session.request.call_args.args[0] == "PATCH"
    assert session.request.call_args.args[1] == "https://api.team-manager.ca.d4h.com/v3/team/123/members/55"
    assert session.request.call_args.kwargs["json"] == {
        "customFieldValues": [{"id": 12, "value": "ABC123"}]
    }
    mock_sleep.assert_called_once()

    # None clears the field
    session.request.side_effect = None
    session.request.return_value = _mock_response(json_data={"id": 55})
    client.set_member_custom_field(55, 12, None)
    assert session.request.call_args.kwargs["json"] == {
        "customFieldValues": [{"id": 12, "value": None}]
    }

    # Choice list validates option IDs and rejects empty list
    client.set_member_custom_field(55, 12, [101, 102])
    assert session.request.call_args.kwargs["json"] == {
        "customFieldValues": [{"id": 12, "value": [101, 102]}]
    }
    with pytest.raises(ValueError, match="cannot be empty"):
        client.set_member_custom_field(55, 12, [])
    with pytest.raises(ValueError, match="custom_field_option_id"):
        client.set_member_custom_field(55, 12, [0])
    with pytest.raises(ValueError, match="custom_field_id"):
        client.set_member_custom_field(55, -1, "ABC123")
    with pytest.raises(ValueError, match="member_id"):
        client.set_member_custom_field("bad", 12, "ABC123")

