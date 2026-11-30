from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .parsing import non_empty, provider_datetime
from .storage import atomic_write_private


class DerivedTokenCache:
    """A private cache for an access token AI Usage renewed itself.

    Used only where the tool's own store must not be written. The file is
    mode 0600, holds the short-lived access token, its expiry, and a SHA-256
    fingerprint of the refresh credential it came from; never the refresh
    credential itself. A different refresh credential invalidates it.
    """

    def __init__(self, path: Path):
        self.path = path

    @staticmethod
    def fingerprint(refresh_token: str) -> str:
        return hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()

    def load(
        self,
        refresh_token: Optional[str],
        now: datetime,
        minimum_validity: timedelta = timedelta(seconds=60),
    ) -> Optional[str]:
        refresh = non_empty(refresh_token)
        if refresh is None:
            return None
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(document, dict):
            return None
        expiration = provider_datetime(document.get("expires_at"))
        if (
            document.get("refresh_fingerprint") != self.fingerprint(refresh)
            or expiration is None
            or expiration - now <= minimum_validity
        ):
            return None
        return non_empty(document.get("access_token"))

    def store(self, access_token: str, expires_at: datetime, refresh_token: str) -> bool:
        document = {
            "access_token": access_token,
            "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
            "refresh_fingerprint": self.fingerprint(refresh_token),
        }
        return atomic_write_private(
            self.path,
            json.dumps(document, separators=(",", ":"), sort_keys=True),
        )


def cache_directory(xdg_cache_home: Optional[str]) -> Path:
    root = Path(xdg_cache_home).expanduser() if xdg_cache_home else Path.home() / ".cache"
    return root / "ai-usage-kde"
