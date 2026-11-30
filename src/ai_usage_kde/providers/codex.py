from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from ..core.auth import CodexAuthStore, CodexCredentials, SaveResult
from ..core.http import HttpResponse, http_get, http_post_form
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
    account_tag,
    non_empty,
    number,
    provider_datetime,
    retry_datetime,
    title_case_identifier,
    window_start,
)
from .base import errored, rate_limited, unauthenticated


USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
# Each banked rate-limit reset with its expiration. The usage response carries
# only their count. Read-only: nothing is redeemed.
RESET_CREDITS_URL = "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits"
USER_AGENT = "AIUsage"
REFRESH_URL = "https://auth.openai.com/oauth/token"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
ICON = "provider-codex.svg"
DISPLAY = "Codex"
PROVIDER_ID = "codex"
CREDIT_USD_RATE = 0.04


_PLAN_NAMES = {
    # OpenAI's published Pro plan names.
    "prolite": "Pro 100",
    "pro": "Pro 200",
    "promax": "Pro 500",
    "self_serve_business_prolite": "Business Premium",
}


def _plan_label(plan_type) -> Optional[str]:
    raw = non_empty(plan_type)
    if raw is None:
        return None
    return _PLAN_NAMES.get(raw.lower()) or title_case_identifier(raw)


def available_reset_count(source) -> Optional[int]:
    if not isinstance(source, dict):
        return None
    count = number(source.get("available_count"))
    if count is None or count < 0 or count >= 2**31 - 1:
        return None
    return math.floor(count)


def embedded_reset_count(body) -> Optional[int]:
    """The count of banked resets in a usage response, if it has one."""
    if not isinstance(body, dict):
        return None
    return available_reset_count(body.get("rate_limit_reset_credits"))


def parse_reset_credit_list(body) -> Optional[UsageResets]:
    """The banked resets listed by Codex's reset-credits endpoint."""
    count = available_reset_count(body)
    if count is None:
        return None
    credits = body.get("credits") if isinstance(body.get("credits"), list) else []
    expirations = []
    for credit in credits:
        if not isinstance(credit, dict):
            continue
        status = non_empty(credit.get("status"))
        if status is not None and status != "available":
            continue
        if (expiration := provider_datetime(credit.get("expires_at"))) is not None:
            expirations.append(expiration)
    return UsageResets(count, tuple(expirations))


def combined_resets(
    embedded_count: Optional[int],
    listed: Optional[UsageResets],
    account: Optional[str],
) -> Optional[UsageResets]:
    """The usage count is current on every read; the list, read less often,
    supplies expirations only while it agrees with that count."""
    count = embedded_count if embedded_count is not None else (
        listed.available_count if listed is not None else None
    )
    if count is None:
        return None
    if listed is None or listed.available_count != count:
        return UsageResets(count, (), account)
    return UsageResets(count, listed.expirations, account)


