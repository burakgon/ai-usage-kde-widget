import base64
import json
from datetime import datetime, timezone

from ai_usage_kde.core.environment import LoginShellEnvironment
from ai_usage_kde.core.http import HttpResponse


NOW = datetime(2027, 1, 15, 12, 0, tzinfo=timezone.utc)


def response(body=None, status=200, headers=None):
    payload = body if isinstance(body, bytes) else json.dumps(body if body is not None else {}).encode()
    return HttpResponse(
        status=status,
        body=payload,
        headers={key.lower(): value for key, value in (headers or {}).items()},
    )


def environment(values=None):
    return LoginShellEnvironment(
        environ={"PATH": "/usr/bin", "SHELL": "/bin/sh", **(values or {})},
        runner=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("no login shell in tests")),
    )


def jwt(claims):
    def segment(value):
        raw = json.dumps(value, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{segment({'alg': 'none'})}.{segment(claims)}."


class Recorder:
    """A fake transport that answers from a list and records each call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, *args, **kwargs):
        self.calls.append((url, args, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(url, *args, **kwargs)
        return answer

    @property
    def urls(self):
        return [call[0] for call in self.calls]
