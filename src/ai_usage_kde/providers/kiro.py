"""Kiro's monthly credits, free-trial credits, and overage spend.

Kiro and `kiro-cli` keep their AWS SSO token in the AWS SSO cache. Only
Kiro's own client registration is read: the cache file named by the record's
`clientIdHash`. Other files there belong to whatever else signed in through
`aws sso login`, and their client secrets are never sent in a refresh.
"""

from __future__ import annotations

import copy
import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..core.environment import LoginShellEnvironment
from ..core.http import HttpResponse, http_get, http_post_json
from ..core.model import BillingUsage, FailureKind, ProviderStatus, ProviderUsage, UsageWindow
from ..core.parsing import (
    clamp_percent,
    iso_z,
    month_start,
    non_empty,
    number,
    provider_datetime,
    retry_datetime,
    title_case_identifier,
)
from ..core.storage import atomic_write_private
from .base import errored, rate_limited, unauthenticated


PROVIDER_ID = "kiro"
DISPLAY = "Kiro"
ICON = "provider-kiro.svg"
DEFAULT_REGION = "us-east-1"
ENVIRONMENT_NAME = "KIRO_API_KEY"
REFRESH_WINDOW = timedelta(minutes=5)
# AWS region names only. The value comes from the token file and is put into
# the usage and OIDC hosts, so anything else falls back to the default.
_REGION_PATTERN = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d+$")
# The identity Kiro's own client sends, so the request is not treated as an
# unfamiliar caller.
USER_AGENT = (
    "aws-sdk-js/1.0.18 ua/2.1 os/linux lang/js md/nodejs#20.16.0 "
    "api/codewhispererstreaming#1.0.18 m/E KiroIDE-0.6.18"
)
SIGN_IN_MESSAGE = "Kiro needs you to sign in again. Open Kiro or run `kiro-cli login`."
API_KEY_MESSAGE = "Kiro rejected KIRO_API_KEY. Check the key."


@dataclass
class KiroCredentials:
    record: dict
    path: Optional[Path]
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    # The record exactly as it was loaded. Kiro refreshes this token too, so
    # a write is allowed only while this generation is still the one stored.
    loaded_refresh_token: Optional[str] = field(default=None)

    @property
    def access_token(self) -> Optional[str]:
        return non_empty(self.record.get("accessToken"))

    @property
    def refresh_token(self) -> Optional[str]:
        return non_empty(self.record.get("refreshToken"))

    @property
    def is_api_key(self) -> bool:
        return self.path is None


