"""The reading other apps can show: AI Usage's shared file, on Linux.

With "Share with other apps" on, the helper saves what the widget shows to
``~/.local/state/ai-usage/usage.json`` after every refresh. It's the schema 1
document the AI Usage menu bar app writes on macOS, documented at
https://github.com/burakgon/ai-usage-menubar/blob/main/docs/sharing.md

The widget hands the helper its settings only, never a reading: other
accounts on the computer can see a program's command line. The helper starts
from nothing on every run, so the file itself carries the last good readings
forward, by the rules the widget applies in memory.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .. import __version__
from .catalog import METRICS, PROVIDER_IDS

SCHEMA = 1
APP_NAME = "AI Usage KDE"

# Names in the file are a public contract, written out here so renaming a
# metric in the widget can't change what other apps read. They're the names
# the macOS app writes.
LIMIT_IDS = {
    "session": "session",
    "weekly": "weekly",
    "daily": "daily",
    "sonnet": "sonnet",
    "fable": "fable",
    "spark": "sparkSession",
    "spark_weekly": "sparkWeekly",
    "total_usage": "totalUsage",
    "auto_usage": "autoUsage",
    "api_usage": "apiUsage",
    "credits": "credits",
    "chat": "chat",
    "completions": "completions",
    "claude_pool": "claudePool",
    "claude_pool_weekly": "claudePoolWeekly",
    "argon_weekly": "argonWeekly",
    "web_searches": "webSearches",
    "free_trial": "freeTrial",
}
_METRIC_FOR_LIMIT = {limit_id: metric_id for metric_id, limit_id in LIMIT_IDS.items()}

FAILURE_KINDS = {
    "authentication": "authentication",
    "transient": "temporary",
    "rate_limited": "rateLimited",
    "invalid_response": "unexpectedResponse",
    "storage": "storage",
}
# Failures after which the widget keeps showing the last reading, marked.
_KEEPS_LAST_READING = {"transient", "rate_limited", "invalid_response"}


def share_path(home: Optional[Path] = None) -> Path:
    """Always under the home folder, whatever ``XDG_STATE_HOME`` says, so a
    reader on another computer can find it from the home folder alone."""
    return (home or Path.home()) / ".local" / "state" / "ai-usage" / "usage.json"


@dataclass(frozen=True)
class ShareSettings:
    """What the widget shows, as it tells the helper."""

    # Tracked provider IDs, in the widget's order.
    order: tuple[str, ...] = ()
    # Each provider's metrics in the panel, by the widget's metric IDs.
    panel: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # "left" or "used".
    mode: str = "left"
    refresh_interval: int = 300

    @classmethod
    def from_arguments(
        cls,
        order: Optional[str],
        panel: Optional[str],
        mode: Optional[str],
        refresh_interval: Optional[int],
    ) -> "ShareSettings":
        """Reads the ``--share-*`` options. Unknown names are skipped rather
        than refused, so an older helper never fails a newer widget's refresh."""
        ids = [item.strip() for item in (order or "").split(",") if item.strip()]
        panels: dict[str, frozenset[str]] = {}
        for item in (panel or "").split(","):
            provider_id, _, metrics = item.strip().partition(":")
            if provider_id in PROVIDER_IDS:
                panels[provider_id] = frozenset(
                    metric for metric in metrics.split("+") if metric in METRICS
                )
        return cls(
            order=tuple(dict.fromkeys(item for item in ids if item in PROVIDER_IDS)),
            panel=panels,
            mode="used" if mode == "used" else "left",
            refresh_interval=max(int(refresh_interval or 300), 60),
        )


