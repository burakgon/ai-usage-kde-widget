import json
import re
import stat
from datetime import datetime, timedelta, timezone

import pytest

from ai_usage_kde import cli
from ai_usage_kde.core import share
from ai_usage_kde.core.catalog import METRICS
from ai_usage_kde.core.model import (
    BillingUsage,
    FailureKind,
    ProviderStatus,
    ProviderUsage,
    ResetDetail,
    UsageResets,
    UsageWindow,
)
from ai_usage_kde.core.snapshot import build_snapshot

NOW = datetime(2027, 1, 15, 9, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
DATE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
READ_BOOT_TIME = share._boot_time

# The key sets the macOS app's own test checks, so both write one format.
ROOT_KEYS = {
    "schema", "generatedAt", "app", "refreshIntervalSeconds",
    "lastRefreshAt", "displayMode", "providers",
}
PROVIDER_KEYS = {
    "id", "name", "plan", "status", "fetchedAt", "error",
    "limits", "extraUsage", "creditBalance", "resets",
}
LIMIT_KEYS = {
    "id", "title", "usedPercent", "leftPercent", "resetsAt", "startsAt", "runsOutAt", "inMenuBar",
}
MAC_LIMIT_IDS = {
    "session", "weekly", "daily", "sonnet", "fable", "sparkSession", "sparkWeekly",
    "totalUsage", "autoUsage", "apiUsage", "credits", "chat", "completions",
    "claudePool", "claudePoolWeekly", "argonWeekly", "webSearches", "freeTrial",
}


def _window(kind, used, hours_left=4, length=5):
    reset = NOW + hours_left * HOUR
    return UsageWindow(kind.title(), kind, used, reset, starts_at=reset - length * HOUR)


def _claude(**changes):
    values = dict(
        provider_id="claude",
        display_name="Claude Code",
        icon="provider-claude.svg",
        plan="Max 20x",
        status=ProviderStatus.OK,
        error_message=None,
        windows=[
            _window("session", 34),
            _window("weekly", 64, hours_left=60, length=168),
            _window("fable", 22, hours_left=60, length=168),
        ],
        billing_usage=BillingUsage.bounded_spend(12.4, 50, "EUR"),
        last_updated=NOW - timedelta(seconds=2),
    )
    values.update(changes)
    return ProviderUsage(**values)


def _codex(**changes):
    values = dict(
        provider_id="codex",
        display_name="Codex",
        icon="provider-codex.svg",
        plan="Pro",
        status=ProviderStatus.OK,
        error_message=None,
        windows=[_window("spark", 12), _window("weekly", 41, hours_left=100, length=168)],
        billing_usage=BillingUsage.flex_credit_balance(820, 32.8),
        last_updated=NOW,
        resets=UsageResets(2, (), account="one"),
    )
    values.update(changes)
    return ProviderUsage(**values)


def _failed(provider_id, kind, message="Unavailable right now."):
    return ProviderUsage(
        provider_id=provider_id,
        display_name={"claude": "Claude Code", "codex": "Codex"}[provider_id],
        icon=f"provider-{provider_id}.svg",
        plan=None,
        status=ProviderStatus.ERROR,
        error_message=message,
        failure_kind=kind,
        retry_at=NOW + 10 * 60 * timedelta(seconds=1),
    )


def _snapshot(*usages, installed=("claude", "codex")):
    return build_snapshot(list(usages), installed_provider_ids=list(installed))


SETTINGS = share.ShareSettings(
    order=("claude", "codex"),
    panel={"claude": frozenset({"weekly", "fable"}), "codex": frozenset({"spark"})},
    mode="left",
    refresh_interval=300,
)


def _by_id(contents):
    return {provider["id"]: provider for provider in contents["providers"]}


@pytest.fixture(autouse=True)
def boot_time(monkeypatch):
    """When the computer last started: unknown unless a test sets it, so the
    tests agree on every system."""
    started = {"at": None}
    monkeypatch.setattr(share, "_boot_time", lambda: started["at"])
    return started


def test_every_window_metric_has_the_macos_limit_name():
    windows = set(METRICS) - {"extra_usage", "resets"}
    assert windows == set(share.LIMIT_IDS)
    assert set(share.LIMIT_IDS.values()) == MAC_LIMIT_IDS
    assert share.LIMIT_IDS["spark"] == "sparkSession"


def test_a_refresh_writes_the_macos_format():
    contents = share.document(SETTINGS, NOW, None, _snapshot(_claude(), _codex()))

    assert set(contents) == ROOT_KEYS
    assert contents["schema"] == 1
    assert contents["app"] == {"name": "AI Usage KDE", "version": cli.__version__}
    assert contents["generatedAt"] == contents["lastRefreshAt"] == "2027-01-15T09:00:00Z"
    assert contents["refreshIntervalSeconds"] == 300
    assert contents["displayMode"] == "left"
    assert [provider["id"] for provider in contents["providers"]] == ["claude", "codex"]
    for provider in contents["providers"]:
        assert set(provider) == PROVIDER_KEYS
        for limit in provider["limits"]:
            assert set(limit) == LIMIT_KEYS
            for name in ("resetsAt", "startsAt"):
                assert DATE.match(limit[name])

    claude, codex = contents["providers"]
    assert claude["name"] == "Claude Code" and claude["plan"] == "Max 20x"
    assert claude["status"] == "ok" and claude["error"] is None
    assert claude["fetchedAt"] == "2027-01-15T08:59:58Z"
    assert [limit["title"] for limit in claude["limits"]] == ["Session", "Weekly", "Fable"]
    assert [limit["inMenuBar"] for limit in claude["limits"]] == [False, True, True]
    session = claude["limits"][0]
    assert session["usedPercent"] == 34 and session["leftPercent"] == 66
    assert session["runsOutAt"] is None or DATE.match(session["runsOutAt"])
    assert claude["extraUsage"] == {"used": 12.4, "limit": 50.0, "currency": "EUR"}
    assert claude["creditBalance"] is None
    assert [limit["id"] for limit in codex["limits"]] == ["sparkSession", "weekly"]
    assert codex["limits"][0]["inMenuBar"] is True
    assert codex["creditBalance"] == {"remaining": 820, "usdValue": 32.8}
    assert codex["extraUsage"] is None
    assert codex["resets"] == {"available": 2, "expiresAt": []}


def test_settings_set_the_order_the_mode_and_which_tools_are_listed():
    settings = share.ShareSettings.from_arguments(
        "codex,unknown,claude", "claude:weekly+nonsense,bogus:weekly", "used", 900,
    )
    assert settings.order == ("codex", "claude")
    assert settings.panel == {"claude": frozenset({"weekly"})}
    assert settings.mode == "used" and settings.refresh_interval == 900
    assert share.ShareSettings.from_arguments(None, None, "remaining", None).mode == "left"

    untracked = share.ShareSettings(order=("codex",))
    contents = share.document(untracked, NOW, None, _snapshot(_claude(), _codex()))
    assert [provider["id"] for provider in contents["providers"]] == ["codex"]

    uninstalled = share.document(
        SETTINGS, NOW,
        share.document(SETTINGS, NOW, None, _snapshot(_claude(), _codex())),
        _snapshot(_codex(), installed=("codex",)),
    )
    assert [provider["id"] for provider in uninstalled["providers"]] == ["codex"]


def test_a_temporary_failure_keeps_the_last_reading_marked_stale():
    first = share.document(SETTINGS, NOW, None, _snapshot(_claude(), _codex()))
    later = NOW + 5 * 60 * timedelta(seconds=1)
    contents = share.document(
        SETTINGS, later, first, _snapshot(_failed("claude", FailureKind.TRANSIENT), _codex()),
    )

    claude = _by_id(contents)["claude"]
    assert claude["status"] == "stale"
    assert claude["limits"] == _by_id(first)["claude"]["limits"]
    assert claude["plan"] == "Max 20x"
    assert claude["fetchedAt"] == "2027-01-15T08:59:58Z"
    assert claude["error"] == {
        "kind": "temporary",
        "message": "Unavailable right now.",
        "retryAt": "2027-01-15T09:10:00Z",
    }

    still = share.document(
        SETTINGS, later, contents, _snapshot(_failed("claude", FailureKind.RATE_LIMITED), _codex()),
    )
    assert _by_id(still)["claude"]["status"] == "stale"
    assert _by_id(still)["claude"]["error"]["kind"] == "rateLimited"


def test_a_sign_in_failure_shows_no_reading():
    first = share.document(SETTINGS, NOW, None, _snapshot(_claude(), _codex()))
    contents = share.document(
        SETTINGS, NOW, first,
        _snapshot(_failed("claude", FailureKind.AUTHENTICATION, "Sign in to Claude Code again."), _codex()),
    )

    claude = _by_id(contents)["claude"]
    assert set(claude) == PROVIDER_KEYS
    assert claude["status"] == "error"
    assert claude["limits"] == [] and claude["plan"] is None and claude["fetchedAt"] is None
    assert claude["extraUsage"] is None and claude["resets"] is None
    assert claude["error"]["kind"] == "authentication"
    assert set(claude["error"]) == {"kind", "message", "retryAt"}


def test_a_tool_left_out_of_a_refresh_keeps_its_entry():
    first = share.document(SETTINGS, NOW, None, _snapshot(_claude(), _codex()))
    waiting = share.document(
        SETTINGS, NOW, first, _snapshot(_failed("claude", FailureKind.RATE_LIMITED), _codex()),
    )
    moved = share.ShareSettings(
        order=("codex", "claude"), panel={"claude": frozenset({"session"})}, mode="used",
    )
    # Claude is cooling down, so the widget leaves it out of --providers.
    contents = share.document(moved, NOW + HOUR / 2, waiting, _snapshot(_codex()))

    assert [provider["id"] for provider in contents["providers"]] == ["codex", "claude"]
    claude = _by_id(contents)["claude"]
    assert claude["status"] == "stale"
    assert claude["error"] == _by_id(waiting)["claude"]["error"]
    assert [limit["inMenuBar"] for limit in claude["limits"]] == [True, False, False]
    assert contents["displayMode"] == "used"


def test_banked_resets_carry_forward_as_the_widget_resolves_them():
    soon, later = NOW + 2 * HOUR, NOW + 48 * HOUR
    grants = ResetDetail("claude_grants", UsageResets(2, (soon, later)))
    first = share.document(SETTINGS, NOW, None, _snapshot(_claude(reset_detail=grants), _codex()))
    assert _by_id(first)["claude"]["resets"] == {
        "available": 2,
        "expiresAt": ["2027-01-15T11:00:00Z", "2027-01-17T09:00:00Z"],
    }

    # Plain refreshes read no grants; the last ones stay, minus the expired.
    second = share.document(SETTINGS, NOW + 3 * HOUR, first, _snapshot(_claude(), _codex()))
    assert _by_id(second)["claude"]["resets"] == {
        "available": 1,
        "expiresAt": ["2027-01-17T09:00:00Z"],
    }

    listed = ResetDetail("codex_list", UsageResets(2, (soon, later), account="one"))
    third = share.document(SETTINGS, NOW, None, _snapshot(_claude(), _codex(reset_detail=listed)))
    assert _by_id(third)["codex"]["resets"]["expiresAt"] == [
        "2027-01-15T11:00:00Z", "2027-01-17T09:00:00Z",
    ]
    fourth = share.document(SETTINGS, NOW, third, _snapshot(_claude(), _codex()))
    assert _by_id(fourth)["codex"]["resets"] == _by_id(third)["codex"]["resets"]

    # A different count means the list no longer describes these resets.
    fifth = share.document(
        SETTINGS, NOW, fourth, _snapshot(_claude(), _codex(resets=UsageResets(1, (), "one"))),
    )
    assert _by_id(fifth)["codex"]["resets"] == {"available": 1, "expiresAt": []}


def test_a_throttled_grants_read_keeps_the_banked_resets():
    soon, later = NOW + 2 * HOUR, NOW + 48 * HOUR
    grants = ResetDetail("claude_grants", UsageResets(2, (soon, later)))
    first = share.document(SETTINGS, NOW, None, _snapshot(_claude(reset_detail=grants), _codex()))
    throttled = ResetDetail("claude_grants_throttled", None)
    second = share.document(SETTINGS, NOW, first, _snapshot(_claude(reset_detail=throttled), _codex()))
    assert _by_id(second)["claude"]["resets"] == _by_id(first)["claude"]["resets"]


def test_billing_is_whole_or_null():
    unbounded = _claude(billing_usage=BillingUsage.unbounded_spend(3.5, "USD"))
    contents = share.document(SETTINGS, NOW, None, _snapshot(unbounded, _codex()))
    assert _by_id(contents)["claude"]["extraUsage"] == {"used": 3.5, "limit": None, "currency": "USD"}

    partial = _codex(billing_usage=BillingUsage(kind="flex_credit_balance", remaining_credits=4))
    contents = share.document(SETTINGS, NOW, None, _snapshot(_claude(), partial))
    assert _by_id(contents)["codex"]["creditBalance"] is None


def test_percentages_stay_as_reported_and_left_stays_in_range():
    over = _claude(windows=[_window("session", 120)])
    limit = _by_id(share.document(SETTINGS, NOW, None, _snapshot(over, _codex())))["claude"]["limits"][0]
    assert limit["usedPercent"] == 120 and limit["leftPercent"] == 0


def test_saving_again_applies_new_settings_without_a_new_reading(tmp_path):
    path = tmp_path / "ai-usage" / "usage.json"
    assert share.resave(SETTINGS, path) is False
    assert not path.exists()

    share.save(_snapshot(_claude(), _codex()), SETTINGS, path)
    before = share.read(path)
    changed = share.ShareSettings(
        order=("codex",), panel={"codex": frozenset({"weekly"})}, mode="used", refresh_interval=60,
    )
    assert share.resave(changed, path) is True
    after = share.read(path)

    assert after["lastRefreshAt"] == before["lastRefreshAt"]
    assert after["generatedAt"] >= before["generatedAt"]
    assert after["displayMode"] == "used" and after["refreshIntervalSeconds"] == 60
    assert [provider["id"] for provider in after["providers"]] == ["codex"]
    assert [limit["inMenuBar"] for limit in after["providers"][0]["limits"]] == [False, True]


def test_a_file_from_before_the_computer_started_carries_nothing(tmp_path, boot_time):
    path = tmp_path / "ai-usage" / "usage.json"
    written = datetime.now(timezone.utc).replace(microsecond=0) - 2 * HOUR
    earlier = share.document(SETTINGS, written, None, _snapshot(_claude(), _codex()))
    rate_limited = _snapshot(_failed("claude", FailureKind.RATE_LIMITED), _codex())

    boot_time["at"] = written - HOUR
    share.write(earlier, path)
    share.save(rate_limited, SETTINGS, path)
    assert _by_id(share.read(path))["claude"]["status"] == "stale"

    boot_time["at"] = written + HOUR
    share.write(earlier, path)
    assert share.resave(SETTINGS, path) is False
    assert share.read(path)["generatedAt"] == earlier["generatedAt"]
    share.save(rate_limited, SETTINGS, path)
    claude = _by_id(share.read(path))["claude"]
    assert claude["status"] == "error" and claude["limits"] == []
    assert claude["error"]["kind"] == "rateLimited"


def test_the_boot_time_comes_from_linux(tmp_path):
    stat = tmp_path / "stat"
    stat.write_text("cpu  10 0 5 900\nbtime 1796000000\nprocesses 42\n")
    assert READ_BOOT_TIME(stat) == datetime.fromtimestamp(1796000000, timezone.utc)
    assert READ_BOOT_TIME(tmp_path / "missing") is None
    stat.write_text("cpu  10 0 5 900\n")
    assert READ_BOOT_TIME(stat) is None


def test_the_file_is_private_and_replaced_whole(tmp_path):
    path = tmp_path / "state" / "ai-usage" / "usage.json"
    share.write({"schema": 1, "providers": []}, path)
    share.write({"schema": 1, "providers": [], "generatedAt": "x"}, path)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [entry.name for entry in path.parent.iterdir()] == ["usage.json"]
    assert json.loads(path.read_text())["generatedAt"] == "x"
    assert path.read_text().endswith("\n")

    assert share.remove(path) is True
    assert share.remove(path) is False
    path.write_text("{not json")
    assert share.read(path) is None
    path.write_text(json.dumps({"schema": 2, "providers": []}))
    assert share.read(path) is None


def test_the_path_is_under_the_home_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "elsewhere"))
    assert share.share_path(tmp_path) == tmp_path / ".local" / "state" / "ai-usage" / "usage.json"


