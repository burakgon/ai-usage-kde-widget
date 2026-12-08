from __future__ import annotations

import math
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from ..core.auth import (
    CLAUDE_CLIENT_ID,
    CLAUDE_REFRESH_SCOPES,
    CLAUDE_REFRESH_URL,
    ClaudeAuthStore,
    ClaudeCredentials,
    SaveResult,
)
from ..core.http import HttpResponse, http_get, http_post_json
from ..core.model import (
    BillingUsage,
    FailureKind,
    ProviderStatus,
    ProviderUsage,
    ResetDetail,
    UsageResets,
    UsageWindow,
)
from ..core.parsing import (
    non_empty,
    number,
    provider_datetime,
    retry_datetime,
    title_case_identifier,
    window_start,
)
from .base import errored, rate_limited, unauthenticated


USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
# The same usage read with Claude Code's reset-grant inventory (`cedar_ember`)
# included. Anthropic throttles this variant when it is polled, so the widget
# asks for it instead of the plain read at most once an hour.
USAGE_WITH_RESET_GRANTS_URL = USAGE_URL + "?cedar_ember=1"
# Marks a read whose grants Anthropic throttled. The usage was read again
# without them, so the widget keeps the grants it had and asks again in an hour.
GRANTS_THROTTLED = "claude_grants_throttled"
# Anthropic shows reset grants only to a recent Claude Code on its CLI surface.
CLAUDE_CODE_VERSION = "2.1.318"
USER_AGENT = f"claude-cli/{CLAUDE_CODE_VERSION} (external, cli)"
ICON = "provider-claude.svg"
DISPLAY = "Claude Code"
PROVIDER_ID = "claude"
SESSION_LENGTH = timedelta(hours=5)
WEEK_LENGTH = timedelta(days=7)
ORGANIZATION_BLOCK_CODE = "oauth_not_allowed_for_organization"


def plan_name(credentials: ClaudeCredentials) -> Optional[str]:
    """Anthropic now sells the 5x and 20x Max plans as Max and Ultra."""
    raw = non_empty(credentials.subscription_type)
    if raw is None:
        return None
    if raw.lower().startswith("claude_"):
        raw = raw[len("claude_"):]
    base = title_case_identifier(raw)
    tier = (credentials.rate_limit_tier or "").lower()
    if base == "Ultra" or (base == "Max" and ("ultra" in tier or "20x" in tier)):
        return "Ultra"
    if base == "Max":
        return "Max"
    match = re.search(r"\d+x", tier)
    return f"{base} {match.group(0)}" if match else base


def reset_grants(value: Any, now: datetime) -> Optional[UsageResets]:
    """Claude Code's banked usage-limit reset grants (`cedar_ember`).

    ``None`` when the block is missing, malformed, or withheld from this
    client, so an unknown inventory is never shown as zero.
    """
    if not isinstance(value, dict):
        return None
    reason = non_empty(value.get("ineligible_reason"))
    if value.get("eligible") is not True and reason in ("surface", "cli_version"):
        return None
    rows = value.get("grants")
    if not isinstance(rows, list):
        return UsageResets(0) if reason == "no_grant" else None

    count = 0
    expirations: list[datetime] = []
    for row in rows:
        if not isinstance(row, dict) or non_empty(row.get("id")) is None:
            return None
        resets_left = number(row.get("resets_left"))
        if resets_left is None or resets_left >= 2**31 - 1:
            return None
        resets_left = max(0, math.floor(resets_left))
        ends_at = provider_datetime(row.get("ends_at"))
        if resets_left == 0 or (ends_at is not None and ends_at <= now):
            continue
        count += resets_left
        if ends_at is not None:
            expirations.extend([ends_at] * resets_left)
    return UsageResets(count, tuple(expirations))


