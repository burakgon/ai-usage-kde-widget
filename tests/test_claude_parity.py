import json
from dataclasses import replace
from datetime import timedelta

import pytest

from conftest import fixture
from ai_usage_kde.core.auth import ClaudeAuthStore, ClaudeCredentials
from ai_usage_kde.core.model import FailureKind, ProviderStatus
from ai_usage_kde.core.snapshot import provider_dict
from ai_usage_kde.providers.claude import (
    USAGE_URL,
    USAGE_WITH_RESET_GRANTS_URL,
    ClaudeProvider,
    billing_usage,
    plan_name,
    reset_grants,
)
from helpers import NOW, Recorder, environment, response


def usage_body(**extra):
    body = json.loads(fixture("claude_usage.json").read_text())
    body.update(extra)
    return body


def stored_credentials(tmp_path, **oauth):
    document = json.loads(fixture("claude_credentials.json").read_text())
    document["claudeAiOauth"].update(oauth)
    document["mcpOAuth"] = {"linear": {"accessToken": "mcp-token"}}
    path = tmp_path / ".credentials.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    store = ClaudeAuthStore(environment({"CLAUDE_CONFIG_DIR": str(tmp_path)}))
    return store.load(), store, path


@pytest.mark.parametrize("subscription,tier,expected", [
    ("max", "default_claude_max_20x", "Ultra"),
    ("max", "default_claude_ultra", "Ultra"),
    ("max", "default_claude_max_5x", "Max"),
    ("claude_max", "", "Max"),
    ("ultra", "", "Ultra"),
    ("pro", "", "Pro"),
    ("team", "default_claude_team_5x", "Team 5x"),
    ("", "default_claude_max_20x", None),
])
def test_plan_names_follow_anthropics_current_names(subscription, tier, expected):
    credentials = ClaudeCredentials("access", "refresh", None, subscription, tier)
    assert plan_name(credentials) == expected


def test_extra_usage_keeps_the_billing_currency():
    euro = billing_usage({
        "is_enabled": True,
        "used_credits": 1234,
        "monthly_limit": 5000,
        "currency": "eur",
    })
    assert (euro.kind, euro.used_amount, euro.limit_amount, euro.currency_code) == (
        "bounded_spend", 12.34, 50.0, "EUR",
    )
    yen = billing_usage({
        "is_enabled": True,
        "used_credits": 1500,
        "currency": "JPY",
        "decimal_places": 0,
    })
    assert (yen.kind, yen.used_amount, yen.currency_code) == ("unbounded_spend", 1500, "JPY")
    assert billing_usage({"is_enabled": True, "used_credits": 0}) is None
    assert billing_usage({"is_enabled": False, "used_credits": 900}) is None


def test_reset_grants_count_unexpired_resets_and_their_expirations():
    soon = NOW + timedelta(hours=20)
    later = NOW + timedelta(days=6)
    resets = reset_grants({
        "eligible": True,
        "grants": [
            {"id": "a", "resets_left": 2, "ends_at": later.isoformat()},
            {"id": "b", "resets_left": 1, "ends_at": soon.isoformat()},
            {"id": "c", "resets_left": 4, "ends_at": (NOW - timedelta(days=1)).isoformat()},
            {"id": "d", "resets_left": 1, "ends_at": None},
        ],
    }, NOW)
    assert resets.available_count == 4
    assert resets.expirations == (soon, later, later)


def test_reset_grants_withheld_or_malformed_are_unknown_not_zero():
    assert reset_grants({"eligible": False, "ineligible_reason": "cli_version"}, NOW) is None
    assert reset_grants({"eligible": False, "ineligible_reason": "surface"}, NOW) is None
    assert reset_grants({"eligible": False, "ineligible_reason": "no_grant"}, NOW).available_count == 0
    assert reset_grants({"eligible": True, "grants": [{"resets_left": 1}]}, NOW) is None
    assert reset_grants(None, NOW) is None


