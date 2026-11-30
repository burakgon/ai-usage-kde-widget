import json
import os
from datetime import timedelta

import pytest

from ai_usage_kde.core.model import FailureKind, ProviderStatus
from ai_usage_kde.providers.commandcode import CommandCodeAuthStore, CommandCodeProvider
from ai_usage_kde.providers.kiro import (
    API_KEY_MESSAGE,
    KiroAuthStore,
    KiroProvider,
)
from ai_usage_kde.providers.tokenharbor import (
    USAGE_URL as TOKEN_HARBOR_URL,
    TokenHarborAuthStore,
    TokenHarborProvider,
)
from ai_usage_kde.providers.zai import (
    CHINA_BASE,
    INTERNATIONAL_BASE,
    QUOTA_PATH,
    ZAIAuthStore,
    ZAIProvider,
)
from helpers import NOW, Recorder, environment, response


# MARK: - Kiro


def kiro_cache(tmp_path, record, registration=None, name="kiro-auth-token.json"):
    cache = tmp_path / ".aws/sso/cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / name).write_text(json.dumps(record))
    if registration is not None:
        (cache / "hash123.json").write_text(json.dumps(registration))
    return cache


def kiro_store(cache, values=None):
    return KiroAuthStore(environment(values), now=lambda: NOW, cache_directory=cache)


KIRO_USAGE = {
    "nextDateReset": "2027-02-01T00:00:00Z",
    "subscriptionInfo": {"subscriptionTitle": "KIRO PRO+", "type": "Q_DEVELOPER_STANDALONE_PRO"},
    "overageConfiguration": {"overageStatus": "ENABLED"},
    "usageBreakdownList": [
        {
            "resourceType": "CREDIT",
            "currentUsageWithPrecision": 250.5,
            "usageLimitWithPrecision": 1000,
            "overageCharges": 4.2,
            "currency": "USD",
            "overageCap": 100,
            "overageRate": 0.04,
            "freeTrialInfo": {
                "freeTrialStatus": "ACTIVE",
                "currentUsage": 50,
                "usageLimit": 500,
                "freeTrialExpiry": "2027-01-20T00:00:00Z",
            },
        },
        {"resourceType": "CREDIT", "currentUsage": 1, "usageLimit": 2},
        {"resourceType": "AGENTIC_REQUEST", "currentUsage": 5, "usageLimit": 50},
    ],
}


def test_kiro_maps_credits_trial_overage_and_plan():
    usage = KiroProvider.map(response(KIRO_USAGE), NOW)
    assert usage.plan == "Pro+"
    assert [(window.kind, window.used_percent) for window in usage.windows] == [
        ("credits", 25.05),
        ("free_trial", 10.0),
    ]
    credits = usage.windows[0]
    assert credits.starts_at.isoformat() == "2027-01-01T00:00:00+00:00"
    assert usage.billing_usage.kind == "bounded_spend"
    assert usage.billing_usage.used_amount == 4.2
    assert usage.billing_usage.limit_amount == pytest.approx(4.0)


def test_kiro_plan_and_overage_are_never_invented():
    body = dict(KIRO_USAGE, subscriptionInfo={"type": "Q_DEVELOPER_STANDALONE_STUDENT"})
    body["usageBreakdownList"] = [{"resourceType": "CREDIT", "usageLimit": 10, "overageCharges": 3}]
    usage = KiroProvider.map(response(body), NOW)
    assert usage.plan is None
    assert usage.billing_usage.kind == "unbounded_spend"
    titled = KiroProvider.map(response(dict(body, subscriptionInfo={"subscriptionTitle": "Kiro Power"})), NOW)
    assert titled.plan == "Power"


def test_kiro_reads_only_its_own_client_registration(tmp_path):
    cache = kiro_cache(
        tmp_path,
        {"accessToken": "a", "refreshToken": "r", "clientIdHash": "hash123", "region": "eu-west-1"},
        {"clientId": "kiro-client", "clientSecret": "kiro-secret"},
    )
    (cache / "other-tool.json").write_text(json.dumps({"clientId": "x", "clientSecret": "y"}))
    credentials = kiro_store(cache).load()
    assert (credentials.client_id, credentials.client_secret) == ("kiro-client", "kiro-secret")
    assert KiroAuthStore.region(credentials) == "eu-west-1"

    traversal = kiro_cache(tmp_path / "t", {"accessToken": "a", "clientIdHash": "../hash123"})
    assert kiro_store(traversal).load().client_id is None
    odd_region = kiro_cache(tmp_path / "r", {"accessToken": "a", "region": "evil.example.com/x"})
    assert KiroAuthStore.region(kiro_store(odd_region).load()) == "us-east-1"