class KiroAuthStore:
    def __init__(
        self,
        environment: Optional[LoginShellEnvironment] = None,
        now: Optional[Callable[[], datetime]] = None,
        cache_directory: Optional[Path] = None,
    ):
        self.environment = environment or LoginShellEnvironment()
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.cache_directory = cache_directory or Path.home() / ".aws" / "sso" / "cache"

    def token_paths(self) -> list[Path]:
        return [
            self.cache_directory / "kiro-auth-token.json",
            self.cache_directory / "kiro-auth-token-cli.json",
        ]

    def load(self) -> Optional[KiroCredentials]:
        for path in self.token_paths():
            if credentials := self._load_path(path):
                return credentials
        if api_key := non_empty(self.environment.value(ENVIRONMENT_NAME)):
            return KiroCredentials({"accessToken": api_key, "authMethod": "API_KEY"}, None)
        return None

    def _load_path(self, path: Path) -> Optional[KiroCredentials]:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(record, dict):
            return None
        if not non_empty(record.get("accessToken")) and not non_empty(record.get("refreshToken")):
            return None
        client_id = client_secret = None
        if registration := self._client_registration(record):
            client_id, client_secret = registration
        return KiroCredentials(
            record,
            path,
            client_id,
            client_secret,
            non_empty(record.get("refreshToken")),
        )

    def _client_registration(self, record: dict) -> Optional[tuple[str, str]]:
        """Kiro's own registration only: the file named by `clientIdHash`."""
        digest = (non_empty(record.get("clientIdHash")) or "")
        if not digest or "/" in digest or ".." in digest or "\\" in digest:
            return None
        try:
            registration = json.loads(
                (self.cache_directory / f"{digest}.json").read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(registration, dict):
            return None
        client_id = non_empty(registration.get("clientId"))
        client_secret = non_empty(registration.get("clientSecret"))
        if not client_id or not client_secret:
            return None
        return client_id, client_secret

    def needs_refresh(self, credentials: KiroCredentials) -> bool:
        if credentials.access_token is None:
            return True
        expiration = provider_datetime(credentials.record.get("expiresAt"))
        if expiration is None:
            return True
        return expiration - self._utc_now() <= REFRESH_WINDOW

    @staticmethod
    def region(credentials: KiroCredentials) -> str:
        region = (non_empty(credentials.record.get("region")) or "").strip()
        return region if _REGION_PATTERN.match(region) else DEFAULT_REGION

    @staticmethod
    def can_refresh(credentials: KiroCredentials) -> bool:
        return bool(
            credentials.refresh_token
            and credentials.client_id
            and credentials.client_secret
        )

    def save(self, credentials: KiroCredentials) -> Optional[str]:
        """Write the refreshed tokens back, keeping unknown fields.

        Returns an error message when nothing was written. A moved-on file
        means Kiro signed in again while the refresh was in flight, and its
        newer tokens win.
        """
        if credentials.path is None:
            return "Kiro credentials could not be updated."
        try:
            current_text = credentials.path.read_text(encoding="utf-8")
            existing = json.loads(current_text)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return "Kiro credentials could not be updated."
        if not isinstance(existing, dict):
            return "Kiro credentials could not be updated."
        if existing.get("refreshToken") != credentials.loaded_refresh_token:
            return "Kiro login changed during refresh. Refresh again."
        document = copy.deepcopy(existing)
        document["accessToken"] = credentials.record.get("accessToken")
        document["refreshToken"] = credentials.record.get("refreshToken")
        if credentials.record.get("expiresAt") is not None:
            document["expiresAt"] = credentials.record["expiresAt"]
        else:
            document.pop("expiresAt", None)
        if credentials.record.get("profileArn") is not None:
            document["profileArn"] = credentials.record["profileArn"]
        serialized = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False)
        if not atomic_write_private(credentials.path, serialized, expected_text=current_text):
            return "Kiro login changed during refresh. Refresh again."
        credentials.loaded_refresh_token = non_empty(document.get("refreshToken"))
        return None

    def _utc_now(self) -> datetime:
        value = self._now()
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )


