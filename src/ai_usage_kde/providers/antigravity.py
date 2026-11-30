"""Antigravity quota, read the way the Antigravity client reads it.

1. Google Cloud Code, with the hub client's User-Agent and metadata and the
   account's own Cloud project. This works while Antigravity is closed. The
   quota summary comes from the daily host first, because it holds the
   counters the Antigravity tools themselves show.
2. When Google refuses or cannot be reached, a running Antigravity app or
   `agy` CLI, which serves the same summary on its loopback listener.

`fetchAvailableModels` is deliberately not a source: it answers
`remainingFraction: 1` for every model even when most of the weekly quota is
gone, which would show a confident but false 100% left.
"""

from __future__ import annotations

import base64
import json
import math
import platform
import re
import shutil
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from ..core.auth import SecretToolStore
from ..core.environment import LoginShellEnvironment
from ..core.http import HttpResponse, http_post_form, http_post_json
from ..core.model import FailureKind, ProviderStatus, ProviderUsage, UsageWindow
from ..core.parsing import (
    non_empty,
    number,
    provider_datetime,
    retry_datetime,
    window_start,
)
from ..core.process import ProcInspector
from ..core.token_cache import DerivedTokenCache, cache_directory
from .base import errored, rate_limited, unauthenticated


PROVIDER_ID = "antigravity"
DISPLAY = "Antigravity"
ICON = "provider-antigravity.svg"
SECRET_SERVICE = "gemini"
SECRET_USERNAME = "antigravity"
PRODUCTION_BASE = "https://cloudcode-pa.googleapis.com"
DAILY_BASE = "https://daily-cloudcode-pa.googleapis.com"
# The plan and the project are read from production first.
CLOUD_BASES = (PRODUCTION_BASE, DAILY_BASE)
# The quota summary is read from the daily host first. Antigravity's usage is
# counted there, while production can answer with every window untouched:
# full, and resetting one whole window from now. Production only supplies the
# pools the daily host leaves out or declines to share; it never stands in for
# a daily host that is temporarily out.
SUMMARY_BASES = (DAILY_BASE, PRODUCTION_BASE)
SUMMARY_PATH = "/v1internal:retrieveUserQuotaSummary"
PLAN_PATH = "/v1internal:loadCodeAssist"
REFRESH_URL = "https://oauth2.googleapis.com/token"
# The `ClientMetadata` Antigravity sends. Without it `loadCodeAssist` returns
# only `allowedTiers`, so neither the plan nor the project can be read.
CODE_ASSIST_PAYLOAD = {
    "metadata": {
        "ideType": "ANTIGRAVITY",
        "platform": "PLATFORM_UNSPECIFIED",
        "pluginType": "GEMINI",
    }
}
LOCAL_SUMMARY_PATH = (
    "/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary"
)
LOCAL_METADATA = {
    "metadata": {
        "ideName": "antigravity",
        "extensionName": "antigravity",
        "ideVersion": "unknown",
        "locale": "en",
    }
}
CSRF_ENVIRONMENT_NAME = "ANTIGRAVITY_CSRF_TOKEN"
MAXIMUM_LOCAL_ENDPOINTS = 8
_APP_MARKERS = {"antigravity", "antigravity-ide"}

SHARED_POOL_KINDS = {
    "gemini-5h": "session",
    "gemini-weekly": "weekly",
    "3p-5h": "claude_pool",
    "3p-weekly": "claude_pool_weekly",
}
CAPTIONS = {
    "session": "Session",
    "weekly": "Weekly",
    "argon_weekly": "Argon Weekly",
    "claude_pool": "Claude",
    "claude_pool_weekly": "Claude Weekly",
}
ARGON_GROUP_NAME = "Gemini 4 Argon"
ARGON_BUCKET_IDS = {"gemini-argon-wtu-weekly", "gemini-argon-weekly"}
WINDOW_ORDER = ("session", "weekly", "argon_weekly", "claude_pool", "claude_pool_weekly")
PAID_TIER_PLANS = {
    "g1-pro-tier": "Google AI Pro",
    "g1-ultra-tier": "Google AI Ultra",
    "g1-ultra-lite-tier": "Google AI Ultra Lite",
}

