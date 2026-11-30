from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..core.auth import SecretToolStore
from ..core.environment import LoginShellEnvironment
from ..core.http import HttpResponse, http_post_json
from ..core.model import BillingUsage, FailureKind, ProviderStatus, ProviderUsage, UsageWindow
from ..core.parsing import (
    cents_to_dollars,
    clamp_percent,
    jwt_expiration,
    jwt_payload,
    month_start,
    non_empty,
    number,
    provider_datetime,
    retry_datetime,
)
from ..core.sqlite_store import SQLiteStateStore
from ..core.token_cache import DerivedTokenCache, cache_directory
from .base import errored, rate_limited, unauthenticated


PROVIDER_ID = "cursor"
DISPLAY = "Cursor"
ICON = "provider-cursor.svg"
USAGE_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
PLAN_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetPlanInfo"
REFRESH_URL = "https://api2.cursor.sh/oauth/token"
CLIENT_ID = "KbZUR41cY7W6zRSdpSUJ7I7mLYBKOCmB"

ACCESS_KEY = "cursorAuth/accessToken"
REFRESH_KEY = "cursorAuth/refreshToken"
MEMBERSHIP_KEY = "cursorAuth/stripeMembershipType"
ACCESS_SERVICE = "cursor-access-token"
REFRESH_SERVICE = "cursor-refresh-token"
# Cursor 3.27 and later store the editor's tokens as `cursor-safe-storage:v1:`
# followed by ciphertext from Electron's safe storage. Its key belongs to
# Cursor alone, so a sealed value is a login that cannot be read. It is not a
# token, and it is never sent anywhere.
SEALED_VALUE_PREFIX = "cursor-safe-storage:"

SIGN_IN_MESSAGE = "Not logged in. Sign in through Cursor."
SEALED_MESSAGE = (
    "Cursor's editor login is encrypted. Sign in to the Cursor CLI with `agent login`."
)


@dataclass(frozen=True)
class CursorCredentialSource:
    # "sqlite": the editor's readable login; "cli": the Cursor CLI's login,
    # which is only ever read.
    kind: str
    path: Optional[Path] = None
    expected_access_token: Optional[str] = None


@dataclass
class CursorCredentials:
    access_token: Optional[str]
    refresh_token: Optional[str]
    source: CursorCredentialSource


@dataclass(frozen=True)
class SealedEditorLogin:
    """The editor is signed in, but its login is sealed and there is no CLI login."""


def is_sealed(value: Optional[str]) -> bool:
    return bool(value) and value.startswith(SEALED_VALUE_PREFIX)


