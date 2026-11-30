"""Z.ai GLM Coding Plan session, weekly, and web search limits.

AI Usage never asks for a Z.ai key. It reuses the first GLM Coding Plan key
another local tool already holds, and sends it only to its own platform.
"""

from __future__ import annotations

import json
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
    title_case_identifier,
    window_start,
)
from .base import errored, rate_limited, unauthenticated


PROVIDER_ID = "zai"
DISPLAY = "Z.ai"
ICON = "provider-zai.svg"
INTERNATIONAL_BASE = "https://api.z.ai"
# Keys issued on Zhipu's mainland China platform.
CHINA_BASE = "https://open.bigmodel.cn"
QUOTA_PATH = "/api/monitor/usage/quota/limit"
ENVIRONMENT_NAME = "ZAI_API_KEY"
OPENCODE_PROVIDERS = (
    ("zai-coding-plan", INTERNATIONAL_BASE),
    ("zai", INTERNATIONAL_BASE),
    ("zhipuai-coding-plan", CHINA_BASE),
    ("zhipuai", CHINA_BASE),
)
_HOUR = 3600.0
_DAY = 24 * _HOUR
_UNIT_SECONDS = {3: _HOUR, 4: _DAY, 6: 7 * _DAY, 5: 30 * _DAY}
_ORDER = ("session", "daily", "weekly", "web_searches")
_CAPTIONS = {
    "session": "Session",
    "daily": "Daily",
    "weekly": "Weekly",
    "web_searches": "Web Searches",
}


@dataclass(frozen=True)
class ZAICredential:
    api_key: str
    base_url: str
    source: str


def platform_base_url(value: Optional[str]) -> Optional[str]:
    """The Z.ai platform an Anthropic-compatible base URL belongs to."""
    if not value:
        return None
    host = (urlparse(value.strip()).hostname or "").lower()
    if host == "api.z.ai" or host.endswith(".z.ai"):
        return INTERNATIONAL_BASE
    if host == "open.bigmodel.cn" or host.endswith(".bigmodel.cn"):
        return CHINA_BASE
    return None


def claude_settings_paths(environment: LoginShellEnvironment) -> list[Path]:
    directories = []
    if override := environment.value("CLAUDE_CONFIG_DIR"):
        directories.append(Path(override).expanduser())
    directories.append(Path.home() / ".claude")
    return [directory / "settings.json" for directory in dict.fromkeys(directories)]


def read_json(path: Path) -> Optional[dict]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


class ZAIAuthStore:
    def __init__(self, environment: Optional[LoginShellEnvironment] = None):
        self.environment = environment or LoginShellEnvironment()

    def opencode_auth_path(self) -> Path:
        configured = self.environment.value("XDG_DATA_HOME")
        root = Path(configured).expanduser() if configured else Path.home() / ".local" / "share"
        return root / "opencode" / "auth.json"

    def load_credential(self) -> Optional[ZAICredential]:
        if key := non_empty(self.environment.value(ENVIRONMENT_NAME)):
            return ZAICredential(key, INTERNATIONAL_BASE, "environment")
        return self.load_claude_code_settings() or self.load_opencode()

    def load_claude_code_settings(self) -> Optional[ZAICredential]:
        """Claude Code pointed at the GLM Coding Plan, the setup Z.ai documents."""
        for path in claude_settings_paths(self.environment):
            root = read_json(path)
            env = root.get("env") if root else None
            if not isinstance(env, dict):
                continue
            base = platform_base_url(non_empty(env.get("ANTHROPIC_BASE_URL")))
            key = non_empty(env.get("ANTHROPIC_AUTH_TOKEN")) or non_empty(env.get("ANTHROPIC_API_KEY"))
            if base and key:
                return ZAICredential(key, base, "claude_code_settings")
        return None

    def load_opencode(self) -> Optional[ZAICredential]:
        root = read_json(self.opencode_auth_path())
        if root is None:
            return None
        for provider_id, base in OPENCODE_PROVIDERS:
            entry = root.get(provider_id)
            if isinstance(entry, dict) and (key := non_empty(entry.get("key"))):
                return ZAICredential(key, base, "opencode")
        return None