EXPIRED_MESSAGE = "Antigravity session expired. Sign in again."
NOT_RENEWABLE_MESSAGE = (
    "Antigravity's session needs renewing. Open Antigravity or run `agy`."
)
DENIED_MESSAGE = (
    "Google doesn't share this account's quota. Open Antigravity or `agy` to read it."
)

_OAUTH_MODULE_MARKER = "platform/cloudCode/common/oauthClient.js"
_OAUTH_PAIR = re.compile(
    r"""["'](?P<client_id>\d+-[A-Za-z0-9_-]+"""
    r"""\.apps\.googleusercontent\.com)["']\s*,\s*"""
    r"""[A-Za-z_$][A-Za-z0-9_$]*\s*=\s*"""
    r"""["'](?P<client_secret>[A-Za-z0-9._~-]{16,})["']"""
)


def user_agent(machine: Optional[str] = None) -> str:
    """The Antigravity hub client's own identity.

    Google answers other callers without the Gemini quota group and without
    `paidTier`, and the IDE identity without the Argon group.
    """
    machine = (machine or platform.machine()).lower()
    architecture = "arm64" if machine in ("aarch64", "arm64") else "amd64"
    return (
        "antigravity/hub/2.24.0 (aidev_client; os_type=darwin; "
        f"arch={architecture})"
    )


@dataclass
class AntigravityCredentials:
    access_token: Optional[str]
    refresh_token: Optional[str]
    expires_at: Optional[datetime]


@dataclass(frozen=True)
class AntigravityOAuthClient:
    client_id: str
    client_secret: str


class AntigravityOAuthClientStore:
    """Resolve the installed IDE's public OAuth client metadata at runtime."""

    def __init__(
        self,
        environment: Optional[LoginShellEnvironment] = None,
        paths: Optional[tuple[Path, ...]] = None,
    ):
        self.environment = environment or LoginShellEnvironment()
        self.paths = paths
        self._loaded = False
        self._client: Optional[AntigravityOAuthClient] = None

    def load(self) -> Optional[AntigravityOAuthClient]:
        if self._loaded:
            return self._client
        self._loaded = True
        for path in self.paths or self._candidate_paths():
            try:
                source = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if client := self.parse(source):
                self._client = client
                break
        return self._client

    @staticmethod
    def parse(source: str) -> Optional[AntigravityOAuthClient]:
        marker = source.find(_OAUTH_MODULE_MARKER)
        if marker < 0:
            return None
        match = _OAUTH_PAIR.search(source, marker, marker + 16_384)
        if match is None:
            return None
        return AntigravityOAuthClient(
            match.group("client_id"),
            match.group("client_secret"),
        )

    def _candidate_paths(self) -> tuple[Path, ...]:
        roots = [
            Path("/opt/antigravity-ide"),
            Path("/opt/Antigravity"),
            Path("/opt/antigravity"),
            Path("/usr/share/antigravity-ide"),
            Path("/usr/share/antigravity"),
            Path("/usr/lib/antigravity-ide"),
            Path("/usr/lib64/antigravity-ide"),
            Path.home() / ".local/share/antigravity-ide",
        ]
        for name in ("antigravity-ide", "antigravity"):
            executable = shutil.which(name, path=self.environment.search_path())
            if executable:
                resolved = Path(executable).resolve()
                roots.extend((
                    resolved.parent,
                    resolved.parent.parent,
                    resolved.parent.parent / "share/antigravity-ide",
                    resolved.parent.parent / "share/antigravity",
                ))
        paths = [root / "resources/app/out/main.js" for root in roots]
        return tuple(dict.fromkeys(paths))


