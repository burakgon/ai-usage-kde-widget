import json
import os
from datetime import timedelta

import pytest

from ai_usage_kde.core.auth import SecretToolStore
from ai_usage_kde.core.model import FailureKind, ProviderStatus
from ai_usage_kde.core.process import (
    LocalProcess,
    ProcInspector,
    ProcessCommandLine,
    parse_listening_ports,
)
from ai_usage_kde.providers.antigravity import (
    CODE_ASSIST_PAYLOAD,
    DAILY_BASE,
    DENIED_MESSAGE,
    LOCAL_SUMMARY_PATH,
    NOT_RENEWABLE_MESSAGE,
    PLAN_PATH,
    PRODUCTION_BASE,
    SUMMARY_PATH,
    AntigravityAuthStore,
    AntigravityCredentials,
    AntigravityLocalClient,
    AntigravityOAuthClient,
    AntigravityProvider,
    is_complete_summary,
    map_summary,
    plan_name,
    user_agent,
)
from helpers import NOW, environment, response


RESET = (NOW + timedelta(hours=3)).isoformat()


def bucket(identifier, remaining, **extra):
    return {"bucketId": identifier, "remainingFraction": remaining, "resetTime": RESET, **extra}


def summary(*buckets, groups=None):
    return {"response": {"groups": groups or [{"displayName": "Gemini", "buckets": list(buckets)}]}}


COMPLETE = summary(
    bucket("gemini-5h", 0.75),
    bucket("gemini-weekly", 0.9),
    bucket("3p-5h", 0.5),
    bucket("3p-weekly", 0.6),
)


def test_daily_host_counts_usage_first_and_production_fills_only_gaps():
    daily = summary(bucket("gemini-5h", 0.4), bucket("gemini-weekly", 0.7))
    production = summary(
        bucket("gemini-5h", 1.0),
        bucket("gemini-weekly", 1.0),
        bucket("3p-5h", 0.8),
        bucket("3p-weekly", 0.95),
    )
    mapped = map_summary([daily, production], "Google AI Pro", NOW)
    assert [(window.kind, window.used_percent) for window in mapped.windows] == [
        ("session", 60),
        ("weekly", 30),
        ("claude_pool", 20),
        ("claude_pool_weekly", 5),
    ]
    assert mapped.windows[0].starts_at == mapped.windows[0].resets_at - timedelta(hours=5)
    assert mapped.windows[1].starts_at == mapped.windows[1].resets_at - timedelta(days=7)


def test_buckets_without_a_fraction_are_dropped_not_reported_as_full():
    mapped = map_summary([summary(bucket("gemini-5h", None), bucket("gemini-weekly", "0.25"))], None, NOW)
    assert [(window.kind, window.used_percent) for window in mapped.windows] == [("weekly", 75)]
    assert map_summary([{"unexpected": True}], None, NOW) is None
    assert not is_complete_summary(summary(bucket("gemini-5h", 0.5)))
    assert is_complete_summary(COMPLETE)


def test_argon_weekly_is_read_from_one_unambiguous_bucket():
    argon_group = {
        "displayName": "Gemini 4 Argon",
        "buckets": [
            {"bucketId": "argon-5h", "window": "5h", "remainingFraction": 0.1},
            {"bucketId": "argon-week", "window": "weekly", "remainingFraction": 0.35, "resetTime": RESET},
        ],
    }
    body = summary(groups=[{"displayName": "Gemini", "buckets": [bucket("gemini-5h", 0.5)]}, argon_group])
    mapped = map_summary([body], None, NOW)
    assert [(window.kind, window.used_percent) for window in mapped.windows] == [
        ("session", 50),
        ("argon_weekly", 65),
    ]
    by_id = summary(bucket("gemini-argon-wtu-weekly", 0.9))
    assert map_summary([by_id], None, NOW).windows[0].kind == "argon_weekly"
    ambiguous = summary(bucket("gemini-argon-wtu-weekly", 0.9), bucket("gemini-argon-weekly", 0.2))
    assert map_summary([ambiguous], None, NOW).windows == []
    disabled = summary(bucket("gemini-argon-weekly", 0.2, disabled=True))
    assert map_summary([disabled], None, NOW).windows == []