@pytest.fixture
def shared_file(tmp_path, monkeypatch):
    path = tmp_path / "ai-usage" / "usage.json"
    monkeypatch.setattr(share, "share_path", lambda home=None: path)
    return path


def test_share_only_reads_no_login_and_makes_no_request(shared_file, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("--share-only must not refresh")

    monkeypatch.setattr(cli, "collect_snapshot", refuse)
    assert cli.main(["--share-only", "--share-order=claude"]) == 0
    assert not shared_file.exists()

    share.save(_snapshot(_claude(), _codex()), SETTINGS, shared_file)
    assert cli.main(["--share-only", "--share-order=codex", "--share-mode=used"]) == 0
    contents = share.read(shared_file)
    assert [provider["id"] for provider in contents["providers"]] == ["codex"]
    assert contents["displayMode"] == "used"


def test_a_refresh_with_share_saves_and_prints_the_same_reading(shared_file, monkeypatch, capsys):
    payload = _snapshot(_claude(), _codex())
    monkeypatch.setattr(cli, "collect_snapshot", lambda **kwargs: payload)

    assert cli.main([
        "--json", "--providers=claude,codex", "--share",
        "--share-order=claude,codex", "--share-panel=claude:weekly", "--share-mode=remaining",
        "--share-interval=300",
    ]) == 0
    assert json.loads(capsys.readouterr().out) == payload
    contents = share.read(shared_file)
    assert [provider["id"] for provider in contents["providers"]] == ["claude", "codex"]
    assert _by_id(contents)["claude"]["limits"][1]["inMenuBar"] is True


def test_a_failed_save_never_changes_the_printed_reading(shared_file, monkeypatch, capsys):
    payload = _snapshot(_claude(), _codex())
    monkeypatch.setattr(cli, "collect_snapshot", lambda **kwargs: payload)

    def broken(*args, **kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(share, "save", broken)
    assert cli.main(["--json", "--providers=claude,codex", "--share", "--share-order=claude"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == payload
    assert "Couldn't save the shared reading" in output.err

    without = capsys.readouterr()
    monkeypatch.setattr(cli, "collect_snapshot", lambda **kwargs: payload)
    assert cli.main(["--json", "--providers=claude,codex"]) == 0
    assert json.loads(capsys.readouterr().out) == payload and without.err == ""


def test_share_remove_deletes_the_file(shared_file):
    share.write({"schema": 1, "providers": []}, shared_file)
    assert cli.main(["--share-remove"]) == 0
    assert not shared_file.exists()
    assert cli.main(["--share-remove"]) == 0