class AntigravityAuthStore:
    def __init__(
        self,
        environment: Optional[LoginShellEnvironment] = None,
        secret_store: Optional[SecretToolStore] = None,
        now: Optional[Callable[[], datetime]] = None,
    ):
        self.environment = environment or LoginShellEnvironment()
        self.secrets = secret_store or SecretToolStore()
        self._now = now or (lambda: datetime.now(timezone.utc))

    def cache_path(self) -> Path:
        return cache_directory(self.environment.value("XDG_CACHE_HOME")) / "antigravity-auth.json"

    def load(self) -> Optional[AntigravityCredentials]:
        raw = self.secrets.lookup(SECRET_SERVICE, SECRET_USERNAME)
        return self.decode(raw) if raw is not None else None

    def usable_access_token(self, credentials: AntigravityCredentials) -> Optional[str]:
        access = non_empty(credentials.access_token)
        if access and (
            credentials.expires_at is None
            or (credentials.expires_at - self._utc_now()).total_seconds() > 60
        ):
            return access
        return DerivedTokenCache(self.cache_path()).load(
            credentials.refresh_token,
            self._utc_now(),
        )

    def cache(self, access_token: str, expires_in: float, refresh_token: str) -> bool:
        return DerivedTokenCache(self.cache_path()).store(
            access_token,
            self._utc_now() + timedelta(seconds=expires_in),
            refresh_token,
        )

    @classmethod
    def decode(cls, raw: str) -> Optional[AntigravityCredentials]:
        text = raw.strip()
        prefix = "go-keyring-base64:"
        if text.startswith(prefix):
            try:
                text = base64.b64decode(text[len(prefix):]).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                return None
        if text.startswith("Bearer "):
            return AntigravityCredentials(non_empty(text[7:]), None, None)
        try:
            value = json.loads(text)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return AntigravityCredentials(non_empty(text), None, None)
        if isinstance(value, str):
            return AntigravityCredentials(non_empty(value), None, None)
        if not isinstance(value, dict):
            return None
        return cls._token_from(value)

    @classmethod
    def _token_from(cls, root: dict) -> Optional[AntigravityCredentials]:
        source = root.get("token") if isinstance(root.get("token"), dict) else root
        access = next((
            value for key in ("access_token", "accessToken", "id_token", "idToken")
            if (value := non_empty(source.get(key)))
        ), None)
        refresh = next((
            value for key in ("refresh_token", "refreshToken")
            if (value := non_empty(source.get(key)))
        ), None)
        expiration = next((
            value for key in ("expiry", "expires_at", "expiresAt")
            if (value := provider_datetime(source.get(key))) is not None
        ), None)
        if access or refresh:
            return AntigravityCredentials(access, refresh, expiration)
        for key in ("tokens", "oauth", "oauth2", "credentials", "auth"):
            if isinstance(root.get(key), dict):
                nested = cls._token_from(root[key])
                if nested:
                    return nested
        return None

    def _utc_now(self) -> datetime:
        value = self._now()
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )


# MARK: - Mapping


def summary_groups(body: Any) -> Optional[list[dict]]:
    if not isinstance(body, dict):
        return None
    container = body.get("response") if isinstance(body.get("response"), dict) else body
    groups = container.get("groups")
    if not isinstance(groups, list):
        return None
    return [group for group in groups if isinstance(group, dict)]


def _buckets(group: dict) -> list[dict]:
    buckets = group.get("buckets")
    return [bucket for bucket in buckets if isinstance(bucket, dict)] if isinstance(buckets, list) else []


def _window(kind: str, bucket: dict) -> Optional[UsageWindow]:
    remaining = number(bucket.get("remainingFraction"))
    if remaining is None:
        return None
    clamped = min(max(remaining, 0.0), 1.0)
    reset = provider_datetime(bucket.get("resetTime"))
    length = timedelta(hours=5) if kind in ("session", "claude_pool") else timedelta(days=7)
    return UsageWindow(
        CAPTIONS[kind],
        kind,
        float(math.floor((1 - clamped) * 100 + 0.5)),
        reset,
        window_start(reset, length),
    )


