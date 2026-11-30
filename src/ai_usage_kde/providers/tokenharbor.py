"""Token Harbor's weekly allowance.

AI Usage never asks for a Token Harbor key. It reuses the one `tokenharbor
connect` already saved, `TOKENHARBOR_API_KEY` from the login shell, or the key
Claude Code is pointed at Token Harbor with, and sends it only to Token
Harbor's documented allowance endpoint.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from ..core.environment import LoginShellEnvironment
from ..core.http import HttpResponse, http_get
from ..core.model import FailureKind, ProviderStatus, ProviderUsage, UsageWindow
from ..core.parsing import (
    clamp_percent,
    non_empty,
    number,
    provider_datetime,
    retry_datetime,
    window_start,
)
from .base import errored, rate_limited, unauthenticated
from .zai import claude_settings_paths, read_json


PROVIDER_ID = "tokenharbor"
DISPLAY = "Token Harbor"
ICON = "provider-tokenharbor.svg"
USAGE_URL = "https://tokenharbor.ai/api/cli/free-tier"
ENVIRONMENT_NAME = "TOKENHARBOR_API_KEY"
REJECTED_MESSAGE = "Token Harbor rejected the API key."


@dataclass(frozen=True)
class TokenHarborCredential:
    api_key: str
    source: str


def is_token_harbor_url(value: Optional[str]) -> bool:
    if not value:
        return False
    host = (urlparse(value.strip()).hostname or "").lower()
    return host == "tokenharbor.ai" or host.endswith(".tokenharbor.ai")


class TokenHarborAuthStore:
    def __init__(self, environment: Optional[LoginShellEnvironment] = None):
        self.environment = environment or LoginShellEnvironment()

    @staticmethod
    def config_path() -> Path:
        return Path.home() / ".tokenharbor" / "config.json"

    def load_credential(self) -> Optional[TokenHarborCredential]:
        if key := non_empty(self.environment.value(ENVIRONMENT_NAME)):
            return TokenHarborCredential(key, "environment")
        config = read_json(self.config_path())
        if config and (key := non_empty(config.get("key"))):
            return TokenHarborCredential(key, "tokenharbor")
        for path in claude_settings_paths(self.environment):
            root = read_json(path)
            env = root.get("env") if root else None
            if not isinstance(env, dict) or not is_token_harbor_url(
                non_empty(env.get("ANTHROPIC_BASE_URL"))
            ):
                continue
            key = non_empty(env.get("ANTHROPIC_AUTH_TOKEN")) or non_empty(env.get("ANTHROPIC_API_KEY"))
            if key:
                return TokenHarborCredential(key, "claude_code_settings")
        return None


class TokenHarborProvider:
    id = PROVIDER_ID
    display_name = DISPLAY

    def __init__(
        self,
        auth_store: Optional[TokenHarborAuthStore] = None,
        getter: Callable[..., HttpResponse] = http_get,
        now: Optional[Callable[[], datetime]] = None,
    ):
        self._auth = auth_store or TokenHarborAuthStore()
        self._get = getter
        self._now = now or (lambda: datetime.now(timezone.utc))

    def is_configured(self) -> bool:
        return self._auth.load_credential() is not None

    def fetch(self) -> ProviderUsage:
        credential = self._auth.load_credential()
        if credential is None:
            return unauthenticated(
                PROVIDER_ID, DISPLAY, ICON,
                "No Token Harbor key found. Run `tokenharbor connect`.",
            )
        try:
            response = self._get(
                USAGE_URL,
                {
                    "Authorization": f"Bearer {credential.api_key}",
                    "Accept": "application/json",
                    "User-Agent": "AIUsage",
                },
            )
        except Exception:
            return errored(PROVIDER_ID, DISPLAY, ICON, "Token Harbor could not be reached.")
        if response.status == 403 and _error_code(response) == "email_verification_required":
            return unauthenticated(
                PROVIDER_ID, DISPLAY, ICON,
                "Verify your Token Harbor email to read its usage.",
            )
        if response.status in (401, 403):
            return unauthenticated(PROVIDER_ID, DISPLAY, ICON, REJECTED_MESSAGE)
        if response.status == 429:
            return rate_limited(
                PROVIDER_ID, DISPLAY, ICON,
                "Token Harbor is rate limited. Try again later.",
                retry_datetime(response.header("retry-after"), self._utc_now()),
            )
        return self.map(response, self._utc_now())

    @staticmethod
    def map(response: HttpResponse, now: datetime) -> ProviderUsage:
        if not 200 <= response.status < 300:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                f"Token Harbor usage request failed ({response.status}).",
                FailureKind.TRANSIENT if response.status >= 500 else FailureKind.INVALID_RESPONSE,
            )
        try:
            body = response.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Token Harbor returned unreadable usage data.",
                FailureKind.INVALID_RESPONSE,
            )
        # A Pass has its own allowance; without one, the free models' weekly
        # allowance is the limit that applies.
        on_plan = body.get("on_plan") is True
        used = number(body.get("plan_used_pct" if on_plan else "used_pct"))
        exhausted = body.get("plan_exhausted" if on_plan else "exhausted") is True
        if used is None and exhausted:
            used = 100.0
        if used is None:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Token Harbor usage response changed.",
                FailureKind.INVALID_RESPONSE,
            )
        reset = provider_datetime(body.get("reset_at"))
        start = provider_datetime(body.get("period_started_at")) or window_start(
            reset, timedelta(days=7)
        )
        plan = non_empty(body.get("plan_name")) if on_plan else "Pay as you go"
        return ProviderUsage(
            provider_id=PROVIDER_ID,
            display_name=DISPLAY,
            icon=ICON,
            plan=plan,
            status=ProviderStatus.OK,
            error_message=None,
            windows=[UsageWindow("Weekly", "weekly", clamp_percent(used), reset, start)],
            last_updated=now,
        )

    def _utc_now(self) -> datetime:
        value = self._now()
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )


def _error_code(response: HttpResponse) -> Optional[str]:
    try:
        body = response.json()
    except (ValueError, UnicodeDecodeError):
        return None
    return non_empty(body.get("error")) if isinstance(body, dict) else None