class KiroProvider:
    id = PROVIDER_ID
    display_name = DISPLAY

    def __init__(
        self,
        auth_store: Optional[KiroAuthStore] = None,
        getter: Callable[..., HttpResponse] = http_get,
        json_poster: Callable[..., HttpResponse] = http_post_json,
        now: Optional[Callable[[], datetime]] = None,
    ):
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._auth = auth_store or KiroAuthStore(now=self._now)
        self._get = getter
        self._post_json = json_poster

    def is_configured(self) -> bool:
        return self._auth.load() is not None

    def fetch(self) -> ProviderUsage:
        credentials = self._auth.load()
        if credentials is None:
            return unauthenticated(
                PROVIDER_ID, DISPLAY, ICON,
                "Not logged in. Sign in through Kiro.",
            )
        # An expiring access token is renewed through Kiro's own registered
        # client. A session that cannot renew is sent as it is.
        if not credentials.is_api_key and self._auth.needs_refresh(credentials):
            _, failure = self._refresh(credentials)
            if failure is not None:
                return failure

        token = credentials.access_token
        if token is None:
            return unauthenticated(PROVIDER_ID, DISPLAY, ICON, SIGN_IN_MESSAGE)
        response = self._request(credentials, token)
        if isinstance(response, ProviderUsage):
            return response
        if response.status in (401, 403):
            refreshed, failure = self._refresh(credentials)
            if failure is not None:
                return failure
            if not refreshed:
                return self._rejected(credentials)
            response = self._request(credentials, credentials.access_token or "")
            if isinstance(response, ProviderUsage):
                return response
        if response.status in (401, 403):
            return self._rejected(credentials)
        if response.status == 429:
            return rate_limited(
                PROVIDER_ID, DISPLAY, ICON,
                "Kiro is rate limited. Try again later.",
                retry_datetime(response.header("retry-after"), self._utc_now()),
            )
        return self.map(response, self._utc_now())

    @staticmethod
    def _rejected(credentials: KiroCredentials) -> ProviderUsage:
        # A key from KIRO_API_KEY has no sign-in to renew, so its rejection is
        # reported as the key's.
        return unauthenticated(
            PROVIDER_ID, DISPLAY, ICON,
            API_KEY_MESSAGE if credentials.is_api_key else SIGN_IN_MESSAGE,
        )

    def _request(self, credentials: KiroCredentials, token: str) -> HttpResponse | ProviderUsage:
        region = self._auth.region(credentials)
        query = urllib.parse.urlencode({"origin": "AI_EDITOR", "resourceType": "AGENTIC_REQUEST"})
        try:
            return self._get(
                f"https://q.{region}.amazonaws.com/getUsageLimits?{query}",
                {
                    "Accept": "application/json",
                    "Authorization": f"Bearer {token}",
                    "User-Agent": USER_AGENT,
                },
            )
        except Exception:
            return errored(PROVIDER_ID, DISPLAY, ICON, "Kiro could not be reached.")

    def _refresh(self, credentials: KiroCredentials) -> tuple[bool, Optional[ProviderUsage]]:
        if not self._auth.can_refresh(credentials):
            return False, None
        region = self._auth.region(credentials)
        try:
            response = self._post_json(
                f"https://oidc.{region}.amazonaws.com/token",
                {
                    "grantType": "refresh_token",
                    "clientId": credentials.client_id,
                    "clientSecret": credentials.client_secret,
                    "refreshToken": credentials.refresh_token,
                },
                {},
            )
        except Exception:
            return False, errored(PROVIDER_ID, DISPLAY, ICON, "Kiro could not be reached.")
        if not 200 <= response.status < 300:
            if response.status in (400, 401, 403):
                return False, unauthenticated(
                    PROVIDER_ID, DISPLAY, ICON,
                    "Kiro session expired. Sign in through Kiro.",
                )
            if response.status >= 500:
                # AWS is down, not the session.
                return False, errored(PROVIDER_ID, DISPLAY, ICON, "Kiro could not be reached.")
            return False, None
        try:
            body = response.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        access_token = non_empty(body.get("accessToken")) if isinstance(body, dict) else None
        if access_token is None:
            return False, None
        record = dict(credentials.record)
        record["accessToken"] = access_token
        if rotated := non_empty(body.get("refreshToken")):
            record["refreshToken"] = rotated
        expires_in = number(body.get("expiresIn"))
        if expires_in is not None:
            record["expiresAt"] = iso_z(self._utc_now() + timedelta(seconds=expires_in))
        else:
            record.pop("expiresAt", None)
        if profile_arn := non_empty(body.get("profileArn")):
            record["profileArn"] = profile_arn
        updated = KiroCredentials(
            record,
            credentials.path,
            credentials.client_id,
            credentials.client_secret,
            credentials.loaded_refresh_token,
        )
        if message := self._auth.save(updated):
            return False, errored(PROVIDER_ID, DISPLAY, ICON, message, FailureKind.STORAGE)
        credentials.record = record
        credentials.loaded_refresh_token = updated.loaded_refresh_token
        return True, None

    @staticmethod
    def map(response: HttpResponse, now: datetime) -> ProviderUsage:
        if not 200 <= response.status < 300:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                f"Kiro usage request failed ({response.status}).",
                FailureKind.TRANSIENT if response.status >= 500 else FailureKind.INVALID_RESPONSE,
            )
        try:
            body = response.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Kiro returned unreadable usage data.",
                FailureKind.INVALID_RESPONSE,
            )
        fallback_reset = provider_datetime(body.get("nextDateReset"))
        breakdowns = [
            item for item in body.get("usageBreakdownList") or []
            if isinstance(item, dict)
        ] if isinstance(body.get("usageBreakdownList"), list) else []
        windows: list[UsageWindow] = []
        for item in breakdowns:
            for window in (
                _credit_window(item, fallback_reset),
                _free_trial_window(item, fallback_reset),
            ):
                # One window per kind: a repeated entry would collide.
                if window is not None and all(existing.kind != window.kind for existing in windows):
                    windows.append(window)
        return ProviderUsage(
            provider_id=PROVIDER_ID,
            display_name=DISPLAY,
            icon=ICON,
            plan=_plan_name(body),
            status=ProviderStatus.OK,
            error_message=None,
            windows=windows,
            billing_usage=_billing_usage(body, breakdowns),
            last_updated=now,
        )

    def _utc_now(self) -> datetime:
        value = self._now()
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )


