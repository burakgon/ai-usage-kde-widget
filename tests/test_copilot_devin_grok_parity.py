import json
from datetime import timedelta

from ai_usage_kde.core.auth import SecretToolStore
from ai_usage_kde.core.model import FailureKind, ProviderStatus
from ai_usage_kde.providers.copilot import CopilotAuthStore, CopilotProvider
from ai_usage_kde.providers.devin import DevinProvider
from ai_usage_kde.providers.grok import GrokAuthStore, GrokProvider
from helpers import NOW, Recorder, environment, response


def copilot(getter, tmp_path):
    config = tmp_path / "config"
    hosts = config / "gh/hosts.yml"
    hosts.parent.mkdir(parents=True)
    hosts.write_text("github.com:\n    oauth_token: gho_example\n    user: octocat\n")
    store = CopilotAuthStore(environment({"XDG_CONFIG_HOME": str(config)}), SecretToolStore(executable=""))
    return CopilotProvider(store, getter=getter, now=lambda: NOW)


def test_github_rate_limit_403_is_not_an_expired_token(tmp_path):
    reset = int((NOW + timedelta(minutes=20)).timestamp())
    usage = copilot(Recorder(response({}, 403, {
        "x-ratelimit-remaining": "0",
        "x-ratelimit-reset": str(reset),
    })), tmp_path).fetch()
    assert usage.failure_kind == FailureKind.RATE_LIMITED
    assert usage.retry_at == NOW + timedelta(minutes=20)

    far = int((NOW + timedelta(days=1)).timestamp())
    capped = copilot(Recorder(response({}, 403, {
        "x-ratelimit-remaining": "0",
        "x-ratelimit-reset": str(far),
    })), tmp_path / "b").fetch()
    assert capped.retry_at == NOW + timedelta(hours=1)

    with_retry = copilot(Recorder(response({}, 403, {"Retry-After": "90"})), tmp_path / "c").fetch()
    assert with_retry.retry_at == NOW + timedelta(seconds=90)

    rejected = copilot(Recorder(response({}, 403)), tmp_path / "d").fetch()
    assert rejected.status == ProviderStatus.UNAUTHENTICATED


def test_github_cli_token_reads_copilot_usage(tmp_path):
    getter = Recorder(response({
        "copilot_plan": "individual",
        "quota_reset_date": "2027-02-01",
        "quota_snapshots": {"premium_interactions": {"entitlement": 300, "remaining": 150}},
    }))
    usage = copilot(getter, tmp_path).fetch()
    assert usage.status == ProviderStatus.OK
    assert getter.calls[0][1][0]["Authorization"] == "token gho_example"
    window = usage.windows[0]
    assert window.used_percent == 50
    assert window.starts_at.isoformat() == "2027-01-01T00:00:00+00:00"

    no_access = copilot(Recorder(response({"message": "Not Found"}, 404)), tmp_path / "e").fetch()
    assert no_access.status == ProviderStatus.UNAUTHENTICATED
    assert "no Copilot access" in no_access.error_message


def devin_body(**plan_status):
    return {"userStatus": {"planStatus": plan_status}}


def test_devin_omitted_share_with_a_reset_is_fully_used():
    usage = DevinProvider.map(response(devin_body(
        dailyQuotaResetAtUnix=1_800_000_000,
        weeklyQuotaRemainingPercent=40,
        weeklyQuotaResetAtUnix=1_800_100_000,
        planInfo={"planName": "Pro"},
    )), NOW)
    assert [(window.kind, window.used_percent) for window in usage.windows] == [
        ("daily", 100),
        ("weekly", 60),
    ]
    daily, weekly = usage.windows
    assert daily.starts_at == daily.resets_at - timedelta(days=1)
    assert weekly.starts_at == weekly.resets_at - timedelta(days=7)


def test_devin_unreadable_share_is_a_changed_schema():
    usage = DevinProvider.map(response(devin_body(dailyQuotaRemainingPercent="lots")), NOW)
    assert usage.failure_kind == FailureKind.INVALID_RESPONSE


