import json
import os
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from conftest import fixture
from ai_usage_kde import cli
from ai_usage_kde.core.auth import (
    ClaudeAuthStore,
    CodexAuthStore,
    SaveResult,
    SecretToolStore,
)
from ai_usage_kde.core.model import FailureKind, ProviderStatus
from ai_usage_kde.core.snapshot import collect_snapshot, login_tags
from ai_usage_kde.providers.antigravity import loopback_post
from ai_usage_kde.providers.claude import ClaudeProvider
from ai_usage_kde.providers.codex import CodexProvider
from ai_usage_kde.providers.cursor import CursorProvider
from helpers import NOW, Recorder, environment, response


def claude_login(tmp_path, **oauth):
    document = json.loads(fixture("claude_credentials.json").read_text())
    document["claudeAiOauth"].update(oauth)
    path = tmp_path / ".credentials.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    store = ClaudeAuthStore(environment({"CLAUDE_CONFIG_DIR": str(tmp_path)}))
    return store.load(), store, path


def usage_body():
    return json.loads(fixture("claude_usage.json").read_text())


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_claude_save_failure_is_a_storage_error_not_a_second_refresh(tmp_path):
    credentials, store, path = claude_login(tmp_path, expiresAt=0)
    poster = Recorder(response({"access_token": "fresh", "refresh_token": "fresh-rt"}))
    os.chmod(tmp_path, 0o500)
    try:
        usage = ClaudeProvider(
            credentials,
            getter=Recorder(),
            json_poster=poster,
            auth_store=store,
            now=lambda: NOW,
        ).fetch()
    finally:
        os.chmod(tmp_path, 0o700)
    assert len(poster.calls) == 1
    assert usage.failure_kind == FailureKind.STORAGE
    assert usage.error_message == "Claude's refreshed login could not be saved."
    assert json.loads(path.read_text())["claudeAiOauth"]["refreshToken"] == "ref-456"


def test_claude_save_tells_a_changed_login_from_a_failed_write(tmp_path):
    credentials, store, path = claude_login(tmp_path)
    document = json.loads(path.read_text())
    document["claudeAiOauth"]["refreshToken"] = "someone-else"
    path.write_text(json.dumps(document))
    assert store.save(credentials) is SaveResult.CHANGED
    assert not store.save(credentials)
    path.unlink()
    assert store.save(credentials) is SaveResult.CHANGED


def test_claude_rejected_refresh_reads_a_login_claude_code_renewed(tmp_path):
    credentials, store, path = claude_login(tmp_path, expiresAt=0)

    def claude_code_won(url, data, headers, timeout=15.0):
        if data["refresh_token"] == "ref-456":
            # Claude Code spent the refresh token first and stored a new login.
            document = json.loads(path.read_text())
            document["claudeAiOauth"].update(
                accessToken="cc-access",
                refreshToken="cc-refresh",
                expiresAt=int((NOW + timedelta(hours=8)).timestamp() * 1000),
            )
            path.write_text(json.dumps(document))
            return response({"error": "invalid_grant"}, 400)
        raise AssertionError("the renewed login needs no refresh")

    seen = []

    def getter(url, headers, timeout=15.0):
        seen.append(headers["Authorization"])
        return response(usage_body())

    usage = ClaudeProvider(
        credentials,
        getter=getter,
        json_poster=claude_code_won,
        auth_store=store,
        now=lambda: NOW,
    ).fetch()
    assert usage.status == ProviderStatus.OK
    assert seen == ["Bearer cc-access"]


def codex_login(tmp_path, **tokens):
    document = json.loads(fixture("codex_auth.json").read_text())
    document["tokens"].update(tokens)
    document.pop("last_refresh", None)
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    store = CodexAuthStore(
        environment({"CODEX_HOME": str(tmp_path)}),
        secret_store=SecretToolStore(executable=""),
        now=lambda: NOW,
    )
    return store.load_file(path), store, path


def codex_body():
    return json.loads(fixture("codex_usage.json").read_text())