def _argon_window(groups: list[dict]) -> Optional[UsageWindow]:
    """The Argon weekly quota, only when exactly one enabled weekly bucket
    identifies it: the Argon group's weekly bucket, or a known Argon id."""
    candidates: dict[str, dict] = {}
    for group in groups:
        is_argon_group = group.get("displayName") == ARGON_GROUP_NAME
        for bucket in _buckets(group):
            identifier = non_empty(bucket.get("bucketId"))
            if identifier is None or identifier in SHARED_POOL_KINDS:
                continue
            is_weekly = bucket.get("window") == "weekly"
            if identifier in ARGON_BUCKET_IDS or (is_argon_group and is_weekly):
                candidates[identifier] = bucket
    if len(candidates) != 1:
        return None
    bucket = next(iter(candidates.values()))
    disabled = bucket.get("disabled")
    if disabled is not None and disabled is not False:
        return None
    return _window("argon_weekly", bucket)


def is_complete_summary(body: Any) -> bool:
    """Whether one body already holds every shared pool."""
    groups = summary_groups(body)
    if groups is None:
        return False
    usable = {
        identifier
        for group in groups
        if group.get("displayName") != ARGON_GROUP_NAME
        for bucket in _buckets(group)
        if number(bucket.get("remainingFraction")) is not None
        and (identifier := non_empty(bucket.get("bucketId"))) is not None
    }
    return all(identifier in usable for identifier in SHARED_POOL_KINDS)


def map_summary(
    bodies: Iterable[Any],
    plan: Optional[str],
    now: datetime,
) -> Optional[ProviderUsage]:
    """Merge one or more quota summaries by bucket id, first usable bucket
    winning, so the host that counts Antigravity's usage is listed first.

    Returns ``None`` only when no body is a quota summary at all. Buckets
    without a usable `remainingFraction` are dropped rather than reported as
    0% or 100%.
    """
    group_lists = [groups for body in bodies if (groups := summary_groups(body)) is not None]
    if not group_lists:
        return None
    windows: list[UsageWindow] = []
    for groups in group_lists:
        for group in groups:
            if group.get("displayName") == ARGON_GROUP_NAME:
                continue
            for bucket in _buckets(group):
                kind = SHARED_POOL_KINDS.get(non_empty(bucket.get("bucketId")) or "")
                if kind is None or any(window.kind == kind for window in windows):
                    continue
                if (window := _window(kind, bucket)) is not None:
                    windows.append(window)
    # Argon is judged per body: two hosts' Argon groups combined would read
    # as an ambiguous bucket.
    argon = next((window for groups in group_lists if (window := _argon_window(groups))), None)
    if argon is not None:
        windows.append(argon)
    windows.sort(key=lambda item: WINDOW_ORDER.index(item.kind))
    return ProviderUsage(
        provider_id=PROVIDER_ID,
        display_name=DISPLAY,
        icon=ICON,
        plan=plan,
        status=ProviderStatus.OK,
        error_message=None,
        windows=windows,
        last_updated=now,
    )


def plan_name(body: Any) -> Optional[str]:
    if not isinstance(body, dict):
        return None
    paid = body.get("paidTier") if isinstance(body.get("paidTier"), dict) else {}
    if (identifier := non_empty(paid.get("id"))) in PAID_TIER_PLANS:
        return PAID_TIER_PLANS[identifier]
    if name := non_empty(paid.get("name")):
        return _formatted_plan(name)
    current = body.get("currentTier") if isinstance(body.get("currentTier"), dict) else {}
    if non_empty(current.get("id")) == "free-tier":
        return "Free"
    name = non_empty(current.get("name"))
    # The free tier is simply named "Antigravity", which would only repeat
    # the provider name.
    if name is None or name.lower() == "antigravity":
        return None
    return _formatted_plan(name)


def project_id(body: Any) -> Optional[str]:
    return non_empty(body.get("cloudaicompanionProject")) if isinstance(body, dict) else None


def _formatted_plan(name: str) -> str:
    for tier in ("Ultra Lite", "Ultra", "Pro"):
        if tier.lower() in name.lower():
            return f"Google AI {tier}"
    return " ".join(word[:1].upper() + word[1:] for word in name.split())


# MARK: - Running Antigravity tools


@dataclass(frozen=True)
class LocalEndpoint:
    url: str
    csrf_token: Optional[str]


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """A loopback request never follows a redirect, so the CSRF token cannot
    be sent anywhere but the listener it was read for."""

    def redirect_request(self, *args, **kwargs):
        return None