class ZAIProvider:
    id = PROVIDER_ID
    display_name = DISPLAY

    def __init__(
        self,
        auth_store: Optional[ZAIAuthStore] = None,
        getter: Callable[..., HttpResponse] = http_get,
        now: Optional[Callable[[], datetime]] = None,
    ):
        self._auth = auth_store or ZAIAuthStore()
        self._get = getter
        self._now = now or (lambda: datetime.now(timezone.utc))

    def is_configured(self) -> bool:
        return self._auth.load_credential() is not None

    def fetch(self) -> ProviderUsage:
        credential = self._auth.load_credential()
        if credential is None:
            return unauthenticated(
                PROVIDER_ID, DISPLAY, ICON,
                "No GLM Coding Plan key found in Claude Code or OpenCode.",
            )
        try:
            response = self._get(
                credential.base_url + QUOTA_PATH,
                {
                    "Authorization": f"Bearer {credential.api_key}",
                    "Accept": "application/json",
                    "User-Agent": "AIUsage",
                },
            )
        except Exception:
            return errored(PROVIDER_ID, DISPLAY, ICON, "Z.ai could not be reached.")
        if response.status in (401, 403):
            return unauthenticated(PROVIDER_ID, DISPLAY, ICON, "Z.ai rejected the API key.")
        if response.status == 429:
            return rate_limited(
                PROVIDER_ID, DISPLAY, ICON,
                "Z.ai is rate limited. Try again later.",
                retry_datetime(response.header("retry-after"), self._utc_now()),
            )
        return self.map(response, self._utc_now())

    @staticmethod
    def map(response: HttpResponse, now: datetime) -> ProviderUsage:
        if not 200 <= response.status < 300:
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                f"Z.ai usage request failed ({response.status}).",
                FailureKind.TRANSIENT if response.status >= 500 else FailureKind.INVALID_RESPONSE,
            )
        try:
            root = response.json()
        except (ValueError, UnicodeDecodeError):
            root = None
        if not isinstance(root, dict):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Z.ai returned unreadable usage data.",
                FailureKind.INVALID_RESPONSE,
            )
        if root.get("success") is False:
            message = non_empty(root.get("msg")) or ""
            if "coding plan" in message.lower():
                return errored(
                    PROVIDER_ID, DISPLAY, ICON,
                    "No active GLM Coding Plan on this Z.ai key.",
                    FailureKind.INVALID_RESPONSE,
                )
            if number(root.get("code")) == 401:
                return unauthenticated(PROVIDER_ID, DISPLAY, ICON, "Z.ai rejected the API key.")
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Z.ai usage is unavailable.",
                FailureKind.INVALID_RESPONSE,
            )
        container = root.get("data") if isinstance(root.get("data"), dict) else root
        limits = container.get("limits")
        if not isinstance(limits, list):
            return errored(
                PROVIDER_ID, DISPLAY, ICON,
                "Z.ai quota response changed.",
                FailureKind.INVALID_RESPONSE,
            )
        windows: list[UsageWindow] = []
        for limit in limits:
            window = _window(limit) if isinstance(limit, dict) else None
            if window is not None and all(existing.kind != window.kind for existing in windows):
                windows.append(window)
        windows.sort(key=lambda item: _ORDER.index(item.kind))
        level = non_empty(container.get("level"))
        return ProviderUsage(
            provider_id=PROVIDER_ID,
            display_name=DISPLAY,
            icon=ICON,
            plan=title_case_identifier(level) if level else None,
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


def _window(limit: dict) -> Optional[UsageWindow]:
    # Z.ai has used both `type` and `name` for a limit's identity.
    kind_name = non_empty(limit.get("type")) or non_empty(limit.get("name"))
    reset = provider_datetime(limit.get("nextResetTime"))
    if kind_name in ("CREDIT_LIMIT", "TOKENS_LIMIT"):
        shape = _token_window(limit)
        percent = number(limit.get("percentage"))
        if shape is None or percent is None:
            return None
        kind, length = shape
        return UsageWindow(
            _CAPTIONS[kind],
            kind,
            clamp_percent(percent),
            reset,
            window_start(reset, timedelta(seconds=length)),
        )
    if kind_name == "TIME_LIMIT":
        used = number(limit.get("currentValue"))
        total = number(limit.get("usage"))
        if used is None or total is None or total <= 0:
            return None
        return UsageWindow(
            _CAPTIONS["web_searches"],
            "web_searches",
            clamp_percent(used / total * 100),
            reset,
        )
    return None


def _token_window(limit: dict) -> Optional[tuple[str, float]]:
    """`unit` and `number` describe the window: unit 3 is hours, 4 days,
    6 weeks, and 5 months. A five-hour window is the session."""
    unit = number(limit.get("unit"))
    count = number(limit.get("number"))
    if unit is None or count is None or count <= 0:
        return None
    unit_seconds = _UNIT_SECONDS.get(int(unit)) if unit == int(unit) else None
    if unit_seconds is None:
        return None
    seconds = unit_seconds * count
    if seconds < _DAY:
        return "session", seconds
    if seconds < 7 * _DAY:
        return "daily", seconds
    if seconds < 28 * _DAY:
        return "weekly", seconds
    return None