@pytest.mark.parametrize("body,expected", [
    ({"paidTier": {"id": "g1-ultra-tier", "name": "whatever"}}, "Google AI Ultra"),
    ({"paidTier": {"id": "other", "name": "Google AI Ultra Lite"}}, "Google AI Ultra Lite"),
    ({"paidTier": {"name": "gemini code assist pro"}}, "Google AI Pro"),
    ({"currentTier": {"id": "free-tier", "name": "Antigravity"}}, "Free"),
    ({"currentTier": {"id": "standard", "name": "Antigravity"}}, None),
    ({"currentTier": {"name": "enterprise plan"}}, "Enterprise Plan"),
    (None, None),
])
def test_plan_names(body, expected):
    assert plan_name(body) == expected


def test_hub_client_identity():
    assert user_agent("x86_64") == "antigravity/hub/2.24.0 (aidev_client; os_type=darwin; arch=amd64)"
    assert user_agent("aarch64").endswith("arch=arm64)")


class FakeLocal:
    def __init__(self, body=None):
        self.body = body
        self.calls = 0

    def summary(self):
        self.calls += 1
        return self.body


FAKE_CLIENT = AntigravityOAuthClient("id.apps.googleusercontent.com", "secret")


class FakeOAuth:
    def __init__(self, client=FAKE_CLIENT):
        self.client = client

    def load(self):
        return self.client


class Cloud:
    """Answers Cloud Code requests by URL, recording each call."""

    def __init__(self, routes):
        self.routes = {key: list(value) for key, value in routes.items()}
        self.calls = []

    def __call__(self, url, payload, headers, timeout=15.0):
        self.calls.append((url, payload, headers))
        answers = self.routes[url]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def urls(self):
        return [call[0] for call in self.calls]


def provider(tmp_path, cloud, *, credentials=None, local=None, oauth=None, form=None):
    secrets = SecretToolStore(executable="")
    auth = AntigravityAuthStore(
        environment({"XDG_CACHE_HOME": str(tmp_path)}),
        secret_store=secrets,
        now=lambda: NOW,
    )
    auth.load = lambda: credentials or AntigravityCredentials("access", "refresh", NOW + timedelta(hours=1))
    return AntigravityProvider(
        auth_store=auth,
        oauth_client_store=oauth or FakeOAuth(),
        json_poster=cloud,
        form_poster=form or (lambda *args, **kwargs: pytest.fail("no refresh expected")),
        local_client=local or FakeLocal(),
        now=lambda: NOW,
    )


def test_plan_and_project_scope_the_summary_from_the_daily_host(tmp_path):
    cloud = Cloud({
        PRODUCTION_BASE + PLAN_PATH: [response({
            "paidTier": {"id": "g1-pro-tier"},
            "cloudaicompanionProject": "project-42",
        })],
        DAILY_BASE + SUMMARY_PATH: [response(COMPLETE)],
    })
    usage = provider(tmp_path, cloud).fetch()
    assert usage.status == ProviderStatus.OK
    assert usage.plan == "Google AI Pro"
    assert cloud.urls() == [PRODUCTION_BASE + PLAN_PATH, DAILY_BASE + SUMMARY_PATH]
    plan_call, summary_call = cloud.calls
    assert plan_call[1] == CODE_ASSIST_PAYLOAD
    assert summary_call[1] == {"project": "project-42"}
    assert summary_call[2]["User-Agent"].startswith("antigravity/hub/")


def test_production_is_asked_only_for_what_the_daily_host_left_out(tmp_path):
    cloud = Cloud({
        PRODUCTION_BASE + PLAN_PATH: [response({}, 500)],
        DAILY_BASE + PLAN_PATH: [response({}, 500)],
        DAILY_BASE + SUMMARY_PATH: [response(summary(bucket("gemini-5h", 0.5)))],
        PRODUCTION_BASE + SUMMARY_PATH: [response(COMPLETE)],
    })
    usage = provider(tmp_path, cloud).fetch()
    assert {window.kind: window.used_percent for window in usage.windows} == {
        "session": 50,
        "weekly": 10,
        "claude_pool": 50,
        "claude_pool_weekly": 40,
    }
    assert cloud.calls[2][1] == {}


def test_daily_host_outage_keeps_the_last_reading_instead_of_asking_production(tmp_path):
    cloud = Cloud({
        PRODUCTION_BASE + PLAN_PATH: [response({})],
        DAILY_BASE + SUMMARY_PATH: [response({}, 503)],
        PRODUCTION_BASE + SUMMARY_PATH: [response(COMPLETE)],
    })
    local = FakeLocal()
    usage = provider(tmp_path, cloud, local=local).fetch()
    assert usage.failure_kind == FailureKind.TRANSIENT
    assert PRODUCTION_BASE + SUMMARY_PATH not in cloud.urls()
    assert local.calls == 1


