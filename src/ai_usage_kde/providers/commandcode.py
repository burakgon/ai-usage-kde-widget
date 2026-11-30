"""Command Code's rolling five-hour and weekly limits.

The Command Code CLI keeps a long-lived API key in `~/.commandcode/auth.json`
after `cmd login`; `COMMAND_CODE_API_KEY` overrides it. The key is sent only
to Command Code's own API, the same endpoints the CLI's `/usage` reads.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..core.environment import LoginShellEnvironment
from ..core.http import HttpResponse, http_get
from ..core.model import FailureKind, ProviderStatus, ProviderUsage, UsageWindow
from ..core.parsing import (
    clamp_percent,
    non_empty,
    number,
    provider_datetime,
    retry_datetime,
    title_case_identifier,
    window_start,
)
from .base import errored, rate_limited, unauthenticated


PROVIDER_ID = "commandcode"
DISPLAY = "Command Code"
ICON = "provider-commandcode.svg"
API_BASE = "https://api.commandcode.ai"
WHOAMI_PATH = "/alpha/whoami"
CREDITS_PATH = "/alpha/billing/credits"
ENVIRONMENT_NAME = "COMMAND_CODE_API_KEY"
REJECTED_MESSAGE = "Command Code rejected its login. Run `cmd login`."
_WINDOWS = (
    ("fiveHour", "session", "Session", timedelta(hours=5)),
    ("weekly", "weekly", "Weekly", timedelta(days=7)),
)


class CommandCodeAuthStore:
    def __init__(self, environment: Optional[LoginShellEnvironment] = None):
        self.environment = environment or LoginShellEnvironment()

    @staticmethod
    def auth_path() -> Path:
        return Path.home() / ".commandcode" / "auth.json"

    def load_api_key(self) -> Optional[str]:
        if key := non_empty(self.environment.value(ENVIRONMENT_NAME)):
            return key
        try:
            document = json.loads(self.auth_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        return non_empty(document.get("apiKey")) if isinstance(document, dict) else None


class CommandCodeProvider:
    id = PROVIDER_ID
    display_name = DISPLAY

    def __init__(
        self,
        auth_store: Optional[CommandCodeAuthStore] = None,
        getter: Callable[..., HttpResponse] = http_get,
        now: Optional[Callable[[], datetime]] = None,
    ):
        self._auth = auth_store or CommandCodeAuthStore()
        self._get = getter
        self._now = now or (lambda: datetime.now(timezone.utc))

    def is_configured(self) -> bool:
        return self._auth.load_api_key() is not None

    def fetch(self) -> ProviderUsage:
        api_key = self._auth.load_api_key()
        if api_key is None:
            return unauthenticated(
                PROVIDER_ID, DISPLAY, ICON,
                "Not logged in. Run `cmd login`.",
            )
        whoami = self._request(f"{WHOAMI_PATH}?limits=1", api_key)
        if isinstance(whoami, ProviderUsage):
            return whoami
        if failure := self._failure(whoami):
            return failure
        organization = None
        if 200 <= whoami.status < 300:
            try:
                body = whoami.json()
            except (ValueError, UnicodeDecodeError):
                body = None
            org = body.get("org") if isinstance(body, dict) else None
            organization = non_empty(org.get("id")) if isinstance(org, dict) else None
        path = CREDITS_PATH
        if organization:
            path += "?" + urllib.parse.urlencode({"orgId": organization})
        credits = self._request(path, api_key)
        if isinstance(credits, ProviderUsage):
            return credits
        if failure := self._failure(credits):
            return failure
        return self.map(credits, self._utc_now())

    def _request(self, path: str, api_key: str) -> HttpResponse | ProviderUsage:
        try:
            return self._get(
                API_BASE + path,
                {
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json",
                    "User-Agent": "AIUsage",
                },
            )
        except Exception:
            return errored(PROVIDER_ID, DISPLAY, ICON, "Command Code could not be reached.")

    def _failure(self, response: HttpResponse) -> Optional[ProviderUsage]:
        if response.status in (401, 403):
            return unauthenticated(PROVIDER_ID, DISPLAY, ICON, REJECTED_MESSAGE)
        if response.status == 429:
            return rate_limited(
                PROVIDER_ID, DISPLAY, ICON,
                "Command Code is rate limited. Try again later.",
                retry_datetime(response.header("retry-after"), self._utc_now()),
            )
        if response.status >= 500:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                f"Command Code usage request failed ({response.status}).",
            )
        return None

    @staticmethod
    def map(response: HttpResponse, now: datetime) -> ProviderUsage:
        if not 200 <= response.status < 300:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                f"Command Code usage request failed ({response.status}).",
                FailureKind.TRANSIENT if response.status >= 500 else FailureKind.INVALID_RESPONSE,
            )
        try:
            body = response.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Command Code returned unreadable usage data.",
                FailureKind.INVALID_RESPONSE,
            )
        limits = body.get("windowLimits")
        if limits is not None and not isinstance(limits, dict):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Command Code usage response changed.",
                FailureKind.INVALID_RESPONSE,
            )
        windows: list[UsageWindow] = []
        for key, kind, caption, length in _WINDOWS:
            window = _window(limits.get(key) if limits else None, kind, caption, length)
            if window is not None:
                windows.append(window)
        credits = body.get("credits")
        plan = non_empty(credits.get("planId")) if isinstance(credits, dict) else None
        return ProviderUsage(
            provider_id=PROVIDER_ID,
            display_name=DISPLAY,
            icon=ICON,
            plan=title_case_identifier(plan) if plan else None,
            status=ProviderStatus.OK,
            error_message=None,
            windows=windows,
            last_updated=now,
        )

    def _utc_now(self) -> datetime:
        value = self._now()
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )


def _window(value: Any, kind: str, caption: str, length: timedelta) -> Optional[UsageWindow]:
    """A rolling limit measured in usage spent against its cap."""
    if not isinstance(value, dict):
        return None
    used = number(value.get("used"))
    cap = number(value.get("cap"))
    if used is None or cap is None or cap <= 0:
        return None
    reset = provider_datetime(value.get("resetAt"))
    return UsageWindow(
        caption,
        kind,
        clamp_percent(used / cap * 100),
        reset,
        window_start(reset, length),
    )
