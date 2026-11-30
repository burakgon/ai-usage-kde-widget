from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import ClassVar, Iterable, Optional


class ProviderStatus(str, Enum):
    OK = "ok"
    UNAUTHENTICATED = "unauthenticated"
    ERROR = "error"
    RATE_LIMITED = "rate_limited"
    STALE = "stale"


class FailureKind(str, Enum):
    AUTHENTICATION = "authentication"
    TRANSIENT = "transient"
    RATE_LIMITED = "rate_limited"
    INVALID_RESPONSE = "invalid_response"
    STORAGE = "storage"

    @property
    def preserves_last_good(self) -> bool:
        return self in {
            FailureKind.TRANSIENT,
            FailureKind.RATE_LIMITED,
            FailureKind.INVALID_RESPONSE,
        }


def threshold_color(percent: float) -> str:
    """Breeze color band for a utilization percent."""
    if percent >= 85:
        return "#da4453"  # critical
    if percent >= 60:
        return "#f67400"  # warning
    return "#3daee9"      # normal


@dataclass
class UsageWindow:
    caption: str
    kind: str
    used_percent: float
    resets_at: Optional[datetime]
    # When the window began: the provider's own start, or its reset minus the
    # window's known length.
    starts_at: Optional[datetime] = None

    # The share of a window that has to pass before its pace is trusted.
    MINIMUM_ELAPSED_FRACTION: ClassVar[float] = 0.1
    # A window this long or longer has no forecast. The pace is the average
    # since the window started, which is the pace of the work only while the
    # window fits in one sitting. Over a week or a month, nights and days off
    # slow the average and still count as time left.
    FORECAST_LENGTH_LIMIT: ClassVar[timedelta] = timedelta(hours=24)

    def projected_exhaustion(self, measured_at: datetime) -> Optional[datetime]:
        """When a session runs out at its average pace since it started.

        Measured when ``used_percent`` was read. ``None`` unless that moment
        comes before the reset, and for every window of a day or longer.
        """
        start, reset, used = self.starts_at, self.resets_at, self.used_percent
        if start is None or reset is None:
            return None
        if not 0 < used < 100 or not start < measured_at < reset:
            return None
        length = reset - start
        if length >= self.FORECAST_LENGTH_LIMIT:
            return None
        elapsed = measured_at - start
        if elapsed < length * self.MINIMUM_ELAPSED_FRACTION:
            return None
        exhaustion = measured_at + elapsed * ((100 - used) / used)
        return exhaustion if exhaustion < reset else None


@dataclass
class BillingUsage:
    kind: str
    used_amount: Optional[float] = None
    limit_amount: Optional[float] = None
    currency_code: Optional[str] = None
    remaining_credits: Optional[int] = None
    usd_value: Optional[float] = None

    @classmethod
    def bounded_spend(
        cls,
        used_amount: float,
        limit_amount: float,
        currency_code: str = "USD",
    ) -> "BillingUsage":
        return cls(
            kind="bounded_spend",
            used_amount=used_amount,
            limit_amount=limit_amount,
            currency_code=currency_code,
        )

    @classmethod
    def unbounded_spend(
        cls,
        used_amount: float,
        currency_code: str = "USD",
    ) -> "BillingUsage":
        return cls(
            kind="unbounded_spend",
            used_amount=used_amount,
            currency_code=currency_code,
        )

    @classmethod
    def flex_credit_balance(
        cls,
        remaining_credits: int,
        usd_value: float,
    ) -> "BillingUsage":
        return cls(
            kind="flex_credit_balance",
            remaining_credits=remaining_credits,
            usd_value=usd_value,
        )


@dataclass
class UsageResets:
    """Banked usage-limit resets the provider granted the account.

    Read-only: AI Usage never redeems them. ``expirations`` holds the known
    expiration of each available reset, soonest first, and fewer entries
    than ``available_count`` when the provider omits some details.
    """

    available_count: int
    expirations: tuple[datetime, ...] = ()
    # A short one-way tag of the account the resets belong to, so a cached
    # expiration list is never applied to another account.
    account: Optional[str] = None

    def __post_init__(self) -> None:
        self.available_count = max(int(self.available_count), 0)
        self.expirations = tuple(sorted(self.expirations)[: self.available_count])

    @property
    def next_expiration(self) -> Optional[datetime]:
        return self.expirations[0] if self.expirations else None

    def active(self, now: datetime) -> "UsageResets":
        """The resets still usable at ``now``."""
        expired = sum(1 for expiration in self.expirations if expiration <= now)
        return UsageResets(
            self.available_count - expired,
            tuple(expiration for expiration in self.expirations if expiration > now),
            self.account,
        )


@dataclass
class ResetDetail:
    """The optional, rarely read source of reset expirations.

    Present only when the helper read it during this run, so the widget can
    keep it in memory between the plain reads.
    """

    source: str
    resets: Optional[UsageResets]


@dataclass
class ProviderUsage:
    provider_id: str
    display_name: str
    icon: str
    plan: Optional[str]
    status: ProviderStatus
    error_message: Optional[str]
    failure_kind: Optional[FailureKind] = None
    windows: list[UsageWindow] = field(default_factory=list)
    billing_usage: Optional[BillingUsage] = None
    last_updated: Optional[datetime] = None
    retry_at: Optional[datetime] = None
    resets: Optional[UsageResets] = None
    reset_detail: Optional[ResetDetail] = None

    def session_percent(self) -> Optional[float]:
        for w in self.windows:
            if w.kind == "session":
                return w.used_percent
        return None

    @property
    def available_metrics(self) -> list[str]:
        metrics = [window.kind for window in self.windows]
        if self.billing_usage is not None:
            metrics.append(
                "credits"
                if self.billing_usage.kind == "flex_credit_balance"
                else "extra_usage"
            )
        if self.resets is not None:
            metrics.append("resets")
        return list(dict.fromkeys(metrics))


def unique_windows(windows: Iterable[UsageWindow]) -> list[UsageWindow]:
    """Keep the first window of each kind."""
    seen: set[str] = set()
    result = []
    for window in windows:
        if window.kind in seen:
            continue
        seen.add(window.kind)
        result.append(window)
    return result