def test_denied_quota_is_not_a_sign_out_and_a_running_tool_answers(tmp_path):
    cloud = Cloud({
        PRODUCTION_BASE + PLAN_PATH: [response({}, 403)],
        DAILY_BASE + PLAN_PATH: [response({}, 403)],
        DAILY_BASE + SUMMARY_PATH: [response({}, 403)],
        PRODUCTION_BASE + SUMMARY_PATH: [response({}, 403)],
    })
    denied = provider(tmp_path, cloud).fetch()
    assert denied.failure_kind == FailureKind.TRANSIENT
    assert denied.error_message == DENIED_MESSAGE

    local = FakeLocal(COMPLETE)
    from_tool = provider(tmp_path, cloud, local=local).fetch()
    assert from_tool.status == ProviderStatus.OK
    assert len(from_tool.windows) == 4


def test_refused_token_is_renewed_once(tmp_path):
    cloud = Cloud({
        PRODUCTION_BASE + PLAN_PATH: [response({}, 401), response({})],
        DAILY_BASE + PLAN_PATH: [response({}, 401)],
        DAILY_BASE + SUMMARY_PATH: [response(COMPLETE)],
    })
    refreshes = []

    def form(url, fields, headers, timeout=15.0):
        refreshes.append(dict(fields))
        return response({"access_token": "renewed", "expires_in": 3600})

    usage = provider(tmp_path, cloud, form=form).fetch()
    assert usage.status == ProviderStatus.OK
    assert len(refreshes) == 1
    assert cloud.calls[-1][2]["Authorization"] == "Bearer renewed"
    cache = tmp_path / "ai-usage-kde/antigravity-auth.json"
    assert os.stat(cache).st_mode & 0o777 == 0o600
    assert "refresh" not in json.loads(cache.read_text()).get("access_token")


def test_second_refusal_is_an_expired_sign_in(tmp_path):
    cloud = Cloud({
        PRODUCTION_BASE + PLAN_PATH: [response({}, 401)],
        DAILY_BASE + PLAN_PATH: [response({}, 401)],
    })
    usage = provider(
        tmp_path,
        cloud,
        form=lambda *args, **kwargs: response({"access_token": "renewed"}),
    ).fetch()
    assert usage.status == ProviderStatus.UNAUTHENTICATED
    assert "expired" in usage.error_message


def test_session_that_cannot_be_renewed_here_points_to_antigravity(tmp_path):
    credentials = AntigravityCredentials(None, "refresh", None)
    usage = provider(
        tmp_path,
        Cloud({}),
        credentials=credentials,
        oauth=FakeOAuth(client=None),
    ).fetch()
    assert usage.status == ProviderStatus.UNAUTHENTICATED
    assert usage.error_message == NOT_RENEWABLE_MESSAGE


def test_revoked_refresh_token_is_expired_but_throttling_is_temporary(tmp_path):
    credentials = AntigravityCredentials(None, "refresh", None)
    revoked = provider(
        tmp_path,
        Cloud({}),
        credentials=credentials,
        form=lambda *args, **kwargs: response({"error": "invalid_grant"}, 400),
    ).fetch()
    assert revoked.status == ProviderStatus.UNAUTHENTICATED
    throttled = provider(
        tmp_path,
        Cloud({}),
        credentials=credentials,
        form=lambda *args, **kwargs: response({}, 429),
    ).fetch()
    assert throttled.failure_kind == FailureKind.TRANSIENT


# MARK: - Running Antigravity tools


class FakeInspector:
    def __init__(self, processes, command_lines, ports, children=None):
        self._processes = processes
        self._command_lines = command_lines
        self._ports = ports
        self._children = children or {}

    def processes(self):
        return self._processes

    def command_line(self, pid):
        return self._command_lines.get(pid)

    def listening_ports(self, pid):
        return self._ports.get(pid, [])

    def children(self, pid):
        return self._children.get(pid, [])