def organization_block(response: HttpResponse) -> Optional[ProviderUsage]:
    """A `403` that names the organization's own setting.

    Signing in again or renewing the token cannot change it, so it is
    reported as it is and the token is left alone.
    """
    if response.status != 403:
        return None
    try:
        body = response.json()
    except (ValueError, UnicodeDecodeError):
        return None
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    if not isinstance(details, dict) or details.get("error_code") != ORGANIZATION_BLOCK_CODE:
        return None
    return unauthenticated(
        PROVIDER_ID,
        DISPLAY,
        ICON,
        "This Claude organization doesn't allow OAuth sign-ins, so its usage can't be read.",
    )


class _CredentialsChanged(Exception):
    pass


class ClaudeProvider:
    id = PROVIDER_ID
    display_name = DISPLAY

    def __init__(
        self,
        creds: Optional[ClaudeCredentials] = None,
        getter: Callable[..., HttpResponse] = http_get,
        json_poster: Callable[..., HttpResponse] = http_post_json,
        auth_store: Optional[ClaudeAuthStore] = None,
        now: Optional[Callable[[], datetime]] = None,
        read_reset_grants: bool = False,
    ):
        self._creds = creds
        self._get = getter
        self._post_json = json_poster
        self._auth_store = auth_store or ClaudeAuthStore()
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._read_reset_grants = read_reset_grants
        self._grants_throttled = False

    def is_configured(self) -> bool:
        return self._creds is not None

    def fetch(self) -> ProviderUsage:
        usage = self._fetch_reloading()
        if self._grants_throttled and usage.reset_detail is None:
            # Whatever followed the throttled grants read, the widget waits
            # an hour before asking for them again.
            return replace(usage, reset_detail=ResetDetail(GRANTS_THROTTLED, None))
        return usage

    def _fetch_reloading(self) -> ProviderUsage:
        if self._creds is None:
            return unauthenticated(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                "Not logged in. Run `claude` to authenticate.",
            )
        credentials: Optional[ClaudeCredentials] = self._creds
        for _ in range(2):
            try:
                return self._fetch(credentials)
            except _CredentialsChanged:
                # Claude Code renewed the login while this refresh was in
                # flight. Read the stored login again and start over once.
                credentials = self._auth_store.reload(credentials)
                if credentials is None:
                    return unauthenticated(
                        PROVIDER_ID,
                        DISPLAY,
                        ICON,
                        "Not logged in. Run `claude` to authenticate.",
                    )
                self._creds = credentials
        # The stored login changed again after the reload. Refreshing now
        # would rotate a token that could not be saved.
        return errored(
            PROVIDER_ID,
            DISPLAY,
            ICON,
            "Claude's login changed while refreshing. Try again.",
        )

    def _fetch(self, credentials: ClaudeCredentials) -> ProviderUsage:
        if not self._auth_store.has_usage_scope(credentials):
            return unauthenticated(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                "Re-login for live usage. Run `claude` and sign in again.",
            )

        now = self._utc_now()
        if credentials.is_expired(now_ms=int(now.timestamp() * 1000)) and credentials.refresh_token:
            credentials, failure = self._refresh(credentials)
            if failure is not None:
                return failure
            assert credentials is not None

        response, failure = self._send_usage(credentials.access_token)
        if failure is not None:
            return failure
        assert response is not None
        if blocked := organization_block(response):
            return blocked

        if response.status in (401, 403):
            if not non_empty(credentials.refresh_token):
                return unauthenticated(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Token expired. Run `claude` to log in again.",
                )
            credentials, failure = self._refresh(credentials)
            if failure is not None:
                return failure
            assert credentials is not None
            response, failure = self._send_usage(credentials.access_token)
            if failure is not None:
                return failure
            assert response is not None
            if blocked := organization_block(response):
                return blocked
            if response.status in (401, 403):
                return unauthenticated(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Token expired. Run `claude` to log in again.",
                )

        # A reading is published only for the login that is still stored.
        if not self._auth_store.is_current(credentials):
            raise _CredentialsChanged()

        if response.status == 429:
            return rate_limited(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                "Claude is rate limited. Try again later.",
                retry_datetime(response.header("retry-after"), self._utc_now()),
            )
        if not 200 <= response.status < 300:
            return errored(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                f"Claude usage request failed ({response.status}).",
                (
                    FailureKind.TRANSIENT
                    if response.status >= 500
                    else FailureKind.INVALID_RESPONSE
                ),
            )
        try:
            data = response.json()
        except (ValueError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Claude returned unreadable usage data.",
                FailureKind.INVALID_RESPONSE,
            )

        self._creds = credentials
        return self.map(
            data,
            credentials,
            self._utc_now(),
            read_reset_grants=self._reads_grants(),
        )

    def _refresh(
        self,
        credentials: ClaudeCredentials,
    ) -> tuple[Optional[ClaudeCredentials], Optional[ProviderUsage]]:
        refresh_token = non_empty(credentials.refresh_token)
        if refresh_token is None:
            return None, unauthenticated(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                "Session expired. Run `claude` to log in again.",
            )
        try:
            response = self._post_json(
                CLAUDE_REFRESH_URL,
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": CLAUDE_CLIENT_ID,
                    "scope": CLAUDE_REFRESH_SCOPES,
                },
                {"Accept": "application/json"},
            )
        except Exception:
            return None, errored(PROVIDER_ID, DISPLAY, ICON, "Claude could not be reached.")

        if response.status in (400, 401):
            # Claude Code renewed the login meanwhile, so this refresh token
            # was already spent: read the stored login again instead.
            if credentials.source is not None and not self._auth_store.is_current(credentials):
                raise _CredentialsChanged()
            code = None
            try:
                body = response.json()
                if isinstance(body, dict):
                    code = non_empty(body.get("error")) or non_empty(body.get("error_description"))
            except (ValueError, UnicodeDecodeError):
                pass
            if code == "invalid_grant":
                return None, unauthenticated(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Session expired. Run `claude` to log in again.",
                )
            return None, errored(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                f"Claude token refresh failed ({response.status}).",
                FailureKind.INVALID_RESPONSE,
            )
        if not 200 <= response.status < 300:
            return None, errored(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                f"Claude token refresh failed ({response.status}).",
                FailureKind.TRANSIENT if response.status >= 500 else FailureKind.INVALID_RESPONSE,
            )
        try:
            body = response.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        access_token = non_empty(body.get("access_token")) if isinstance(body, dict) else None
        if access_token is None:
            return None, errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Claude returned an invalid refreshed token.",
                FailureKind.INVALID_RESPONSE,
            )
        expires_in = number(body.get("expires_in"))
        updated = replace(
            credentials,
            access_token=access_token,
            refresh_token=non_empty(body.get("refresh_token")) or credentials.refresh_token,
            expires_at_ms=(
                self._utc_now().timestamp() * 1000 + expires_in * 1000
                if expires_in is not None
                else credentials.expires_at_ms
            ),
        )
        if credentials.source is not None:
            saved = self._auth_store.save(updated)
            if saved is SaveResult.CHANGED:
                raise _CredentialsChanged()
            if saved is not SaveResult.SAVED:
                return None, errored(
                    PROVIDER_ID, DISPLAY, ICON,
                    "Claude's refreshed login could not be saved.",
                    FailureKind.STORAGE,
                )
        return updated, None

    def _send_usage(
        self,
        access_token: str,
    ) -> tuple[Optional[HttpResponse], Optional[ProviderUsage]]:
        headers = {
            "Authorization": f"Bearer {access_token.strip()}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": USER_AGENT,
        }
        reads_grants = self._reads_grants()
        try:
            response = self._get(
                USAGE_WITH_RESET_GRANTS_URL if reads_grants else USAGE_URL,
                headers=headers,
            )
            if reads_grants and response.status == 429:
                # Anthropic limits the grants read on its own. Postpone only
                # the grants, and read the usage again without them; the
                # rate limit counts only when this read is limited too.
                self._grants_throttled = True
                response = self._get(USAGE_URL, headers=headers)
            return response, None
        except Exception:
            return None, errored(PROVIDER_ID, DISPLAY, ICON, "Claude could not be reached.")

    def _reads_grants(self) -> bool:
        return self._read_reset_grants and not self._grants_throttled

    @staticmethod
    def map(
        data: dict,
        credentials: ClaudeCredentials,
        now: datetime,
        *,
        read_reset_grants: bool = False,
    ) -> ProviderUsage:
        windows: list[UsageWindow] = []

        def add(value, kind: str, caption: str, length: timedelta) -> None:
            if not isinstance(value, dict):
                return
            used = number(value.get("utilization"))
            if used is None:
                return
            reset = provider_datetime(value.get("resets_at"))
            windows.append(UsageWindow(
                caption=caption,
                kind=kind,
                used_percent=used,
                resets_at=reset,
                starts_at=window_start(reset, length),
            ))

        add(data.get("five_hour"), "session", "Session", SESSION_LENGTH)
        add(data.get("seven_day"), "weekly", "Weekly", WEEK_LENGTH)
        add(data.get("seven_day_sonnet"), "sonnet", "Sonnet", WEEK_LENGTH)

        limits = data.get("limits")
        if isinstance(limits, list):
            for raw_limit in limits:
                if not isinstance(raw_limit, dict) or raw_limit.get("kind") != "weekly_scoped":
                    continue
                scope = raw_limit.get("scope")
                model = scope.get("model") if isinstance(scope, dict) else None
                if not isinstance(model, dict) or model.get("display_name") != "Fable":
                    continue
                used = number(raw_limit.get("percent"))
                if used is None:
                    continue
                reset = provider_datetime(raw_limit.get("resets_at"))
                windows.append(UsageWindow(
                    caption="Fable",
                    kind="fable",
                    used_percent=used,
                    resets_at=reset,
                    starts_at=window_start(reset, WEEK_LENGTH),
                ))
                break

        resets = reset_grants(data.get("cedar_ember"), now) if read_reset_grants else None
        return ProviderUsage(
            provider_id=PROVIDER_ID,
            display_name=DISPLAY,
            icon=ICON,
            plan=plan_name(credentials),
            status=ProviderStatus.OK,
            error_message=None,
            windows=windows,
            billing_usage=billing_usage(data.get("extra_usage")),
            last_updated=now,
            retry_at=None,
            resets=resets,
            reset_detail=(
                ResetDetail("claude_grants", resets) if read_reset_grants else None
            ),
        )

    def _utc_now(self) -> datetime:
        value = self._now()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


def billing_usage(value: Any) -> Optional[BillingUsage]:
    """Extra usage in the account's billing currency.

    Anthropic names these fields "credits" but reports minor units of the
    account's currency: cents for USD unless `decimal_places` says otherwise.
    """
    if not isinstance(value, dict) or value.get("is_enabled") is not True:
        return None
    used_minor = number(value.get("used_credits"))
    if used_minor is None:
        return None
    currency = (non_empty(value.get("currency")) or "USD").upper()
    decimals = number(value.get("decimal_places"))
    decimals = 2 if decimals is None else min(max(round(decimals), 0), 4)
    divisor = 10 ** decimals
    used_amount = _round_half_away(used_minor) / divisor
    limit_minor = number(value.get("monthly_limit"))
    if limit_minor is not None and limit_minor > 0:
        return BillingUsage.bounded_spend(
            used_amount,
            _round_half_away(limit_minor) / divisor,
            currency,
        )
    if used_amount <= 0:
        return None
    return BillingUsage.unbounded_spend(used_amount, currency)


def _round_half_away(value: float) -> float:
    return math.floor(value + 0.5) if value >= 0 else -math.floor(-value + 0.5)