def test_kiro_falls_back_to_the_cli_token_then_the_api_key(tmp_path):
    cache = kiro_cache(tmp_path, {"accessToken": "cli"}, name="kiro-auth-token-cli.json")
    assert kiro_store(cache).load().access_token == "cli"
    empty = tmp_path / "empty"
    empty.mkdir()
    credentials = kiro_store(empty, {"KIRO_API_KEY": "key-123"}).load()
    assert credentials.access_token == "key-123" and credentials.is_api_key
    assert kiro_store(empty).load() is None


def test_kiro_refresh_writes_back_and_keeps_unknown_fields(tmp_path):
    record = {
        "accessToken": "old",
        "refreshToken": "r1",
        "expiresAt": (NOW - timedelta(minutes=1)).isoformat(),
        "clientIdHash": "hash123",
        "region": "us-east-1",
        "provider": "BuilderId",
        "custom": {"kept": True},
    }
    cache = kiro_cache(tmp_path, record, {"clientId": "cid", "clientSecret": "cs"})
    poster = Recorder(response({"accessToken": "new", "refreshToken": "r2", "expiresIn": 3600}))
    getter = Recorder(response(KIRO_USAGE))
    usage = KiroProvider(kiro_store(cache), getter=getter, json_poster=poster, now=lambda: NOW).fetch()
    assert usage.status == ProviderStatus.OK
    url, args, _ = poster.calls[0]
    assert url == "https://oidc.us-east-1.amazonaws.com/token"
    assert args[0] == {"grantType": "refresh_token", "clientId": "cid", "clientSecret": "cs", "refreshToken": "r1"}
    saved = json.loads((cache / "kiro-auth-token.json").read_text())
    assert saved["accessToken"] == "new" and saved["refreshToken"] == "r2"
    assert saved["custom"] == {"kept": True} and saved["provider"] == "BuilderId"
    assert saved["expiresAt"].endswith("Z")
    assert os.stat(cache / "kiro-auth-token.json").st_mode & 0o777 == 0o600
    assert getter.urls[0].startswith("https://q.us-east-1.amazonaws.com/getUsageLimits?origin=AI_EDITOR")
    assert getter.calls[0][1][0]["Authorization"] == "Bearer new"


def test_kiro_refresh_gives_up_when_kiro_rotated_first(tmp_path):
    record = {"accessToken": "old", "refreshToken": "r1", "clientIdHash": "hash123"}
    cache = kiro_cache(tmp_path, record, {"clientId": "cid", "clientSecret": "cs"})
    path = cache / "kiro-auth-token.json"

    def kiro_wins(*args, **kwargs):
        path.write_text(json.dumps(dict(record, accessToken="kiro", refreshToken="kiro-r")))
        return response({"accessToken": "ours", "refreshToken": "ours-r", "expiresIn": 60})

    usage = KiroProvider(kiro_store(cache), getter=Recorder(), json_poster=kiro_wins, now=lambda: NOW).fetch()
    assert usage.failure_kind == FailureKind.STORAGE
    assert json.loads(path.read_text())["accessToken"] == "kiro"


