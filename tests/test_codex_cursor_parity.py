import json
import os
import sqlite3
from datetime import timedelta

import pytest

from conftest import fixture
from ai_usage_kde.core.auth import CodexAuthStore, SecretToolStore
from ai_usage_kde.core.model import ProviderStatus
from ai_usage_kde.providers.codex import (
    RESET_CREDITS_URL,
    USAGE_URL,
    CodexProvider,
    _plan_label,
)
from ai_usage_kde.providers.cursor import (
    ACCESS_KEY,
    MEMBERSHIP_KEY,
    REFRESH_KEY,
    REFRESH_URL,
    SEALED_MESSAGE,
    CursorAuthStore,
    CursorCredentials,
    CursorProvider,
    SealedEditorLogin,
    on_demand_usage,
)
from helpers import NOW, Recorder, environment, jwt, response


# MARK: - Codex


def codex(getter, **options):
    store = CodexAuthStore(environment(), secret_store=SecretToolStore(executable=""), now=lambda: NOW)
    credentials = store.load_file(fixture("codex_auth.json"))
    credentials.last_refresh = None
    return CodexProvider(creds=credentials, auth_store=store, getter=getter, now=lambda: NOW, **options)


def codex_body(**extra):
    body = json.loads(fixture("codex_usage.json").read_text())
    body.update(extra)
    return body


@pytest.mark.parametrize("raw,expected", [
    ("prolite", "Pro 100"),
    ("pro", "Pro 200"),
    ("promax", "Pro 500"),
    ("self_serve_business_prolite", "Business Premium"),
    ("plus", "Plus"),
    ("team_enterprise", "Team Enterprise"),
])
def test_codex_uses_openais_published_plan_names(raw, expected):
    assert _plan_label(raw) == expected


def test_codex_hides_credits_on_accounts_without_them():
    usage = codex(Recorder(response(codex_body(credits={"has_credits": False, "balance": 0})))).fetch()
    assert usage.billing_usage is None
    assert "credits" not in usage.available_metrics

    header_only = codex(Recorder(response(
        codex_body(credits=None),
        headers={"x-codex-credits-has-credits": "false", "x-codex-credits-balance": "12"},
    ))).fetch()
    assert header_only.billing_usage is None

    from_header = codex(Recorder(response(
        codex_body(credits=None),
        headers={"x-codex-credits-balance": "12.9"},
    ))).fetch()
    assert from_header.billing_usage.remaining_credits == 12


def test_codex_windows_start_from_their_reported_length():
    usage = codex(Recorder(response(codex_body()))).fetch()
    session = next(window for window in usage.windows if window.kind == "session")
    assert session.starts_at == session.resets_at - timedelta(seconds=18_000)


def test_codex_counts_banked_resets_on_every_read_without_the_list():
    getter = Recorder(response(codex_body(rate_limit_reset_credits={"available_count": 3})))
    usage = codex(getter).fetch()
    assert getter.urls == [USAGE_URL]
    assert usage.resets.available_count == 3
    assert usage.resets.expirations == ()
    assert usage.reset_detail is None
    assert "resets" in usage.available_metrics


def test_codex_reads_the_reset_list_when_asked_and_resets_exist():
    soon = NOW + timedelta(days=1)
    later = NOW + timedelta(days=10)
    getter = Recorder(
        response(codex_body(rate_limit_reset_credits={"available_count": 2})),
        response({
            "available_count": 2,
            "credits": [
                {"status": "available", "expires_at": later.isoformat()},
                {"status": "redeemed", "expires_at": (NOW + timedelta(hours=1)).isoformat()},
                {"expires_at": soon.isoformat()},
            ],
        }),
    )
    usage = codex(getter, read_reset_list=True).fetch()
    assert getter.urls == [USAGE_URL, RESET_CREDITS_URL]
    headers = getter.calls[1][2]["headers"]
    assert headers["OpenAI-Beta"] == "codex-1"
    assert headers["originator"] == "Codex Desktop"
    assert headers["ChatGPT-Account-Id"]
    assert usage.resets.expirations == (soon, later)
    assert usage.reset_detail.source == "codex_list"
    assert usage.reset_detail.resets.available_count == 2
    # The account is told apart by a one-way tag, never by its ID.
    account_id = json.loads(fixture("codex_auth.json").read_text())["tokens"]["account_id"]
    assert usage.resets.account and account_id not in usage.resets.account