def test_reset_grants_are_read_only_when_the_widget_asks(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    getter = Recorder(response(usage_body()))
    plain = ClaudeProvider(credentials, getter=getter, auth_store=store, now=lambda: NOW).fetch()
    assert getter.urls == [USAGE_URL]
    assert plain.resets is None and plain.reset_detail is None
    assert "resets" not in plain.available_metrics

    grants = {
        "eligible": True,
        "grants": [{"id": "g", "resets_left": 2, "ends_at": (NOW + timedelta(days=2)).isoformat()}],
    }
    getter = Recorder(response(usage_body(cedar_ember=grants)))
    detailed = ClaudeProvider(
        credentials,
        getter=getter,
        auth_store=store,
        now=lambda: NOW,
        read_reset_grants=True,
    ).fetch()
    assert getter.urls == [USAGE_WITH_RESET_GRANTS_URL]
    assert detailed.resets.available_count == 2
    assert detailed.reset_detail.source == "claude_grants"
    assert detailed.reset_detail.resets == detailed.resets
    assert "resets" in detailed.available_metrics


# What the widget reads when a grants read was throttled. The QML test
# feeds this exact object, so both suites pin one spelling.
GRANTS_THROTTLED = {"source": "claude_grants_throttled", "resets": None}


def grants_provider(credentials, store, getter, **options):
    return ClaudeProvider(
        credentials,
        getter=getter,
        auth_store=store,
        now=lambda: NOW,
        read_reset_grants=True,
        **options,
    )


def test_a_throttled_grants_read_falls_back_to_a_plain_read(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    getter = Recorder(response({}, 429, {"Retry-After": "120"}), response(usage_body()))
    usage = grants_provider(credentials, store, getter).fetch()
    assert getter.urls == [USAGE_WITH_RESET_GRANTS_URL, USAGE_URL]
    assert usage.status == ProviderStatus.OK
    assert usage.failure_kind is None
    assert [window.kind for window in usage.windows][:2] == ["session", "weekly"]
    assert usage.resets is None
    assert provider_dict(usage)["reset_detail"] == GRANTS_THROTTLED


def test_a_throttled_plain_read_after_the_grants_still_waits(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    getter = Recorder(response({}, 429), response({}, 429, {"Retry-After": "120"}))
    usage = grants_provider(credentials, store, getter).fetch()
    assert getter.urls == [USAGE_WITH_RESET_GRANTS_URL, USAGE_URL]
    assert usage.status == ProviderStatus.RATE_LIMITED
    assert usage.failure_kind == FailureKind.RATE_LIMITED
    assert usage.retry_at == NOW + timedelta(seconds=120)
    assert provider_dict(usage)["reset_detail"] == GRANTS_THROTTLED


def test_the_read_after_a_refresh_stays_plain_once_the_grants_were_throttled(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    getter = Recorder(response({}, 429), response({}, 401), response(usage_body()))
    poster = Recorder(response({
        "access_token": "fresh-access",
        "refresh_token": "fresh-refresh",
        "expires_in": 3600,
    }))
    usage = grants_provider(credentials, store, getter, json_poster=poster).fetch()
    assert getter.urls == [USAGE_WITH_RESET_GRANTS_URL, USAGE_URL, USAGE_URL]
    assert len(poster.calls) == 1
    assert usage.status == ProviderStatus.OK
    assert provider_dict(usage)["reset_detail"] == GRANTS_THROTTLED


def test_a_failure_after_a_throttled_grants_read_still_postpones_them(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    getter = Recorder(response({}, 429), OSError("offline"))
    usage = grants_provider(credentials, store, getter).fetch()
    assert getter.urls == [USAGE_WITH_RESET_GRANTS_URL, USAGE_URL]
    assert usage.status == ProviderStatus.ERROR
    assert usage.failure_kind == FailureKind.TRANSIENT
    assert provider_dict(usage)["reset_detail"] == GRANTS_THROTTLED


def test_windows_carry_their_start_for_the_pace_forecast(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    usage = ClaudeProvider(
        credentials,
        getter=Recorder(response(usage_body())),
        auth_store=store,
        now=lambda: NOW,
    ).fetch()
    by_kind = {window.kind: window for window in usage.windows}
    assert by_kind["session"].starts_at == by_kind["session"].resets_at - timedelta(hours=5)
    assert by_kind["weekly"].starts_at == by_kind["weekly"].resets_at - timedelta(days=7)
    assert by_kind["fable"].starts_at == by_kind["fable"].resets_at - timedelta(days=7)


def test_organization_oauth_block_is_reported_without_refreshing(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    blocked = response(
        {"error": {"details": {"error_code": "oauth_not_allowed_for_organization"}}},
        status=403,
    )
    poster = Recorder()
    usage = ClaudeProvider(
        credentials,
        getter=Recorder(blocked),
        json_poster=poster,
        auth_store=store,
        now=lambda: NOW,
    ).fetch()
    assert usage.status == ProviderStatus.UNAUTHENTICATED
    assert "doesn't allow OAuth" in usage.error_message
    assert poster.calls == []


def test_rate_limit_retry_is_capped_at_an_hour(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    usage = ClaudeProvider(
        credentials,
        getter=Recorder(response({}, 429, {"Retry-After": "86400"})),
        auth_store=store,
        now=lambda: NOW,
    ).fetch()
    assert usage.failure_kind == FailureKind.RATE_LIMITED
    assert usage.retry_at == NOW + timedelta(hours=1)


def test_refreshed_login_is_merged_and_mcp_logins_are_kept(tmp_path):
    credentials, store, path = stored_credentials(tmp_path, expiresAt=0)
    poster = Recorder(response({
        "access_token": "fresh-access",
        "refresh_token": "fresh-refresh",
        "expires_in": 3600,
    }))
    usage = ClaudeProvider(
        credentials,
        getter=Recorder(response(usage_body())),
        json_poster=poster,
        auth_store=store,
        now=lambda: NOW,
    ).fetch()
    assert usage.status == ProviderStatus.OK
    saved = json.loads(path.read_text())
    assert saved["mcpOAuth"] == {"linear": {"accessToken": "mcp-token"}}
    assert saved["claudeAiOauth"]["accessToken"] == "fresh-access"
    assert saved["claudeAiOauth"]["refreshToken"] == "fresh-refresh"
    assert saved["claudeAiOauth"]["expiresAt"] == int(NOW.timestamp() * 1000) + 3_600_000
    assert saved["claudeAiOauth"]["subscriptionType"] == "max"


def test_a_new_mcp_login_beside_the_same_claude_login_does_not_block_the_save(tmp_path):
    credentials, store, path = stored_credentials(tmp_path, expiresAt=0)
    document = json.loads(path.read_text())
    document["mcpOAuth"]["github"] = {"accessToken": "new-mcp"}
    path.write_text(json.dumps(document))
    poster = Recorder(response({"access_token": "fresh-access", "expires_in": 60}))
    ClaudeProvider(
        credentials,
        getter=Recorder(response(usage_body())),
        json_poster=poster,
        auth_store=store,
        now=lambda: NOW,
    ).fetch()
    saved = json.loads(path.read_text())
    assert saved["claudeAiOauth"]["accessToken"] == "fresh-access"
    assert saved["mcpOAuth"]["github"] == {"accessToken": "new-mcp"}


def test_login_that_keeps_changing_ends_the_refresh_as_temporary(tmp_path):
    credentials, store, path = stored_credentials(tmp_path, expiresAt=0)
    rotations = iter(range(10))

    def claude_code_renews(*args, **kwargs):
        # Claude Code writes a newer login while every refresh is in flight.
        document = json.loads(path.read_text())
        document["claudeAiOauth"]["refreshToken"] = f"claude-code-{next(rotations)}"
        document["claudeAiOauth"]["expiresAt"] = 0
        path.write_text(json.dumps(document))
        return response({"access_token": "ours", "refresh_token": "ours"})

    usage = ClaudeProvider(
        credentials,
        getter=Recorder(),
        json_poster=claude_code_renews,
        auth_store=store,
        now=lambda: NOW,
    ).fetch()
    assert usage.status == ProviderStatus.ERROR
    assert usage.failure_kind == FailureKind.TRANSIENT
    assert "changed while refreshing" in usage.error_message
    assert json.loads(path.read_text())["claudeAiOauth"]["accessToken"] != "ours"


def test_reading_is_not_published_for_a_login_replaced_meanwhile(tmp_path):
    credentials, store, path = stored_credentials(tmp_path)
    first_read = True

    def getter(url, headers, timeout=15.0):
        nonlocal first_read
        if first_read:
            first_read = False
            document = json.loads(path.read_text())
            document["claudeAiOauth"]["accessToken"] = "signed-in-again"
            path.write_text(json.dumps(document))
        return response(usage_body())

    seen_tokens = []

    def recording_getter(url, headers, timeout=15.0):
        seen_tokens.append(headers["Authorization"])
        return getter(url, headers, timeout)

    usage = ClaudeProvider(
        credentials,
        getter=recording_getter,
        auth_store=store,
        now=lambda: NOW,
    ).fetch()
    assert usage.status == ProviderStatus.OK
    assert seen_tokens == ["Bearer acc-123", "Bearer signed-in-again"]


def test_expired_token_without_refresh_token_is_sent_once_then_reported():
    credentials = ClaudeCredentials("old-access", "", 0, "pro", "", None)
    usage = ClaudeProvider(
        credentials,
        getter=Recorder(response({}, 401)),
        auth_store=ClaudeAuthStore(environment()),
        now=lambda: NOW,
    ).fetch()
    assert usage.status == ProviderStatus.UNAUTHENTICATED
    assert "Token expired" in usage.error_message


def test_credentials_replace_keeps_document_for_merge(tmp_path):
    credentials, store, _ = stored_credentials(tmp_path)
    updated = replace(credentials, access_token="x")
    assert ClaudeAuthStore.login_generation(updated.document) == ClaudeAuthStore.login_generation(
        credentials.document
    )
