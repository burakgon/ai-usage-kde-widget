from datetime import datetime, timedelta, timezone

from ai_usage_kde.core.model import (
    ProviderStatus,
    ProviderUsage,
    UsageResets,
    UsageWindow,
)
from ai_usage_kde.core.parsing import month_start, retry_datetime
from ai_usage_kde.core.snapshot import provider_dict
from helpers import NOW


def session(used, started_hours_ago, length_hours=5):
    start = NOW - timedelta(hours=started_hours_ago)
    return UsageWindow(
        "Session",
        "session",
        used,
        start + timedelta(hours=length_hours),
        start,
    )


def test_session_on_pace_to_run_out_reports_when():
    # 60% used two hours into a five-hour session: 40% more at the same pace
    # takes another 1h20m, before the reset three hours away.
    assert session(60, 2).projected_exhaustion(NOW) == NOW + timedelta(minutes=80)


def test_no_forecast_when_the_reset_comes_first_or_the_pace_is_unknown():
    assert session(20, 2).projected_exhaustion(NOW) is None
    assert session(0, 2).projected_exhaustion(NOW) is None
    assert session(100, 2).projected_exhaustion(NOW) is None
    # Less than a tenth of the window has passed.
    assert session(30, 0.25).projected_exhaustion(NOW) is None
    # The reading predates the window or follows its reset.
    assert session(60, -1).projected_exhaustion(NOW) is None
    assert session(60, 6).projected_exhaustion(NOW) is None
    unknown_start = UsageWindow("Session", "session", 60, NOW + timedelta(hours=1))
    assert unknown_start.projected_exhaustion(NOW) is None


def test_windows_of_a_day_or_longer_have_no_forecast():
    weekly = session(90, 24, length_hours=7 * 24)
    assert weekly.projected_exhaustion(NOW) is None
    day = session(90, 2, length_hours=24)
    assert day.projected_exhaustion(NOW) is None


def test_usage_resets_keep_known_expirations_soonest_first():
    later = NOW + timedelta(days=3)
    sooner = NOW + timedelta(hours=5)
    resets = UsageResets(2, (later, sooner, NOW + timedelta(days=9)))
    assert resets.expirations == (sooner, later)
    assert resets.next_expiration == sooner
    assert UsageResets(-3).available_count == 0

    active = resets.active(NOW + timedelta(hours=6))
    assert active.available_count == 1
    assert active.expirations == (later,)


def test_retry_after_is_honored_for_at_most_an_hour():
    assert retry_datetime("120", NOW) == NOW + timedelta(seconds=120)
    assert retry_datetime("999999", NOW) == NOW + timedelta(hours=1)
    assert retry_datetime("-5", NOW) == NOW
    assert retry_datetime(None, NOW) == NOW + timedelta(minutes=5)
    assert retry_datetime("soon", NOW) == NOW + timedelta(minutes=5)
    far = "Fri, 15 Jan 2027 23:00:00 GMT"
    assert retry_datetime(far, NOW) == NOW + timedelta(hours=1)
    near = "Fri, 15 Jan 2027 12:10:00 GMT"
    assert retry_datetime(near, NOW) == NOW + timedelta(minutes=10)


def test_month_start_is_one_calendar_month_before_the_reset():
    assert month_start(datetime(2027, 3, 31, 8, tzinfo=timezone.utc)) == datetime(
        2027, 2, 28, 8, tzinfo=timezone.utc
    )
    assert month_start(datetime(2028, 3, 31, tzinfo=timezone.utc)) == datetime(
        2028, 2, 29, tzinfo=timezone.utc
    )
    assert month_start(datetime(2027, 1, 10, tzinfo=timezone.utc)) == datetime(
        2026, 12, 10, tzinfo=timezone.utc
    )
    assert month_start(None) is None


def test_snapshot_carries_window_start_forecast_and_resets():
    usage = ProviderUsage(
        provider_id="claude",
        display_name="Claude Code",
        icon="provider-claude.svg",
        plan="Max",
        status=ProviderStatus.OK,
        error_message=None,
        windows=[session(60, 2)],
        last_updated=NOW,
        resets=UsageResets(1, (NOW + timedelta(days=2),)),
    )
    payload = provider_dict(usage)
    window = payload["windows"][0]
    assert window["starts_at"] == (NOW - timedelta(hours=2)).isoformat()
    assert window["exhausts_at"] == (NOW + timedelta(minutes=80)).isoformat()
    assert payload["resets"] == {
        "available_count": 1,
        "expirations": [(NOW + timedelta(days=2)).isoformat()],
    }
    assert payload["available_metrics"] == ["session", "resets"]
    assert payload["reset_detail"] is None