def test_codex_list_that_disagrees_with_the_count_supplies_no_expirations():
    getter = Recorder(
        response(codex_body(rate_limit_reset_credits={"available_count": 1})),
        response({"available_count": 2, "credits": [
            {"status": "available", "expires_at": (NOW + timedelta(days=3)).isoformat()},
        ]}),
    )
    usage = codex(getter, read_reset_list=True).fetch()
    assert usage.resets.available_count == 1
    assert usage.resets.expirations == ()
    assert usage.reset_detail.resets.available_count == 2


def test_codex_never_reads_the_list_when_nothing_is_banked():
    getter = Recorder(response(codex_body(rate_limit_reset_credits={"available_count": 0})))
    usage = codex(getter, read_reset_list=True).fetch()
    assert getter.urls == [USAGE_URL]
    assert usage.resets.available_count == 0
    assert usage.reset_detail is None


def test_codex_failed_list_read_is_reported_as_read_without_a_list():
    getter = Recorder(
        response(codex_body(rate_limit_reset_credits={"available_count": 2})),
        response({}, status=500),
    )
    usage = codex(getter, read_reset_list=True).fetch()
    assert usage.status == ProviderStatus.OK
    assert usage.reset_detail is not None and usage.reset_detail.resets is None
    assert usage.resets.available_count == 2


# MARK: - Cursor