def test_kiro_rejections_are_reported_by_source(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    rejected = KiroProvider(
        kiro_store(empty, {"KIRO_API_KEY": "bad"}),
        getter=Recorder(response({}, 403)),
        now=lambda: NOW,
    ).fetch()
    assert rejected.error_message == API_KEY_MESSAGE

    cache = kiro_cache(tmp_path, {"accessToken": "a", "refreshToken": "r", "clientIdHash": "hash123",
                                  "expiresAt": (NOW + timedelta(hours=1)).isoformat()},
                       {"clientId": "cid", "clientSecret": "cs"})
    down = KiroProvider(
        kiro_store(cache),
        getter=Recorder(response({}, 401)),
        json_poster=Recorder(response({}, 502)),
        now=lambda: NOW,
    ).fetch()
    assert down.failure_kind == FailureKind.TRANSIENT
    expired = KiroProvider(
        kiro_store(cache),
        getter=Recorder(response({}, 401)),
        json_poster=Recorder(response({}, 400)),
        now=lambda: NOW,
    ).fetch()
    assert expired.status == ProviderStatus.UNAUTHENTICATED


# MARK: - Z.ai


def zai_store(tmp_path, monkeypatch, values=None):
    monkeypatch.setenv("HOME", str(tmp_path))
    return ZAIAuthStore(environment({"XDG_DATA_HOME": str(tmp_path / "data"), **(values or {})}))


def test_zai_reuses_a_key_another_tool_holds(tmp_path, monkeypatch):
    store = zai_store(tmp_path, monkeypatch)
    assert store.load_credential() is None

    opencode = tmp_path / "data/opencode/auth.json"
    opencode.parent.mkdir(parents=True)
    opencode.write_text(json.dumps({"zhipuai-coding-plan": {"type": "api", "key": "zhipu-key"}}))
    assert store.load_credential().base_url == CHINA_BASE

    settings = tmp_path / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "https://api.z.ai/api/anthropic",
        "ANTHROPIC_AUTH_TOKEN": "claude-zai-key",
    }}))
    credential = store.load_credential()
    assert (credential.api_key, credential.base_url) == ("claude-zai-key", INTERNATIONAL_BASE)

    environment_key = zai_store(tmp_path, monkeypatch, {"ZAI_API_KEY": "env-key"}).load_credential()
    assert environment_key.api_key == "env-key"


def test_zai_ignores_claude_settings_pointed_elsewhere(tmp_path, monkeypatch):
    settings = tmp_path / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "https://evil.example/z.ai",
        "ANTHROPIC_AUTH_TOKEN": "not-zai",
    }}))
    assert zai_store(tmp_path, monkeypatch).load_credential() is None


ZAI_QUOTA = {
    "success": True,
    "data": {
        "level": "pro",
        "limits": [
            {"type": "TIME_LIMIT", "currentValue": 30, "usage": 1000, "nextResetTime": 1_800_000_000_000},
            {"type": "TOKENS_LIMIT", "unit": 6, "number": 1, "percentage": 41, "nextResetTime": 1_800_000_000_000},
            {"name": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 12, "nextResetTime": 1_799_000_000_000},
            {"type": "TOKENS_LIMIT", "unit": 5, "number": 1, "percentage": 99},
        ],
    },
}


def test_zai_maps_session_weekly_and_web_searches(tmp_path, monkeypatch):
    store = zai_store(tmp_path, monkeypatch, {"ZAI_API_KEY": "key"})
    getter = Recorder(response(ZAI_QUOTA))
    usage = ZAIProvider(store, getter=getter, now=lambda: NOW).fetch()
    assert getter.urls == [INTERNATIONAL_BASE + QUOTA_PATH]
    assert usage.plan == "Pro"
    assert [(window.kind, window.used_percent) for window in usage.windows] == [
        ("session", 12),
        ("weekly", 41),
        ("web_searches", 3),
    ]
    session = usage.windows[0]
    assert session.starts_at == session.resets_at - timedelta(hours=5)


def test_zai_explains_keys_without_a_coding_plan():
    usage = ZAIProvider.map(response({"success": False, "msg": "No Coding Plan subscription", "code": 500}), NOW)
    assert usage.error_message == "No active GLM Coding Plan on this Z.ai key."
    rejected = ZAIProvider.map(response({"success": False, "code": 401}), NOW)
    assert rejected.status == ProviderStatus.UNAUTHENTICATED


# MARK: - Command Code