class CodexProvider:
    id = PROVIDER_ID
    display_name = DISPLAY

    def __init__(
        self,
        creds: Optional[CodexCredentials | list[CodexCredentials]] = None,
        getter: Callable[..., HttpResponse] = http_get,
        form_poster: Callable[..., HttpResponse] = http_post_form,
        auth_store: Optional[CodexAuthStore] = None,
        now: Optional[Callable[[], datetime]] = None,
        allow_keyring: bool = False,
        read_reset_list: bool = False,
    ):
        if creds is None:
            self._credentials: list[CodexCredentials] = []
        elif isinstance(creds, list):
            self._credentials = creds
        else:
            self._credentials = [creds]
        self._get = getter
        self._post_form = form_poster
        self._auth_store = auth_store or CodexAuthStore(now=now)
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._allow_keyring = allow_keyring
        self._read_reset_list = read_reset_list

    def is_configured(self) -> bool:
        return bool(self._credentials)

    def fetch(self) -> ProviderUsage:
        last_authentication_failure = None
        for credentials in self._credentials:
            usage = self._probe(credentials)
            if usage.status != ProviderStatus.UNAUTHENTICATED:
                return usage
            if credentials.is_api_key_only:
                return usage
            last_authentication_failure = usage

        if self._allow_keyring:
            keyring = self._auth_store.load_keyring()
            if keyring is not None:
                usage = self._probe(keyring)
                if usage.status != ProviderStatus.UNAUTHENTICATED:
                    return usage
                last_authentication_failure = usage

        return last_authentication_failure or unauthenticated(
            PROVIDER_ID,
            DISPLAY,
            ICON,
            "Not logged in. Run `codex` to authenticate.",
        )

    def _probe(self, credentials: CodexCredentials) -> ProviderUsage:
        if credentials.is_api_key_only:
            return unauthenticated(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                "Usage not available for API key.",
            )
        access_token = non_empty(credentials.access_token)
        if access_token is None:
            return unauthenticated(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                "Not logged in. Run `codex` to authenticate.",
            )

        state = credentials
        if self._auth_store.needs_refresh(state):
            live = self._auth_store.reload(state)
            if live is not None and live.has_access_token:
                state = live
                access_token = live.access_token
        if self._auth_store.needs_refresh(state) and state.refresh_token:
            state, failure = self._refresh(state)
            if failure is not None:
                return failure
            assert state is not None
            access_token = state.access_token

        response, failure = self._send_usage(access_token, state.account_id)
        if failure is not None:
            return failure
        assert response is not None

        if response.status in (401, 403):
            if not state.refresh_token:
                return unauthenticated(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Token expired. Run `codex` to log in again.",
                )
            state, failure = self._refresh(state)
            if failure is not None:
                return failure
            assert state is not None
            response, failure = self._send_usage(state.access_token, state.account_id)
            if failure is not None:
                return failure
            assert response is not None
            if response.status in (401, 403):
                return unauthenticated(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Token expired. Run `codex` to log in again.",
                )

        if response.status == 429:
            retry_at = retry_datetime(response.header("retry-after"), self._utc_now())
            return rate_limited(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                "Codex is rate limited. Try again later.",
                retry_at,
            )
        if not 200 <= response.status < 300:
            return errored(
                PROVIDER_ID,
                DISPLAY,
                ICON,
                f"Codex usage request failed ({response.status}).",
                (
                    FailureKind.TRANSIENT
                    if response.status >= 500
                    else FailureKind.INVALID_RESPONSE
                ),
            )
        try:
            data = response.json()
        except (ValueError, UnicodeDecodeError):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Codex returned unreadable usage data.",
                FailureKind.INVALID_RESPONSE,
            )
        if not isinstance(data, dict):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Codex returned unreadable usage data.",
                FailureKind.INVALID_RESPONSE,
            )

        listed = None
        detail_read = False
        if self._read_reset_list and (embedded_reset_count(data) or 0) > 0:
            listed = self._fetch_reset_list(state.access_token, state.account_id)
            detail_read = True
        return self._map(
            response,
            data,
            account_id=state.account_id,
            listed=listed,
            detail_read=detail_read,
        )

    def _fetch_reset_list(
        self,
        access_token: str,
        account_id: str,
    ) -> Optional[UsageResets]:
        headers = self._headers(access_token, account_id)
        # The extra headers mirror the Codex desktop app, which this endpoint
        # expects.
        headers["OpenAI-Beta"] = "codex-1"
        headers["originator"] = "Codex Desktop"
        try:
            response = self._get(RESET_CREDITS_URL, headers=headers)
        except Exception:
            return None
        if not 200 <= response.status < 300:
            return None
        try:
            return parse_reset_credit_list(response.json())
        except (ValueError, UnicodeDecodeError):
            return None

    def _refresh(
        self,
        credentials: CodexCredentials,
    ) -> tuple[Optional[CodexCredentials], Optional[ProviderUsage]]:
        refresh_token = non_empty(credentials.refresh_token)
        if refresh_token is None:
            return (
                None,
                unauthenticated(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Token expired. Run `codex` to log in again.",
                ),
            )
        try:
            response = self._post_form(
                REFRESH_URL,
                [
                    ("grant_type", "refresh_token"),
                    ("client_id", CLIENT_ID),
                    ("refresh_token", refresh_token),
                ],
                {"Accept": "application/json"},
            )
        except Exception:
            return None, errored(PROVIDER_ID, DISPLAY, ICON, "Codex could not be reached.")

        if response.status in (400, 401):
            # The Codex CLI renewed the login meanwhile, so this refresh token
            # was already spent: adopt the login it stored instead.
            live = self._auth_store.reload(credentials) if credentials.source is not None else None
            if (
                live is not None
                and live.has_access_token
                and live.refresh_token != credentials.refresh_token
            ):
                return live, None
            code = self._refresh_error_code(response)
            messages = {
                "refresh_token_expired": "Session expired. Run `codex` to log in again.",
                "refresh_token_reused": "Token conflict. Run `codex` to log in again.",
                "refresh_token_invalidated": "Token revoked. Run `codex` to log in again.",
            }
            if code in messages:
                return None, unauthenticated(PROVIDER_ID, DISPLAY, ICON, messages[code])
            return (
                None,
                errored(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    f"Codex token refresh failed ({response.status}).",
                ),
            )
        if not 200 <= response.status < 300:
            return (
                None,
                errored(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    f"Codex token refresh failed ({response.status}).",
                ),
            )
        try:
            body = response.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        access_token = non_empty(body.get("access_token")) if isinstance(body, dict) else None
        if access_token is None:
            return (
                None,
                unauthenticated(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Token expired. Run `codex` to log in again.",
                ),
            )
        updated = replace(
            credentials,
            access_token=access_token,
            refresh_token=(
                non_empty(body.get("refresh_token"))
                if isinstance(body, dict)
                else None
            ) or credentials.refresh_token,
            id_token=(
                non_empty(body.get("id_token"))
                if isinstance(body, dict)
                else None
            ) or credentials.id_token,
            last_refresh=self._utc_now().isoformat().replace("+00:00", "Z"),
        )
        if credentials.source is not None:
            saved = self._auth_store.save(updated)
            if saved is SaveResult.CHANGED:
                return None, unauthenticated(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Codex login changed during refresh. Refresh again.",
                )
            if saved is not SaveResult.SAVED:
                return None, errored(
                    PROVIDER_ID,
                    DISPLAY,
                    ICON,
                    "Codex's refreshed login could not be saved.",
                    FailureKind.STORAGE,
                )
        return updated, None

    @staticmethod
    def _refresh_error_code(response: HttpResponse) -> Optional[str]:
        try:
            body = response.json()
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(body, dict):
            return None
        error = body.get("error")
        if isinstance(error, dict):
            return (
                non_empty(error.get("code"))
                or non_empty(error.get("error"))
            )
        return non_empty(error) or non_empty(body.get("code"))

    def _send_usage(
        self,
        access_token: str,
        account_id: str,
    ) -> tuple[Optional[HttpResponse], Optional[ProviderUsage]]:
        try:
            return self._get(USAGE_URL, headers=self._headers(access_token, account_id)), None
        except Exception:
            return None, errored(PROVIDER_ID, DISPLAY, ICON, "Codex could not be reached.")

    @staticmethod
    def _headers(access_token: str, account_id: str) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if account_id:
            headers["ChatGPT-Account-Id"] = account_id
        return headers

    def _map(
        self,
        response: HttpResponse,
        data: dict,
        *,
        account_id: str = "",
        listed: Optional[UsageResets] = None,
        detail_read: bool = False,
    ) -> ProviderUsage:
        windows = self._classify(
            data.get("rate_limit"),
            kinds=("session", "weekly"),
            captions=("Session", "Weekly"),
            header_percents=(
                number(response.header("x-codex-primary-used-percent")),
                number(response.header("x-codex-secondary-used-percent")),
            ),
        )

        additional = data.get("additional_rate_limits")
        if isinstance(additional, list):
            for entry in additional:
                if not isinstance(entry, dict) or not self._is_spark(entry):
                    continue
                windows.extend(self._classify(
                    entry.get("rate_limit"),
                    kinds=("spark", "spark_weekly"),
                    captions=("Spark", "Spark Weekly"),
                    header_percents=(None, None),
                ))
                break

        billing_usage = self._billing_usage(response, data)
        tag = account_tag(account_id)
        return ProviderUsage(
            provider_id=PROVIDER_ID,
            display_name=DISPLAY,
            icon=ICON,
            plan=_plan_label(data.get("plan_type")),
            status=ProviderStatus.OK,
            error_message=None,
            windows=windows,
            billing_usage=billing_usage,
            last_updated=self._utc_now(),
            retry_at=None,
            resets=combined_resets(embedded_reset_count(data), listed, tag),
            reset_detail=(
                ResetDetail(
                    "codex_list",
                    UsageResets(listed.available_count, listed.expirations, tag)
                    if listed is not None
                    else None,
                )
                if detail_read
                else None
            ),
        )

    def _classify(
        self,
        rate_limit,
        *,
        kinds: tuple[str, str],
        captions: tuple[str, str],
        header_percents: tuple[Optional[float], Optional[float]],
    ) -> list[UsageWindow]:
        root = rate_limit if isinstance(rate_limit, dict) else {}
        candidates = []
        for slot, header_percent, fallback_kind in (
            ("primary_window", header_percents[0], "session"),
            ("secondary_window", header_percents[1], "weekly"),
        ):
            value = root.get(slot)
            if isinstance(value, dict):
                obj = value
            elif header_percent is not None:
                obj = {}
            else:
                continue
            body_percent = number(obj.get("used_percent"))
            candidates.append((
                obj,
                body_percent if body_percent is not None else header_percent,
                fallback_kind,
            ))

        windows: list[UsageWindow] = []
        for wanted, output_kind, caption in (
            ("session", kinds[0], captions[0]),
            ("weekly", kinds[1], captions[1]),
        ):
            exact = next(
                (candidate for candidate in candidates if self._exact_kind(candidate[0]) == wanted),
                None,
            )
            fallback = next(
                (
                    candidate
                    for candidate in candidates
                    if self._exact_kind(candidate[0]) is None and candidate[2] == wanted
                ),
                None,
            )
            candidate = exact or fallback
            if candidate is None or candidate[1] is None:
                continue
            obj, used, _ = candidate
            reset = self._reset_date(obj)
            length = number(obj.get("limit_window_seconds"))
            windows.append(UsageWindow(
                caption=caption,
                kind=output_kind,
                used_percent=used,
                resets_at=reset,
                starts_at=(
                    window_start(reset, timedelta(seconds=length))
                    if length is not None
                    else None
                ),
            ))
        return windows

    @staticmethod
    def _exact_kind(window: dict) -> Optional[str]:
        seconds = number(window.get("limit_window_seconds"))
        if seconds is None:
            return None
        rounded = round(seconds)
        if rounded == 18_000:
            return "session"
        if rounded == 604_800:
            return "weekly"
        return None

    def _reset_date(self, window: dict) -> Optional[datetime]:
        if number(window.get("reset_at")) is not None:
            return provider_datetime(window.get("reset_at"))
        reset_after = number(window.get("reset_after_seconds"))
        return self._utc_now() + timedelta(seconds=reset_after) if reset_after is not None else None

    @staticmethod
    def _is_spark(entry: dict) -> bool:
        return any(
            "spark" in value.lower()
            for key in ("limit_name", "metered_feature")
            if (value := non_empty(entry.get(key))) is not None
        )

    @staticmethod
    def _billing_usage(
        response: HttpResponse,
        data: dict,
    ) -> Optional[BillingUsage]:
        """An account without credits shows no Credits row rather than $0."""
        credits = data.get("credits")
        credits = credits if isinstance(credits, dict) else {}
        has_credits = credits.get("has_credits")
        if not isinstance(has_credits, bool):
            has_credits = _header_boolean(response.header("x-codex-credits-has-credits"))
        if has_credits is False:
            return None
        remaining = number(credits.get("balance"))
        if remaining is None:
            remaining = number(response.header("x-codex-credits-balance"))
        if remaining is None:
            return None
        remaining_credits = max(math.floor(remaining), 0)
        return BillingUsage.flex_credit_balance(
            remaining_credits,
            remaining_credits * CREDIT_USD_RATE,
        )

    def _utc_now(self) -> datetime:
        value = self._now()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


def _header_boolean(value: Optional[str]) -> Optional[bool]:
    cleaned = (value or "").strip().lower()
    if cleaned in ("true", "1"):
        return True
    if cleaned in ("false", "0"):
        return False
    return None