class CursorAuthStore:
    def __init__(
        self,
        environment: Optional[LoginShellEnvironment] = None,
        sqlite_store: Optional[SQLiteStateStore] = None,
        secret_store: Optional[SecretToolStore] = None,
        now: Optional[Callable[[], datetime]] = None,
    ):
        self.environment = environment or LoginShellEnvironment()
        self.sqlite = sqlite_store or SQLiteStateStore()
        self.secrets = secret_store or SecretToolStore()
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _config_root(self) -> Path:
        configured = self.environment.value("XDG_CONFIG_HOME")
        return Path(configured).expanduser() if configured else Path.home() / ".config"

    def database_paths(self) -> list[Path]:
        return [
            self._config_root() / "Cursor" / "User" / "globalStorage" / "state.vscdb",
            Path.home() / ".cursor" / "User" / "globalStorage" / "state.vscdb",
        ]

    def cli_auth_paths(self) -> list[Path]:
        return [
            self._config_root() / "cursor" / "auth.json",
            Path.home() / ".cursor" / "auth.json",
        ]

    def token_cache(self) -> DerivedTokenCache:
        return DerivedTokenCache(
            cache_directory(self.environment.value("XDG_CACHE_HOME")) / "cursor-cli-auth.json"
        )

    def load(self) -> CursorCredentials | SealedEditorLogin | None:
        editor_path, editor_access, editor_refresh = self._editor_login()
        # One sealed value means Cursor seals this login. The other is not
        # used alone: a refreshed token would be written back unsealed.
        sealed = is_sealed(editor_access) or is_sealed(editor_refresh)
        sqlite_access = None if sealed else editor_access
        sqlite_refresh = None if sealed else editor_refresh
        cli_access, cli_refresh, cli_path = self._cli_login()

        if editor_path is not None and (sqlite_access or sqlite_refresh):
            membership = (self.sqlite.read(editor_path, MEMBERSHIP_KEY) or "").lower()
            sqlite_subject = self._subject(sqlite_access)
            cli_subject = self._subject(cli_access)
            if (
                membership == "free"
                and sqlite_subject
                and cli_subject
                and sqlite_subject != cli_subject
                and (cli_access or cli_refresh)
            ):
                return CursorCredentials(
                    cli_access,
                    cli_refresh,
                    CursorCredentialSource("cli", cli_path),
                )
            return CursorCredentials(
                sqlite_access,
                sqlite_refresh,
                CursorCredentialSource("sqlite", editor_path, sqlite_access),
            )
        if cli_access or cli_refresh:
            return CursorCredentials(
                cli_access,
                cli_refresh,
                CursorCredentialSource("cli", cli_path),
            )
        return SealedEditorLogin() if sealed else None

    def _editor_login(self) -> tuple[Optional[Path], Optional[str], Optional[str]]:
        for path in self.database_paths():
            access = non_empty(self.sqlite.read(path, ACCESS_KEY))
            refresh = non_empty(self.sqlite.read(path, REFRESH_KEY))
            if access is not None or refresh is not None:
                return path, access, refresh
        return None, None, None

    def _cli_login(self) -> tuple[Optional[str], Optional[str], Optional[Path]]:
        for path in self.cli_auth_paths():
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                continue
            access, refresh = self._tokens(document)
            if access or refresh:
                return access, refresh, path
        access = non_empty(self.secrets.lookup(ACCESS_SERVICE))
        refresh = non_empty(self.secrets.lookup(REFRESH_SERVICE))
        return access, refresh, None

    @staticmethod
    def _tokens(document: Any) -> tuple[Optional[str], Optional[str]]:
        if not isinstance(document, dict):
            return None, None
        access = next((
            value for key in ("accessToken", "access_token")
            if (value := non_empty(document.get(key)))
        ), None)
        refresh = next((
            value for key in ("refreshToken", "refresh_token")
            if (value := non_empty(document.get(key)))
        ), None)
        if is_sealed(access) or is_sealed(refresh):
            return None, None
        return access, refresh

    def needs_refresh(self, access_token: Optional[str]) -> bool:
        expiration = jwt_expiration(access_token or "")
        return expiration is None or (expiration - self._utc_now()).total_seconds() <= 300

    def save_editor_access_token(self, credentials: CursorCredentials, token: str) -> bool:
        """Writes a renewed access token back beside the editor's readable login."""
        source = credentials.source
        if source.kind != "sqlite" or source.path is None:
            return False
        return self.sqlite.compare_and_swap(
            source.path,
            ACCESS_KEY,
            expected=source.expected_access_token,
            value=token,
        )

    @staticmethod
    def _subject(token: Optional[str]) -> Optional[str]:
        body = jwt_payload(token or "")
        return non_empty(body.get("sub")) if body else None

    def _utc_now(self) -> datetime:
        value = self._now()
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )


def _expired_session(source: CursorCredentialSource) -> ProviderUsage:
    # Signing in to the editor again does not renew the Cursor CLI's login,
    # so an expired CLI session names the command that does.
    message = (
        "Cursor CLI session expired. Run `agent login`."
        if source.kind == "cli"
        else "Cursor session expired. Sign in again."
    )
    return unauthenticated(PROVIDER_ID, DISPLAY, ICON, message)