def test_command_code_reads_windows_for_the_users_organization(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    auth = tmp_path / ".commandcode/auth.json"
    auth.parent.mkdir()
    auth.write_text(json.dumps({"apiKey": "user_abc", "userName": "me", "other": {}}))
    reset = int((NOW + timedelta(hours=2)).timestamp() * 1000)
    getter = Recorder(
        response({"user": {"id": "u1"}, "org": {"id": "org 7"}}),
        response({
            "credits": {"monthlyCredits": 9, "planId": "max"},
            "windowLimits": {
                "limited": True,
                "fiveHour": {"used": 3, "cap": 4, "resetAt": reset},
                "weekly": {"used": 10, "cap": 40, "resetAt": "2027-01-20T00:00:00Z"},
            },
        }),
    )
    usage = CommandCodeProvider(CommandCodeAuthStore(environment()), getter=getter, now=lambda: NOW).fetch()
    assert usage.status == ProviderStatus.OK
    assert usage.plan == "Max"
    assert [(window.kind, window.used_percent) for window in usage.windows] == [("session", 75), ("weekly", 25)]
    assert getter.urls == [
        "https://api.commandcode.ai/alpha/whoami?limits=1",
        "https://api.commandcode.ai/alpha/billing/credits?orgId=org+7",
    ]
    assert getter.calls[0][1][0]["Authorization"] == "Bearer user_abc"
    session = usage.windows[0]
    assert session.resets_at == NOW + timedelta(hours=2)
    assert session.starts_at == NOW - timedelta(hours=3)


def test_command_code_environment_key_and_rejections(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    store = CommandCodeAuthStore(environment({"COMMAND_CODE_API_KEY": "env-key"}))
    assert store.load_api_key() == "env-key"
    rejected = CommandCodeProvider(store, getter=Recorder(response({}, 401)), now=lambda: NOW).fetch()
    assert rejected.status == ProviderStatus.UNAUTHENTICATED
    assert "cmd login" in rejected.error_message
    missing = CommandCodeProvider(CommandCodeAuthStore(environment()), getter=Recorder()).fetch()
    assert missing.status == ProviderStatus.UNAUTHENTICATED


# MARK: - Token Harbor


def test_token_harbor_key_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    store = TokenHarborAuthStore(environment())
    assert store.load_credential() is None
    settings = tmp_path / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "https://tokenharbor.ai",
        "ANTHROPIC_AUTH_TOKEN": "thk_live_claude",
    }}))
    assert store.load_credential().api_key == "thk_live_claude"
    config = tmp_path / ".tokenharbor/config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"key": "thk_live_cli", "connected": {}}))
    assert store.load_credential().api_key == "thk_live_cli"
    assert TokenHarborAuthStore(
        environment({"TOKENHARBOR_API_KEY": "thk_env"})
    ).load_credential().api_key == "thk_env"


def test_token_harbor_weekly_allowance_on_a_pass_and_without_one(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    store = TokenHarborAuthStore(environment({"TOKENHARBOR_API_KEY": "thk"}))
    body = {
        "plan_name": "Agent Pass",
        "on_plan": True,
        "plan_used_pct": 64,
        "used_pct": 3,
        "period_started_at": "2027-01-12T00:00:00Z",
        "reset_at": "2027-01-19T00:00:00Z",
    }
    getter = Recorder(response(body))
    usage = TokenHarborProvider(store, getter=getter, now=lambda: NOW).fetch()
    assert getter.urls == [TOKEN_HARBOR_URL]
    assert usage.plan == "Agent Pass"
    window = usage.windows[0]
    assert (window.kind, window.used_percent) == ("weekly", 64)
    assert window.starts_at.isoformat() == "2027-01-12T00:00:00+00:00"

    free = TokenHarborProvider.map(response(dict(body, on_plan=False, plan_name=None)), NOW)
    assert free.plan == "Pay as you go" and free.windows[0].used_percent == 3
    exhausted = TokenHarborProvider.map(response({"on_plan": False, "exhausted": True}), NOW)
    assert exhausted.windows[0].used_percent == 100


def test_token_harbor_explains_email_verification(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    store = TokenHarborAuthStore(environment({"TOKENHARBOR_API_KEY": "thk"}))
    unverified = TokenHarborProvider(
        store,
        getter=Recorder(response({"error": "email_verification_required"}, 403)),
    ).fetch()
    assert "Verify" in unverified.error_message
    rejected = TokenHarborProvider(store, getter=Recorder(response({"error": "unauthorized"}, 401))).fetch()
    assert rejected.status == ProviderStatus.UNAUTHENTICATED