def loopback_post(
    url: str,
    headers: dict[str, str],
    payload: dict,
    timeout: float = 4.0,
) -> HttpResponse:
    """POST to 127.0.0.1 only, trusting its self-signed certificate.

    Proxies are bypassed so the loopback request never leaves the machine.
    """
    if not url.startswith(("https://127.0.0.1:", "http://127.0.0.1:")):
        raise ValueError("Only loopback requests are allowed.")
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context),
        _RefuseRedirects(),
    )
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return HttpResponse(response.status, response.read(), {})
    except urllib.error.HTTPError as error:
        return HttpResponse(error.code, error.read() or b"", {})


class AntigravityLocalClient:
    """Reads the quota summary from a running Antigravity app or `agy` CLI.

    Both serve the same `RetrieveUserQuotaSummary` payload their quota screen
    renders, on a loopback listener guarded by a CSRF token.
    """

    def __init__(
        self,
        inspector: Optional[ProcInspector] = None,
        poster: Callable[..., HttpResponse] = loopback_post,
    ):
        self.inspector = inspector or ProcInspector()
        self._post = poster

    def summary(self) -> Optional[dict]:
        for endpoint in self.endpoints()[:MAXIMUM_LOCAL_ENDPOINTS]:
            headers = {
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
            }
            if endpoint.csrf_token:
                headers["X-Codeium-Csrf-Token"] = endpoint.csrf_token
            try:
                response = self._post(endpoint.url, headers, LOCAL_METADATA)
                body = response.json() if 200 <= response.status < 300 else None
            except Exception:
                continue
            if summary_groups(body) is not None:
                return body
        return None

    def endpoints(self) -> list[LocalEndpoint]:
        """Loopback endpoints of the running Antigravity app first, then `agy`."""
        processes = self.inspector.processes()
        endpoints: list[LocalEndpoint] = []
        for process in processes:
            if not is_language_server(process.executable_name):
                continue
            command_line = self.inspector.command_line(process.pid)
            if command_line is None or not belongs_to_antigravity(
                process.executable_path,
                command_line,
            ):
                continue
            csrf_token = command_line.value("--csrf_token")
            if not csrf_token:
                continue
            for port in self.inspector.listening_ports(process.pid):
                endpoints.extend(_endpoints(port, ("https", "http"), csrf_token))
            extension_port = command_line.value("--extension_server_port")
            if extension_port and extension_port.isdigit():
                endpoints.extend(_endpoints(int(extension_port), ("http",), csrf_token))
        for process in processes:
            if process.executable_name != "agy":
                continue
            ports = self.inspector.listening_ports(process.pid)
            if not ports:
                continue
            csrf_token = self._cli_csrf_token(process.pid)
            for port in ports:
                endpoints.extend(_endpoints(port, ("https", "http"), csrf_token))
        return list(dict.fromkeys(endpoints))

    def _cli_csrf_token(self, pid: int) -> Optional[str]:
        """`agy` hands its CSRF token to the processes it starts."""
        own = self.inspector.command_line(pid)
        if own is not None:
            token = own.value("--csrf_token") or own.environment_value(CSRF_ENVIRONMENT_NAME)
            if token:
                return token
        for child in self.inspector.children(pid):
            command_line = self.inspector.command_line(child)
            if command_line and (token := command_line.environment_value(CSRF_ENVIRONMENT_NAME)):
                return token
        return None


def is_language_server(name: str) -> bool:
    lowered = name.lower()
    return lowered == "language_server" or lowered.startswith("language_server_")


def belongs_to_antigravity(executable_path: str, command_line) -> bool:
    """Other Codeium-derived editors run a `language_server` too. Prefer the
    editor's own identity flags, then the Antigravity install path."""
    identities = [
        value.lower()
        for flag in ("--ide_name", "--override_ide_name", "--app_data_dir")
        if (value := command_line.value(flag))
    ]
    if identities:
        return any(identity in _APP_MARKERS for identity in identities)
    path = executable_path.lower()
    return "/antigravity.app/" in path or "/antigravity/" in path