class CursorProvider:
    id = PROVIDER_ID
    display_name = DISPLAY

    def __init__(
        self,
        auth_store: Optional[CursorAuthStore] = None,
        poster: Callable[..., HttpResponse] = http_post_json,
        now: Optional[Callable[[], datetime]] = None,
    ):
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._auth = auth_store or CursorAuthStore(now=self._now)
        self._post = poster

    def is_configured(self) -> bool:
        return isinstance(self._auth.load(), CursorCredentials)

    def fetch(self) -> ProviderUsage:
        credentials = self._auth.load()
        if isinstance(credentials, SealedEditorLogin):
            return unauthenticated(PROVIDER_ID, DISPLAY, ICON, SEALED_MESSAGE)
        if credentials is None:
            return unauthenticated(PROVIDER_ID, DISPLAY, ICON, SIGN_IN_MESSAGE)

        if credentials.source.kind == "cli" and self._auth.needs_refresh(credentials.access_token):
            renewed = self._auth.token_cache().load(credentials.refresh_token, self._utc_now())
            if renewed is not None:
                credentials.access_token = renewed
        if self._auth.needs_refresh(credentials.access_token):
            failure = self._refresh(credentials)
            if failure is not None:
                return failure
        token = non_empty(credentials.access_token)
        if token is None:
            return _expired_session(credentials.source)

        response = self._request(USAGE_URL, token)
        if isinstance(response, ProviderUsage):
            return response
        if response.status in (401, 403):
            failure = self._refresh(credentials)
            if failure is not None:
                return failure
            token = credentials.access_token or ""
            response = self._request(USAGE_URL, token)
            if isinstance(response, ProviderUsage):
                return response
        if response.status in (401, 403):
            return _expired_session(credentials.source)
        if response.status == 429:
            return rate_limited(
                PROVIDER_ID, DISPLAY, ICON,
                "Cursor is rate limited. Try again later.",
                retry_datetime(response.header("retry-after"), self._utc_now()),
            )
        plan = self._request(PLAN_URL, token)
        plan_response = plan if isinstance(plan, HttpResponse) else None
        return self.map(response, plan_response, self._utc_now())

    def _request(self, url: str, token: str) -> HttpResponse | ProviderUsage:
        try:
            return self._post(
                url,
                {},
                {
                    "Authorization": f"Bearer {token}",
                    "Connect-Protocol-Version": "1",
                },
            )
        except Exception:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Cursor could not be reached.",
                FailureKind.TRANSIENT,
            )

    def _refresh(self, credentials: CursorCredentials) -> Optional[ProviderUsage]:
        refresh_token = non_empty(credentials.refresh_token)
        if refresh_token is None:
            return _expired_session(credentials.source)
        try:
            response = self._post(
                REFRESH_URL,
                {
                    "grant_type": "refresh_token",
                    "client_id": CLIENT_ID,
                    "refresh_token": refresh_token,
                },
                {},
            )
        except Exception:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Cursor could not refresh its session.",
                FailureKind.TRANSIENT,
            )
        try:
            body = response.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        token = non_empty(body.get("access_token")) if isinstance(body, dict) else None
        if (
            not 200 <= response.status < 300
            or not token
            or (isinstance(body, dict) and body.get("shouldLogout") is True)
        ):
            return _expired_session(credentials.source)
        if credentials.source.kind == "sqlite":
            if not self._auth.save_editor_access_token(credentials, token):
                return errored(
                    PROVIDER_ID, DISPLAY, ICON,
                    "Cursor session could not be saved.",
                    FailureKind.STORAGE,
                )
            credentials.source = CursorCredentialSource(
                credentials.source.kind,
                credentials.source.path,
                token,
            )
        else:
            # The CLI's own login is only read. Its renewed token is kept in
            # AI Usage's private cache for as long as that refresh token is
            # the stored one; Cursor's answer carries no new refresh token.
            expiration = jwt_expiration(token) or (self._utc_now() + timedelta(hours=1))
            self._auth.token_cache().store(token, expiration, refresh_token)
        credentials.access_token = token
        return None

    def _utc_now(self) -> datetime:
        value = self._now()
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )

    @staticmethod
    def map(
        usage: HttpResponse,
        plan_response: Optional[HttpResponse],
        now: datetime,
    ) -> ProviderUsage:
        if not 200 <= usage.status < 300:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                f"Cursor usage request failed ({usage.status}).",
                FailureKind.TRANSIENT if usage.status >= 500 else FailureKind.INVALID_RESPONSE,
            )
        try:
            body = usage.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        plan_usage = body.get("planUsage") if isinstance(body, dict) else None
        if isinstance(body, dict) and body.get("enabled") is False:
            return unauthenticated(
                PROVIDER_ID, DISPLAY, ICON,
                "No active Cursor subscription.",
            )
        if not isinstance(plan_usage, dict):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Cursor quota response changed.",
                FailureKind.INVALID_RESPONSE,
            )
        reset = provider_datetime(body.get("billingCycleEnd"))
        start = provider_datetime(body.get("billingCycleStart")) or month_start(reset)
        values: list[tuple[str, str, Optional[float]]] = [
            ("total_usage", "Total Usage", number(plan_usage.get("totalPercentUsed"))),
            ("auto_usage", "Auto Usage", number(plan_usage.get("autoPercentUsed"))),
            ("api_usage", "API Usage", number(plan_usage.get("apiPercentUsed"))),
        ]
        if values[0][2] is None:
            limit = number(plan_usage.get("limit"))
            if limit is not None and limit > 0:
                spent = number(plan_usage.get("totalSpend"))
                if spent is None:
                    remaining = number(plan_usage.get("remaining"))
                    spent = limit - (remaining if remaining is not None else limit)
                values[0] = ("total_usage", "Total Usage", spent / limit * 100)
        windows = [
            UsageWindow(caption, kind, clamp_percent(value), reset, start)
            for kind, caption, value in values
            if value is not None
        ]
        if not windows:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Cursor quota response changed.",
                FailureKind.INVALID_RESPONSE,
            )
        plan = None
        if plan_response is not None and 200 <= plan_response.status < 300:
            try:
                plan_body = plan_response.json()
                info = plan_body.get("planInfo") if isinstance(plan_body, dict) else None
                plan = non_empty(info.get("planName")) if isinstance(info, dict) else None
            except (ValueError, UnicodeDecodeError):
                pass
        return ProviderUsage(
            provider_id=PROVIDER_ID,
            display_name=DISPLAY,
            icon=ICON,
            plan=plan,
            status=ProviderStatus.OK,
            error_message=None,
            windows=windows,
            billing_usage=on_demand_usage(body.get("spendLimitUsage")),
            last_updated=now,
        )


def on_demand_usage(spend: Any) -> Optional[BillingUsage]:
    """Cursor's on-demand usage beyond the plan, reported in cents.

    A team's shared pool is not the member's own limit, so only a personal
    limit, or personal spend without one, is shown.
    """
    if not isinstance(spend, dict):
        return None
    individual_limit = number(spend.get("individualLimit"))
    limit_type = (non_empty(spend.get("limitType")) or "").lower()
    pooled_limit = number(spend.get("pooledLimit")) or 0
    if individual_limit is None and (limit_type == "team" or pooled_limit > 0):
        return None
    limit = individual_limit or 0
    remaining = number(spend.get("individualRemaining")) or 0
    reported = [
        value
        for value in (number(spend.get("individualUsed")), number(spend.get("totalSpend")))
        if value is not None
    ]
    spent = next((value for value in reported if value > 0), max(0, limit - remaining))
    if limit > 0:
        return BillingUsage.bounded_spend(cents_to_dollars(spent), cents_to_dollars(limit))
    if spent <= 0:
        return None
    return BillingUsage.unbounded_spend(cents_to_dollars(spent))