def test_local_endpoints_belong_to_antigravity_only():
    inspector = FakeInspector(
        [
            LocalProcess(10, "/usr/share/windsurf/language_server_linux_x64"),
            LocalProcess(11, "/usr/share/antigravity/resources/language_server_linux_x64"),
            LocalProcess(12, "/home/me/.local/bin/agy"),
            LocalProcess(13, "/usr/bin/node"),
        ],
        {
            10: ProcessCommandLine(("ls", "--ide_name", "windsurf", "--csrf_token", "nope")),
            11: ProcessCommandLine((
                "language_server_linux_x64",
                "--app_data_dir=antigravity",
                "--csrf_token",
                "app-csrf",
                "--extension_server_port",
                "4100",
            )),
            12: ProcessCommandLine(("agy",)),
            13: ProcessCommandLine(("node",), ("ANTIGRAVITY_CSRF_TOKEN=cli-csrf",)),
        },
        {10: [9000], 11: [4200], 12: [4300]},
        children={12: [13]},
    )
    endpoints = AntigravityLocalClient(inspector=inspector).endpoints()
    assert [(endpoint.url, endpoint.csrf_token) for endpoint in endpoints] == [
        (f"https://127.0.0.1:4200{LOCAL_SUMMARY_PATH}", "app-csrf"),
        (f"http://127.0.0.1:4200{LOCAL_SUMMARY_PATH}", "app-csrf"),
        (f"http://127.0.0.1:4100{LOCAL_SUMMARY_PATH}", "app-csrf"),
        (f"https://127.0.0.1:4300{LOCAL_SUMMARY_PATH}", "cli-csrf"),
        (f"http://127.0.0.1:4300{LOCAL_SUMMARY_PATH}", "cli-csrf"),
    ]


def test_local_summary_sends_the_csrf_token_to_loopback_only():
    inspector = FakeInspector(
        [LocalProcess(11, "/opt/antigravity/language_server_linux_arm")],
        {11: ProcessCommandLine(("x", "--ide_name=antigravity", "--csrf_token=t0k"))},
        {11: [4200]},
    )
    calls = []

    def poster(url, headers, payload, timeout=4.0):
        calls.append((url, headers, payload))
        if url.startswith("https://"):
            raise OSError("plain http listener")
        return response(COMPLETE)

    body = AntigravityLocalClient(inspector=inspector, poster=poster).summary()
    assert body == COMPLETE
    assert [call[0].split(":")[0] for call in calls] == ["https", "http"]
    assert calls[1][1]["X-Codeium-Csrf-Token"] == "t0k"
    assert calls[1][2]["metadata"]["ideName"] == "antigravity"


def test_proc_listening_ports_keep_loopback_and_wildcard_listeners():
    lines = [
        "  0: 0100007F:1068 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000 0 111 1",
        "  1: 0200A8C0:1069 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000 0 112 1",
        "  2: 00000000:106A 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000 0 113 1",
        "  3: 0100007F:106B 0100007F:A000 01 00000000:00000000 00:00000000 00000000  1000 0 114 1",
        "  4: 0100007F:106C 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000 0 999 1",
    ]
    ports = parse_listening_ports(lines, {"111", "112", "113", "114"}, {"0100007F", "00000000"})
    assert ports == [0x1068, 0x106A]


def test_proc_inspector_reads_own_processes(tmp_path):
    proc = tmp_path / "proc"
    pid = proc / "4242"
    (pid / "fd").mkdir(parents=True)
    (pid / "net").mkdir()
    os.symlink("/usr/bin/agy", pid / "exe")
    (pid / "cmdline").write_bytes(b"agy\0--flag\0value\0")
    (pid / "environ").write_bytes(b"ANTIGRAVITY_CSRF_TOKEN=abc\0HOME=/home/me\0")
    os.symlink("socket:[777]", pid / "fd/3")
    (pid / "net/tcp").write_text(
        "  sl  local_address rem_address   st\n"
        "  0: 0100007F:2328 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000 0 777 1\n"
    )
    (pid / "net/tcp6").write_text("  sl  local_address\n")
    inspector = ProcInspector(root=proc, uid=os.getuid())
    assert inspector.processes() == [LocalProcess(4242, "/usr/bin/agy")]
    command_line = inspector.command_line(4242)
    assert command_line.value("--flag") == "value"
    assert command_line.environment_value("ANTIGRAVITY_CSRF_TOKEN") == "abc"
    assert inspector.listening_ports(4242) == [9000]
    assert ProcInspector(root=proc, uid=os.getuid() + 1).processes() == []