def state_database(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
        connection.executemany("INSERT INTO ItemTable (key, value) VALUES (?, ?)", values.items())


def cursor_store(tmp_path, monkeypatch, *, editor=None, cli=None):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config = tmp_path / "config"
    if editor is not None:
        state_database(config / "Cursor/User/globalStorage/state.vscdb", editor)
    if cli is not None:
        path = config / "cursor/auth.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cli))
    return CursorAuthStore(
        environment({"XDG_CONFIG_HOME": str(config), "XDG_CACHE_HOME": str(tmp_path / "cache")}),
        secret_store=SecretToolStore(executable=""),
        now=lambda: NOW,
    )


SEALED = "cursor-safe-storage:v1:AbCdEf=="
FRESH = jwt({"sub": "user-1", "exp": int((NOW + timedelta(hours=2)).timestamp())})
EXPIRED = jwt({"sub": "user-1", "exp": int((NOW - timedelta(hours=2)).timestamp())})


def cursor_usage():
    return response({
        "enabled": True,
        "billingCycleStart": "2027-01-01T00:00:00Z",
        "billingCycleEnd": "2027-02-01T00:00:00Z",
        "planUsage": {"totalPercentUsed": 40},
    })


def test_sealed_editor_login_without_cli_login_asks_for_agent_login(tmp_path, monkeypatch):
    store = cursor_store(tmp_path, monkeypatch, editor={ACCESS_KEY: SEALED, REFRESH_KEY: SEALED})
    assert isinstance(store.load(), SealedEditorLogin)
    poster = Recorder()
    usage = CursorProvider(auth_store=store, poster=poster, now=lambda: NOW).fetch()
    assert usage.status == ProviderStatus.UNAUTHENTICATED
    assert usage.error_message == SEALED_MESSAGE
    # A sealed value is never sent anywhere.
    assert poster.calls == []


def test_one_sealed_value_seals_the_whole_editor_login(tmp_path, monkeypatch):
    store = cursor_store(
        tmp_path,
        monkeypatch,
        editor={ACCESS_KEY: FRESH, REFRESH_KEY: SEALED},
        cli={"accessToken": EXPIRED, "refreshToken": "cli-refresh"},
    )
    credentials = store.load()
    assert isinstance(credentials, CursorCredentials)
    assert credentials.source.kind == "cli"


def test_cli_login_is_renewed_in_a_private_cache_and_never_written_back(tmp_path, monkeypatch):
    cli = {"accessToken": EXPIRED, "refreshToken": "cli-refresh", "other": "kept"}
    store = cursor_store(tmp_path, monkeypatch, editor={ACCESS_KEY: SEALED}, cli=cli)
    renewed = jwt({"sub": "user-1", "exp": int((NOW + timedelta(hours=6)).timestamp())})
    poster = Recorder(
        response({"access_token": renewed}),
        cursor_usage(),
        response({"planInfo": {"planName": "Pro"}}),
    )
    usage = CursorProvider(auth_store=store, poster=poster, now=lambda: NOW).fetch()
    assert usage.status == ProviderStatus.OK
    assert poster.urls[0] == REFRESH_URL
    assert json.loads((tmp_path / "config/cursor/auth.json").read_text()) == cli
    cache = tmp_path / "cache/ai-usage-kde/cursor-cli-auth.json"
    assert os.stat(cache).st_mode & 0o777 == 0o600
    assert "cli-refresh" not in cache.read_text()

    # The next refresh reuses the renewed token instead of renewing again.
    poster = Recorder(cursor_usage(), response({"planInfo": {"planName": "Pro"}}))
    CursorProvider(auth_store=store, poster=poster, now=lambda: NOW).fetch()
    assert REFRESH_URL not in poster.urls
    assert poster.calls[0][1][1]["Authorization"] == f"Bearer {renewed}"


def test_expired_cli_session_names_agent_login(tmp_path, monkeypatch):
    store = cursor_store(tmp_path, monkeypatch, cli={"accessToken": EXPIRED, "refreshToken": "r"})
    usage = CursorProvider(
        auth_store=store,
        poster=Recorder(response({"shouldLogout": True, "access_token": ""})),
        now=lambda: NOW,
    ).fetch()
    assert usage.status == ProviderStatus.UNAUTHENTICATED
    assert "agent login" in usage.error_message


def test_readable_editor_login_is_still_preferred_and_renewed_in_place(tmp_path, monkeypatch):
    store = cursor_store(
        tmp_path,
        monkeypatch,
        editor={ACCESS_KEY: EXPIRED, REFRESH_KEY: "editor-refresh", MEMBERSHIP_KEY: "pro"},
        cli={"accessToken": FRESH, "refreshToken": "cli-refresh"},
    )
    renewed = jwt({"sub": "user-1", "exp": int((NOW + timedelta(hours=6)).timestamp())})
    poster = Recorder(response({"access_token": renewed}), cursor_usage(), response({}))
    usage = CursorProvider(auth_store=store, poster=poster, now=lambda: NOW).fetch()
    assert usage.status == ProviderStatus.OK
    with sqlite3.connect(tmp_path / "config/Cursor/User/globalStorage/state.vscdb") as connection:
        stored = connection.execute(
            "SELECT value FROM ItemTable WHERE key = ?", (ACCESS_KEY,)
        ).fetchone()[0]
    assert stored == renewed


def test_cursor_windows_start_with_the_billing_cycle(tmp_path, monkeypatch):
    usage = CursorProvider.map(cursor_usage(), None, NOW)
    assert usage.windows[0].starts_at.isoformat() == "2027-01-01T00:00:00+00:00"


def test_cursor_on_demand_spend_is_personal_only():
    personal = on_demand_usage({"individualLimit": 5000, "individualUsed": 1250})
    assert (personal.kind, personal.used_amount, personal.limit_amount) == ("bounded_spend", 12.5, 50.0)
    from_remaining = on_demand_usage({"individualLimit": 2000, "individualRemaining": 500})
    assert from_remaining.used_amount == 15.0
    assert on_demand_usage({"limitType": "team", "totalSpend": 999}) is None
    assert on_demand_usage({"pooledLimit": 10000, "totalSpend": 10}) is None
    unlimited = on_demand_usage({"totalSpend": 725})
    assert (unlimited.kind, unlimited.used_amount) == ("unbounded_spend", 7.25)
    assert on_demand_usage({"individualLimit": 0, "totalSpend": 0}) is None

    mapped = CursorProvider.map(
        response({
            "planUsage": {"totalPercentUsed": 10},
            "spendLimitUsage": {"individualLimit": 1000, "individualUsed": 100},
        }),
        None,
        NOW,
    )
    assert mapped.billing_usage.kind == "bounded_spend"
    assert "extra_usage" in mapped.available_metrics