def document(
    settings: ShareSettings,
    now: datetime,
    previous: Optional[dict] = None,
    snapshot: Optional[dict] = None,
) -> dict:
    """The file's contents after a refresh (``snapshot``, the helper's own
    reading) or, without one, the previous reading again under ``settings``."""
    earlier = {
        entry["id"]: entry
        for entry in (previous or {}).get("providers") or []
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    if snapshot is not None:
        installed = set(snapshot.get("installed_provider_ids") or [])
        fresh = {
            result["provider_id"]: result
            for result in snapshot.get("providers") or []
            if isinstance(result, dict) and result.get("provider_id")
        }
        last_refresh: Optional[datetime] = now
    else:
        installed = set(earlier)
        fresh = {}
        last_refresh = _parse((previous or {}).get("lastRefreshAt"))

    providers = []
    for provider_id in settings.order:
        panel = settings.panel.get(provider_id, frozenset())
        if provider_id in fresh:
            providers.append(_merged(fresh[provider_id], earlier.get(provider_id), panel, now))
        elif provider_id in earlier and provider_id in installed:
            # Left out of this refresh, as during a rate-limit wait: the
            # widget keeps showing what it showed.
            providers.append(_carried(earlier[provider_id], panel, now))

    return {
        "schema": SCHEMA,
        "generatedAt": _iso(now),
        "app": {"name": APP_NAME, "version": __version__},
        "refreshIntervalSeconds": settings.refresh_interval,
        "lastRefreshAt": _iso(last_refresh),
        "displayMode": settings.mode,
        "providers": providers,
    }


def save(snapshot: dict, settings: ShareSettings, path: Optional[Path] = None) -> Path:
    """Saves a refresh's reading."""
    path = path or share_path()
    now = datetime.now(timezone.utc)
    write(document(settings, now, _since_boot(read(path)), snapshot), path)
    return path


def resave(settings: ShareSettings, path: Optional[Path] = None) -> bool:
    """Saves the last reading again: new settings, or a refresh that read
    nothing. Reads no login and makes no request. False with no reading since
    the computer started."""
    path = path or share_path()
    previous = _since_boot(read(path))
    if previous is None:
        return False
    write(document(settings, datetime.now(timezone.utc), previous), path)
    return True


def read(path: Optional[Path] = None) -> Optional[dict]:
    """The file's last reading, or None when there's no usable one."""
    path = path or share_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        return None
    if not isinstance(data.get("providers"), list):
        return None
    return data


def write(contents: dict, path: Optional[Path] = None) -> None:
    """Replaces the file whole, readable by this user only, so a reader never
    sees half of one."""
    path = path or share_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    text = json.dumps(contents, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    descriptor, temporary = tempfile.mkstemp(prefix=".usage-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def remove(path: Optional[Path] = None) -> bool:
    """Deletes the file. False when there was none."""
    path = path or share_path()
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


# MARK: - One provider


def _since_boot(previous: Optional[dict]) -> Optional[dict]:
    """The previous file, unless it was written before the computer last
    started. The widget starts out remembering nothing, so the file carries
    nothing over either: a tool rate-limited at the first refresh shows that,
    not the limits from before."""
    booted = _boot_time()
    if previous is None or booted is None:
        return previous
    written = _parse(previous.get("generatedAt"))
    return previous if written is not None and written >= booted else None


def _boot_time(stat: Path = Path("/proc/stat")) -> Optional[datetime]:
    """When the computer last started, from Linux's /proc/stat. None elsewhere."""
    try:
        with stat.open(encoding="ascii") as lines:
            for line in lines:
                if line.startswith("btime "):
                    return datetime.fromtimestamp(int(line.split()[1]), timezone.utc)
    except (OSError, ValueError, IndexError):
        return None
    return None


def _merged(result: dict, earlier: Optional[dict], panel: frozenset[str], now: datetime) -> dict:
    """A provider after this refresh, by the widget's rules."""
    if result.get("status") == "ok":
        return _reading(result, earlier, panel, now)
    failure = _failure(result)
    kind = result.get("failure_kind") or _kind_for_status(result.get("status"))
    if kind in _KEEPS_LAST_READING and earlier and earlier.get("status") in ("ok", "stale"):
        kept = _carried(earlier, panel, now)
        kept["status"] = "stale"
        kept["error"] = failure
        return kept
    return {
        "id": result["provider_id"],
        "name": _name(result),
        "plan": None,
        "status": "error",
        "fetchedAt": None,
        "error": failure,
        "limits": [],
        "extraUsage": None,
        "creditBalance": None,
        "resets": None,
    }


def _reading(result: dict, earlier: Optional[dict], panel: frozenset[str], now: datetime) -> dict:
    billing = result.get("billing_usage")
    billing = billing if isinstance(billing, dict) else None
    return {
        "id": result["provider_id"],
        "name": _name(result),
        "plan": result.get("plan"),
        "status": "ok",
        "fetchedAt": _iso(_parse(result.get("last_updated")) or now),
        "error": None,
        "limits": [_limit(window, panel) for window in result.get("windows") or []
                   if isinstance(window, dict)],
        "extraUsage": _extra_usage(billing),
        "creditBalance": _credit_balance(billing),
        "resets": _active(_resolved_resets(result, earlier), now),
    }


def _carried(entry: dict, panel: frozenset[str], now: datetime) -> dict:
    """An earlier entry under the current settings."""
    kept = dict(entry)
    kept["limits"] = [
        dict(limit, inMenuBar=_METRIC_FOR_LIMIT.get(limit.get("id"), limit.get("id")) in panel)
        for limit in entry.get("limits") or []
        if isinstance(limit, dict)
    ]
    kept["resets"] = _active(_resets_from_file(entry.get("resets")), now)
    return kept


def _limit(window: dict, panel: frozenset[str]) -> dict:
    metric_id = str(window.get("kind") or "")
    used = float(window.get("used_percent") or 0)
    metric = METRICS.get(metric_id)
    return {
        "id": LIMIT_IDS.get(metric_id) or _camel_case(metric_id),
        "title": metric.title if metric else str(window.get("caption") or metric_id),
        "usedPercent": used,
        "leftPercent": min(max(100 - used, 0), 100),
        "resetsAt": _iso(_parse(window.get("resets_at"))),
        "startsAt": _iso(_parse(window.get("starts_at"))),
        "runsOutAt": _iso(_parse(window.get("exhausts_at"))),
        "inMenuBar": metric_id in panel,
    }


def _failure(result: dict) -> dict:
    kind = result.get("failure_kind") or _kind_for_status(result.get("status"))
    return {
        "kind": FAILURE_KINDS.get(kind, "temporary"),
        "message": result.get("error_message") or f"{_name(result)} could not be refreshed.",
        "retryAt": _iso(_parse(result.get("retry_at"))),
    }


def _kind_for_status(status: Optional[str]) -> str:
    return {"unauthenticated": "authentication", "rate_limited": "rate_limited"}.get(
        status or "", "transient"
    )


def _name(result: dict) -> str:
    return str(result.get("display_name") or result.get("provider_id"))


def _extra_usage(billing: Optional[dict]) -> Optional[dict]:
    """Whole or null: readers print every field."""
    if not billing or billing.get("kind") not in ("bounded_spend", "unbounded_spend"):
        return None
    used = billing.get("used_amount")
    limit = billing.get("limit_amount") if billing.get("kind") == "bounded_spend" else None
    if used is None:
        return None
    return {
        "used": float(used),
        "limit": float(limit) if limit is not None else None,
        "currency": billing.get("currency_code") or "USD",
    }


def _credit_balance(billing: Optional[dict]) -> Optional[dict]:
    if not billing or billing.get("kind") != "flex_credit_balance":
        return None
    remaining, usd_value = billing.get("remaining_credits"), billing.get("usd_value")
    if remaining is None or usd_value is None:
        return None
    return {"remaining": int(remaining), "usdValue": float(usd_value)}


# MARK: - Banked resets


@dataclass(frozen=True)
class _Resets:
    available: int
    expirations: tuple[datetime, ...] = ()
    account: Optional[str] = None


def _resolved_resets(result: dict, earlier: Optional[dict]) -> Optional[_Resets]:
    """As the widget resolves them: Claude's from its last grants read,
    Codex's current count with the list's expirations while the two agree."""
    provider_id = result.get("provider_id")
    current = _resets_from_helper(result.get("resets"))
    detail = result.get("reset_detail") if isinstance(result.get("reset_detail"), dict) else {}
    prior = _resets_from_file((earlier or {}).get("resets"))
    if provider_id == "claude":
        if current is not None:
            return current
        if detail.get("source") == "claude_grants":
            return _resets_from_helper(detail.get("resets"))
        return prior
    if provider_id == "codex" and current is not None:
        if current.expirations:
            return current
        listed = (
            _resets_from_helper(detail.get("resets"))
            if detail.get("source") == "codex_list" else None
        )
        if (listed and listed.available == current.available
                and (listed.account is None or listed.account == current.account)):
            return _Resets(current.available, listed.expirations, current.account)
        # The file keeps no account, so a count that still matches is the
        # only check left for expirations from an earlier run.
        if prior and prior.available == current.available and prior.expirations:
            return _Resets(current.available, prior.expirations, current.account)
        return current
    return current


def _resets_from_helper(value) -> Optional[_Resets]:
    if not isinstance(value, dict):
        return None
    return _Resets(
        int(value.get("available_count") or 0),
        tuple(sorted(filter(None, (_parse(item) for item in value.get("expirations") or [])))),
        value.get("account"),
    )


def _resets_from_file(value) -> Optional[_Resets]:
    if not isinstance(value, dict):
        return None
    return _Resets(
        int(value.get("available") or 0),
        tuple(sorted(filter(None, (_parse(item) for item in value.get("expiresAt") or [])))),
    )


def _active(resets: Optional[_Resets], now: datetime) -> Optional[dict]:
    """The resets still usable now, soonest expiration first."""
    if resets is None:
        return None
    expired = sum(1 for expiration in resets.expirations if expiration <= now)
    return {
        "available": max(resets.available - expired, 0),
        "expiresAt": [_iso(expiration) for expiration in resets.expirations if expiration > now],
    }


# MARK: - Values


def _parse(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    """ISO 8601 in UTC without fractions, as the macOS app writes dates."""
    if value is None:
        return None
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _camel_case(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part.capitalize() for part in rest)