def test_devin_hidden_daily_quota_carries_the_weekly_row():
    usage = DevinProvider.map(response(devin_body(
        dailyQuotaRemainingPercent=30,
        dailyQuotaResetAtUnix=1_800_000_000,
        planInfo={"hideDailyQuota": True},
    )), NOW)
    assert [(window.kind, window.used_percent, window.resets_at) for window in usage.windows] == [
        ("weekly", 70, None),
    ]


def grok_store(tmp_path, monkeypatch, document):
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(document))
    store = GrokAuthStore(now=lambda: NOW)
    monkeypatch.setattr(store, "auth_path", lambda: path)
    return store, path


def test_grok_team_accounts_and_rate_limits():
    team = GrokProvider.map(response({"error": "User has no personal team"}, 412), None, NOW)
    assert team.error_message == "Grok team accounts have no personal quota."
    limited = GrokProvider.map(response({}, 429, {"Retry-After": "30"}), None, NOW)
    assert limited.failure_kind == FailureKind.RATE_LIMITED
    assert limited.retry_at == NOW + timedelta(seconds=30)


def test_grok_weekly_window_uses_the_period_start():
    usage = GrokProvider.map(response({"config": {
        "creditUsagePercent": 12,
        "currentPeriod": {
            "type": "USAGE_PERIOD_TYPE_WEEKLY",
            "start": "2027-01-10T00:00:00Z",
            "end": "2027-01-17T00:00:00Z",
        },
    }}), None, NOW)
    assert usage.windows[0].starts_at.isoformat() == "2027-01-10T00:00:00+00:00"


def test_grok_refresh_merges_into_the_stored_entry(tmp_path, monkeypatch):
    document = {
        "user::client": {
            "key": "old",
            "refresh_token": "r1",
            "expires_at": "2027-01-15T12:01:00Z",
            "team_id": "kept",
        },
        "other::client": {"key": "other"},
    }
    store, path = grok_store(tmp_path, monkeypatch, document)
    getter = Recorder(
        response({"config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": "2027-01-20T00:00:00Z"}}}),
        response({"subscription_tier_display": "SuperGrok"}),
    )

    def poster(url, fields, headers, timeout=15.0):
        # Another Grok entry changes meanwhile; only this entry matters.
        current = json.loads(path.read_text())
        current["other::client"]["key"] = "other-renewed"
        path.write_text(json.dumps(current))
        return response({"access_token": "new", "refresh_token": "r2", "expires_in": 3600})

    usage = GrokProvider(store, getter=getter, form_poster=poster, now=lambda: NOW).fetch()
    assert usage.status == ProviderStatus.OK
    saved = json.loads(path.read_text())
    assert saved["user::client"]["key"] == "new"
    assert saved["user::client"]["refresh_token"] == "r2"
    assert saved["user::client"]["team_id"] == "kept"
    assert saved["user::client"]["expires_at"].endswith("Z")
    assert saved["other::client"]["key"] == "other-renewed"


def test_grok_leaves_a_login_grok_renewed_meanwhile_untouched(tmp_path, monkeypatch):
    document = {"user::client": {"key": "old", "refresh_token": "r1", "expires_at": "2027-01-15T12:01:00Z"}}
    store, path = grok_store(tmp_path, monkeypatch, document)

    def grok_renews_first(url, fields, headers, timeout=15.0):
        path.write_text(json.dumps({"user::client": {"key": "grok", "refresh_token": "grok-r"}}))
        return response({"access_token": "ours", "refresh_token": "ours-r"})

    usage = GrokProvider(store, getter=Recorder(), form_poster=grok_renews_first, now=lambda: NOW).fetch()
    assert usage.failure_kind == FailureKind.STORAGE
    assert "changed during refresh" in usage.error_message
    assert json.loads(path.read_text())["user::client"]["key"] == "grok"