def _usage(item: dict) -> float:
    for key in ("currentUsageWithPrecision", "currentUsage"):
        if (value := number(item.get(key))) is not None:
            return value
    return 0.0


def _limit(item: dict) -> Optional[float]:
    for key in ("usageLimitWithPrecision", "usageLimit"):
        if (value := number(item.get(key))) is not None:
            return value
    return None


def _credit_window(item: dict, fallback_reset: Optional[datetime]) -> Optional[UsageWindow]:
    """Kiro's monthly credits. A `CREDIT` entry is the only limit Kiro has
    been seen to report; an entry without a limit is not a quota."""
    resource = (non_empty(item.get("resourceType")) or "").strip().upper()
    limit = _limit(item)
    if resource not in ("CREDIT", "CREDITS") or limit is None or limit <= 0:
        return None
    reset = provider_datetime(item.get("nextDateReset")) or fallback_reset
    return UsageWindow(
        "Credits",
        "credits",
        clamp_percent(_usage(item) / limit * 100),
        reset,
        month_start(reset),
    )


def _free_trial_window(item: dict, fallback_reset: Optional[datetime]) -> Optional[UsageWindow]:
    """The bonus credits of an active free trial, beside the entry's own."""
    trial = item.get("freeTrialInfo")
    if not isinstance(trial, dict) or trial.get("freeTrialStatus") != "ACTIVE":
        return None
    limit = _limit(trial)
    if limit is None or limit <= 0:
        return None
    return UsageWindow(
        "Free Trial",
        "free_trial",
        clamp_percent(_usage(trial) / limit * 100),
        provider_datetime(trial.get("freeTrialExpiry"))
        or provider_datetime(item.get("nextDateReset"))
        or fallback_reset,
    )


def _plan_name(body: dict) -> Optional[str]:
    """The plan title Kiro shows, without the product name: "KIRO PRO+" is
    "Pro+". No title means no plan; a missing subscription is not Free."""
    subscription = body.get("subscriptionInfo")
    title = non_empty(subscription.get("subscriptionTitle")) if isinstance(subscription, dict) else None
    if title is None:
        return None
    name = re.sub(r"^kiro\s+", "", title.strip(), flags=re.IGNORECASE).strip()
    if not name:
        return None
    letters = [character for character in name if character.isalpha()]
    if letters and all(character.isupper() for character in letters):
        return title_case_identifier(name)
    return name


def _first(breakdowns: list[dict], key: str, kind: Callable[[Any], Any]) -> Any:
    for item in breakdowns:
        if (value := kind(item.get(key))) is not None:
            return value
    return None


def _billing_usage(body: dict, breakdowns: list[dict]) -> Optional[BillingUsage]:
    """On-demand spend while overage is enabled. A cap is shown only when Kiro
    reports both the cap and the rate that converts it; no rate is assumed."""
    overage = body.get("overageConfiguration")
    if not isinstance(overage, dict) or overage.get("overageStatus") != "ENABLED":
        return None
    charges = _first(breakdowns, "overageCharges", number)
    if charges is None or charges <= 0:
        return None
    currency = _first(breakdowns, "currency", non_empty) or "USD"
    cap = _first(breakdowns, "overageCapWithPrecision", number)
    if cap is None:
        cap = _first(breakdowns, "overageCap", number)
    rate = _first(breakdowns, "overageRate", number)
    if cap is not None and cap > 0 and rate is not None and rate > 0:
        return BillingUsage.bounded_spend(charges, cap * rate, currency)
    return BillingUsage.unbounded_spend(charges, currency)