def test_codex_rejected_refresh_adopts_a_login_the_cli_renewed(tmp_path):
    credentials, store, path = codex_login(tmp_path)

    def cli_won(url, fields, headers, timeout=15.0):
        document = json.loads(path.read_text())
        document["tokens"].update(access_token="cli-access", refresh_token="cli-refresh")
        path.write_text(json.dumps(document))
        return response({"error": {"code": "refresh_token_reused"}}, 401)

    seen = []

    def getter(url, headers, timeout=15.0):
        seen.append(headers["Authorization"])
        return response({}, 401) if len(seen) == 1 else response(codex_body())

    usage = CodexProvider(
        creds=credentials,
        auth_store=store,
        getter=getter,
        form_poster=cli_won,
        now=lambda: NOW,
    ).fetch()
    assert usage.status == ProviderStatus.OK
    assert seen[-1] == "Bearer cli-access"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_codex_save_failure_is_a_storage_error(tmp_path):
    credentials, store, path = codex_login(tmp_path)
    os.chmod(tmp_path, 0o500)
    try:
        usage = CodexProvider(
            creds=credentials,
            auth_store=store,
            getter=Recorder(response({}, 401)),
            form_poster=Recorder(response({"access_token": "fresh"})),
            now=lambda: NOW,
        ).fetch()
    finally:
        os.chmod(tmp_path, 0o700)
    assert usage.failure_kind == FailureKind.STORAGE
    assert usage.error_message == "Codex's refreshed login could not be saved."


def test_cursor_without_plan_usage_has_no_active_subscription():
    usage = CursorProvider.map(response({"billingCycleEnd": "2027-02-01T00:00:00Z"}), None, NOW)
    assert usage.status == ProviderStatus.UNAUTHENTICATED
    assert usage.error_message == "No active Cursor subscription."
    unreadable = CursorProvider.map(response(b"not json"), None, NOW)
    assert unreadable.failure_kind == FailureKind.INVALID_RESPONSE


class _Recording(BaseHTTPRequestHandler):
    hits = []

    def do_POST(self):
        type(self).hits.append((self.server.server_port, self.headers.get("X-Codeium-Csrf-Token")))
        if self.server.server_port == _Recording.redirecting_port:
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{_Recording.target_port}/elsewhere")
            self.end_headers()
        else:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


def test_loopback_request_never_follows_a_redirect():
    redirecting = HTTPServer(("127.0.0.1", 0), _Recording)
    target = HTTPServer(("127.0.0.1", 0), _Recording)
    _Recording.hits = []
    _Recording.redirecting_port = redirecting.server_port
    _Recording.target_port = target.server_port
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (redirecting, target)]
    for thread in threads:
        thread.start()
    try:
        answer = loopback_post(
            f"http://127.0.0.1:{redirecting.server_port}/exa",
            {"X-Codeium-Csrf-Token": "secret"},
            {},
        )
    finally:
        redirecting.shutdown()
        target.shutdown()
    assert answer.status == 302
    assert _Recording.hits == [(redirecting.server_port, "secret")]
    with pytest.raises(ValueError):
        loopback_post("http://example.com/exa", {}, {})


def test_claude_login_tag_follows_the_stored_file_not_its_contents(tmp_path):
    _, store, path = claude_login(tmp_path)
    first = store.login_tag()
    assert first and len(first) == 12
    assert "acc-123" not in first and "ref-456" not in first
    assert store.login_tag() == first
    os.utime(path, ns=(1, 1))
    assert store.login_tag() != first
    path.unlink()
    assert store.login_tag() is None


def test_login_tags_are_reported_without_contacting_the_provider(tmp_path, monkeypatch):
    claude_login(tmp_path)
    env = environment({"CLAUDE_CONFIG_DIR": str(tmp_path)})
    payload = collect_snapshot(
        provider_ids=[],
        environment=env,
        installed_provider_ids={"claude"},
        login_tag_providers=["claude"],
    )
    assert payload["providers"] == []
    assert payload["login_tags"] == login_tags(["claude"], env)
    assert set(payload["login_tags"]) == {"claude"}

    captured = {}
    monkeypatch.setattr(cli, "collect_snapshot", lambda **kwargs: captured.update(kwargs) or {"schema_version": 2})
    assert cli.main(["--providers=codex", "--login-tags=claude"]) == 0
    assert captured["login_tag_providers"] == ["claude"]
    with pytest.raises(SystemExit):
        cli.main(["--login-tags=codex"])