def _endpoints(port: int, schemes: tuple[str, ...], csrf_token: Optional[str]) -> list[LocalEndpoint]:
    return [
        LocalEndpoint(f"{scheme}://127.0.0.1:{port}{LOCAL_SUMMARY_PATH}", csrf_token)
        for scheme in schemes
    ]


# MARK: - Provider


class _TokenRefused(Exception):
    pass


class AntigravityProvider:
    id = PROVIDER_ID
    display_name = DISPLAY

    def __init__(
        self,
        auth_store: Optional[AntigravityAuthStore] = None,
        oauth_client_store: Optional[AntigravityOAuthClientStore] = None,
        json_poster: Callable[..., HttpResponse] = http_post_json,
        form_poster: Callable[..., HttpResponse] = http_post_form,
        local_client: Optional[AntigravityLocalClient] = None,
        now: Optional[Callable[[], datetime]] = None,
    ):
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._auth = auth_store or AntigravityAuthStore(now=self._now)
        self._oauth = oauth_client_store or AntigravityOAuthClientStore(
            self._auth.environment
        )
        self._post_json = json_poster
        self._post_form = form_poster
        self._local = local_client or AntigravityLocalClient()
        self._plan: Optional[str] = None

    def is_configured(self) -> bool:
        return self._auth.load() is not None

    def fetch(self) -> ProviderUsage:
        credentials = self._auth.load()
        if credentials is None:
            cloud = unauthenticated(
                PROVIDER_ID, DISPLAY, ICON,
                "Not logged in. Sign in through Antigravity.",
            )
        else:
            try:
                cloud = self._cloud_snapshot(credentials)
            except Exception:
                cloud = errored(PROVIDER_ID, DISPLAY, ICON, "Antigravity could not be reached.")
            if cloud.status == ProviderStatus.OK:
                return cloud
        try:
            local = self._local.summary()
        except Exception:
            local = None
        if local is not None and (mapped := map_summary([local], self._plan, self._utc_now())):
            return mapped
        return cloud

    def _cloud_snapshot(self, credentials: AntigravityCredentials) -> ProviderUsage:
        renewal = non_empty(credentials.refresh_token)
        token = self._auth.usable_access_token(credentials)
        if token is None:
            if renewal is None:
                return unauthenticated(PROVIDER_ID, DISPLAY, ICON, EXPIRED_MESSAGE)
            token, failure = self._refreshed_token(renewal)
            renewal = None
            if failure is not None:
                return failure
        while True:
            try:
                return self._read_cloud(token)
            except _TokenRefused:
                # A refused token is renewed once; a second refusal is an
                # expired sign-in.
                if renewal is None:
                    return unauthenticated(PROVIDER_ID, DISPLAY, ICON, EXPIRED_MESSAGE)
                token, failure = self._refreshed_token(renewal)
                renewal = None
                if failure is not None:
                    return failure

    def _read_cloud(self, token: str) -> ProviderUsage:
        outcome, body = self._load_code_assist(token)
        project = None
        if outcome == "refused":
            raise _TokenRefused()
        if outcome == "success":
            self._plan = plan_name(body)
            project = project_id(body)
        outcome, result = self._quota_summary(token, project)
        if outcome == "success":
            mapped = map_summary(result, self._plan, self._utc_now())
            if mapped is None:
                return errored(
                    PROVIDER_ID, DISPLAY, ICON,
                    "Antigravity quota response changed.",
                    FailureKind.INVALID_RESPONSE,
                )
            return mapped
        if outcome == "refused":
            raise _TokenRefused()
        if outcome == "denied":
            return errored(PROVIDER_ID, DISPLAY, ICON, DENIED_MESSAGE, FailureKind.TRANSIENT)
        if outcome == "rate_limited":
            return rate_limited(
                PROVIDER_ID, DISPLAY, ICON,
                "Antigravity is rate limited. Try again later.",
                result,
            )
        return errored(PROVIDER_ID, DISPLAY, ICON, "Antigravity could not be reached.")

    def _cloud_post(self, url: str, token: str, payload: dict) -> Optional[HttpResponse]:
        try:
            return self._post_json(
                url,
                payload,
                {
                    "Accept": "application/json",
                    "Authorization": f"Bearer {token}",
                    "User-Agent": user_agent(),
                },
            )
        except Exception:
            return None

    def _load_code_assist(self, token: str) -> tuple[str, Any]:
        saw_refused = saw_denied = False
        for base in CLOUD_BASES:
            response = self._cloud_post(base + PLAN_PATH, token, CODE_ASSIST_PAYLOAD)
            if response is None:
                continue
            if 200 <= response.status < 300:
                try:
                    return "success", response.json()
                except (ValueError, UnicodeDecodeError):
                    return "success", None
            if response.status == 401:
                saw_refused = True
            elif response.status == 403:
                saw_denied = True
        if saw_refused:
            return "refused", None
        # `403`: the token is valid, but Code Assist isn't shared for this
        # account. The plan and project only refine the read.
        return ("denied" if saw_denied else "unavailable"), None

    def _quota_summary(self, token: str, project: Optional[str]) -> tuple[str, Any]:
        """Asks the daily host first and stops there when its answer already
        holds every shared pool; otherwise also asks production so the mapper
        can fill in what the daily host left out. When the daily host cannot
        answer at all, the read fails as temporary and the last reading
        stays, because production's untouched windows would replace it with
        a false 100% left."""
        payload = {"project": project} if project else {}
        now = self._utc_now()
        responses: list[HttpResponse] = []
        bodies: list[Any] = []
        for index, base in enumerate(SUMMARY_BASES):
            response = self._cloud_post(base + SUMMARY_PATH, token, payload)
            if index == 0:
                if response is None or response.status == 408 or response.status >= 500:
                    return "unavailable", None
                if response.status == 429:
                    return "rate_limited", retry_datetime(response.header("retry-after"), now)
            if response is None:
                continue
            responses.append(response)
            if 200 <= response.status < 300:
                try:
                    body = response.json()
                except (ValueError, UnicodeDecodeError):
                    body = None
                bodies.append(body)
                if index == 0 and is_complete_summary(body):
                    break
        if bodies:
            return "success", bodies
        if any(response.status == 401 for response in responses):
            return "refused", None
        # A 403 only means "Google does not share this account's quota" when
        # every host answered 403.
        if len(responses) == len(SUMMARY_BASES) and all(
            response.status == 403 for response in responses
        ):
            return "denied", None
        limited = next((response for response in responses if response.status == 429), None)
        if limited is not None:
            return "rate_limited", retry_datetime(limited.header("retry-after"), now)
        return "unavailable", None

    def _refreshed_token(self, refresh_token: str) -> tuple[Optional[str], Optional[ProviderUsage]]:
        client = self._oauth.load()
        if client is None:
            # The OAuth client ships inside Antigravity itself; without it
            # only Antigravity can renew the session.
            return None, unauthenticated(PROVIDER_ID, DISPLAY, ICON, NOT_RENEWABLE_MESSAGE)
        try:
            response = self._post_form(
                REFRESH_URL,
                [
                    ("client_id", client.client_id),
                    ("client_secret", client.client_secret),
                    ("refresh_token", refresh_token),
                    ("grant_type", "refresh_token"),
                ],
                {},
            )
        except Exception:
            response = None
        unavailable = errored(
            PROVIDER_ID, DISPLAY, ICON,
            "Antigravity could not renew its session.",
            FailureKind.TRANSIENT,
        )
        if response is None:
            return None, unavailable
        if 200 <= response.status < 300:
            try:
                body = response.json()
            except (ValueError, UnicodeDecodeError):
                body = None
            token = non_empty(body.get("access_token")) if isinstance(body, dict) else None
            if token is None:
                return None, unavailable
            expires_in = number(body.get("expires_in")) or 3600
            self._auth.cache(token, expires_in, refresh_token)
            return token, None
        if response.status in (408, 429) or response.status >= 500:
            return None, unavailable
        # The refresh token was revoked or expired.
        return None, unauthenticated(PROVIDER_ID, DISPLAY, ICON, EXPIRED_MESSAGE)

    def _utc_now(self) -> datetime:
        value = self._now()
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
