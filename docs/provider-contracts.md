# Provider contracts

The implementation follows
[`ai-usage-menubar` at `4852419`](https://github.com/burakgon/ai-usage-menubar/tree/4852419)
(AI Usage 0.5.0), using Linux/XDG equivalents for local storage, plus Command
Code and Token Harbor. These endpoints are not public provider APIs unless
noted, so sanitized fixture tests protect the known response shapes.

## Discovery and failure behavior

The helper merges the process and login-shell `PATH`, then checks provider CLI
names and local data locations. Z.ai and Token Harbor have no app of their
own: they count as installed while a key for them is found. Only tracked and
installed providers are contacted.

Authentication and storage failures clear the widget's previous reading;
transient, rate-limit, and invalid-response failures preserve the last
successful reading in Plasma memory and mark it stale. `Retry-After` accepts
seconds or an HTTP date, defaults to five minutes, and is honored for at most
an hour. Cooldowns are held in Plasma memory and also apply to manual
refreshes. Consecutive Claude rate limits wait at least five minutes, doubling
up to an hour; a Claude wait ends early when its stored login file changes,
since a new sign-in starts a fresh budget. Claude is also read at most every
15 minutes, since Anthropic answers frequent reads with up to an hour of
`429`s: refreshes in between keep the last reading, unmarked, and that wait
ends on a new sign-in too. The settings page reads the
widget's own readings instead of starting a second helper, so it never races
a token refresh or skips a wait.

Each quota window carries its start: the provider's own where it reports one,
otherwise the reset minus the window's known length (a calendar month for
monthly billing cycles). A window shorter than a day that is on pace to run
out before its reset, measured when it was read and at least a tenth of the
way in, carries that moment as `exhausts_at`. Nothing is stored for it.

## Claude Code

- Auth: `$CLAUDE_CONFIG_DIR/.credentials.json`, otherwise
  `~/.claude/.credentials.json`
- Usage: `GET https://api.anthropic.com/api/oauth/usage` with
  `User-Agent: claude-cli/2.1.318 (external, cli)`
- Reset grants: at most once an hour the widget asks for
  `?cedar_ember=1` instead of the plain read. Anthropic limits this variant on
  its own, so a `429` on it postpones only the grants by an hour: the helper
  reads the usage again without them in the same run and marks its result
  `claude_grants_throttled`, and the widget keeps the grants it had. Claude's
  rate-limit wait starts only when that plain read is limited too.
  `ineligible_reason` `surface` or `cli_version` is
  unknown, `no_grant` is a known zero; a grant counts `resets_left` until
  `ends_at`.
- Refresh: `POST https://platform.claude.com/v1/oauth/token`
- Metrics: Session, Weekly, Sonnet, Fable, Extra Usage, Resets

The `user:profile` scope is required when scope metadata exists.
`CLAUDE_CODE_OAUTH_TOKEN` setup tokens are intentionally ignored. A `403`
whose `error.details.error_code` is `oauth_not_allowed_for_organization` is
reported as the organization's setting, without refreshing. `max` with a
`20x` or `ultra` tier is **Ultra**, other `max` plans are **Max**. Extra usage
is reported in minor units of `currency` with `decimal_places` digits.

A refreshed login is merged into the credentials document as it is stored
when written, so Claude Code's MCP server logins beside it are kept. The write
is abandoned when the stored login changed since it was read; the login is
then read again once, and a second change ends the refresh as temporary. A
refresh the server rejects is treated the same way when Claude Code stored a
new login meanwhile. A write that fails is reported as a storage error rather
than retried with a spent refresh token. A reading is published only for the
login that is still stored.

## Codex

- Auth: `$CODEX_HOME/auth.json` exclusively when set; otherwise
  `~/.config/codex/auth.json`, `~/.codex/auth.json`, then Secret Service
  `Codex Auth`
- Usage: `GET https://chatgpt.com/backend-api/wham/usage`
- Reset list: `GET https://chatgpt.com/backend-api/wham/rate-limit-reset-credits`
  with `OpenAI-Beta: codex-1` and `originator: Codex Desktop`
- Refresh: `POST https://auth.openai.com/oauth/token`
- Metrics: Session, Weekly, Spark, Spark Weekly, Credits, Resets

Banked resets are counted from `rate_limit_reset_credits.available_count` on
every read. The list supplies expirations of `available` entries only while
its count agrees; it is read only while resets exist, hourly, or after five
minutes once the counts differ, and never for another account. Plans read
`Pro 100`, `Pro 200`, `Pro 500`, and `Business Premium`. With
`has_credits: false` (or `x-codex-credits-has-credits: false`) no Credits row
is shown. API-key-only documents are detected but cannot read ChatGPT
subscription usage. When the server rejects a refresh because the Codex CLI
already renewed the login, the renewed login is adopted; a write that fails
is reported as a storage error.

## Cursor

- Editor login: `cursorAuth/accessToken` and `cursorAuth/refreshToken` in
  `$XDG_CONFIG_HOME/Cursor/User/globalStorage/state.vscdb` (plus the legacy
  `~/.cursor` equivalent)
- CLI login: `$XDG_CONFIG_HOME/cursor/auth.json` (`accessToken`,
  `refreshToken`), then Secret Service `cursor-access-token` and
  `cursor-refresh-token`
- Usage:
  `POST https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage`
- Plan: `POST https://api2.cursor.sh/aiserver.v1.DashboardService/GetPlanInfo`
- Refresh: `POST https://api2.cursor.sh/oauth/token`
- Metrics: Total Usage, Auto Usage, API Usage, Extra Usage

Cursor 3.27 and later seal the editor's login as `cursor-safe-storage:v1:`
plus ciphertext whose key belongs to Cursor. A sealed value is never used or
sent anywhere; the CLI's login is read instead, and with none the card asks
for `agent login`. The CLI's login is only read: a token renewed from it is
kept in AI Usage's private cache (see [Privacy](privacy.md)) for as long as
that refresh token is the stored one. A renewed editor token is written back
beside the readable editor login with compare-and-swap. `spendLimitUsage` is
shown as extra usage only for a personal limit or personal spend, never for a
team's shared pool.

## Antigravity

- Auth: Secret Service service `gemini`, username `antigravity`
- OAuth refresh metadata: resolved at runtime from the installed Antigravity IDE
  bundle; no OAuth client credentials are shipped in this repository
- Refresh: `POST https://oauth2.googleapis.com/token`
- Plan and project: `loadCodeAssist` with the Antigravity client metadata,
  production host first
- Usage: `retrieveUserQuotaSummary` with `{"project": …}`, daily host first;
  production only fills in pools the daily host leaves out
- Metrics: Gemini Session/Weekly, Argon Weekly, and Claude Session/Weekly

Requests use the Antigravity hub client's identity; Google answers other
identities without the Gemini group or the Argon group. When the daily host
cannot be reached or answers `408`, `429`, or a server error, production is not
asked in its place and the last reading stays. A `401` renews the token once.
A `403` from every host means Google does not share this account's quota; it
is not a sign-out. `fetchAvailableModels` is not used because it reports
`remainingFraction: 1` even when quota is used.

When Google refuses or cannot be reached, a running Antigravity app or `agy`
CLI is asked instead. Only the current user's processes are inspected through
`/proc`: the Antigravity `language_server_*` (identified by its `--ide_name`,
`--override_ide_name`, or `--app_data_dir` flag, or its install path) with its
`--csrf_token`, or `agy` with the `ANTIGRAVITY_CSRF_TOKEN` it hands to its
children. Their own loopback listening ports are read from `/proc/<pid>/net`,
and `RetrieveUserQuotaSummary` is called on `127.0.0.1` only, bypassing
proxies and refusing redirects. The listener's self-signed certificate is trusted only for that
loopback request.

## GitHub Copilot

- Auth: `$XDG_CONFIG_HOME/github-copilot/apps.json`, then `hosts.json`, then
  the GitHub CLI's `$XDG_CONFIG_HOME/gh/hosts.yml`, then Secret Service
  `gh:github.com`
- Usage: `GET https://api.github.com/copilot_internal/user`
- Metrics: Credits, Chat, Completions

The GitHub CLI's `hosts.yml` also counts as an installation, including when
its token lives in the keyring. GitHub sends rate limits as `429` or as `403`
with `x-ratelimit-remaining: 0` or `Retry-After`; those wait until
`x-ratelimit-reset` (at most an hour) instead of reporting a rejected token.
Unlimited and zero-entitlement buckets are not rendered.

## Devin

- Auth: `$XDG_DATA_HOME/devin/credentials.toml`, then the Linux Devin
  `state.vscdb`
- Usage:
  `POST /exa.seat_management_pb.SeatManagementService/GetUserStatus` on the
  configured HTTPS server or `https://server.codeium.com`
- Metrics: Daily, Weekly

Proto3 JSON omits a zero, so a window with a reset time and no
`*QuotaRemainingPercent` is fully used; an unreadable share is a changed
response. A plan that hides its daily quota shows it as Weekly when there is
no weekly window.

## Grok

- Auth: `~/.grok/auth.json`
- Refresh: `POST https://auth.x.ai/oauth2/token`
- Usage: `GET https://cli-chat-proxy.grok.com/v1/billing?format=credits`
- Plan: `GET https://cli-chat-proxy.grok.com/v1/settings`
- Metric: Weekly

A refreshed token is merged into its own entry of the file as it is stored
when written; other entries and unknown fields are kept, and a login Grok
renewed meanwhile is left untouched. `412` with "no personal team" means a
team account without a personal quota.

## Kiro

- Auth: `~/.aws/sso/cache/kiro-auth-token.json`, then
  `kiro-auth-token-cli.json`, then `KIRO_API_KEY` as a bearer token
- Client registration: only the cache file named by the record's
  `clientIdHash`
- Refresh: `POST https://oidc.<region>.amazonaws.com/token`
- Usage:
  `GET https://q.<region>.amazonaws.com/getUsageLimits?origin=AI_EDITOR&resourceType=AGENTIC_REQUEST`
- Metrics: Credits, Free Trial, Extra Usage

`region` is accepted only when it matches an AWS region name; anything else
falls back to `us-east-1`. A `CREDIT` entry with a limit is Credits; an active
`freeTrialInfo` adds Free Trial. The plan is the subscription title without
"Kiro". Overage spend is capped only when Kiro reports both the cap and the
rate. Rotated tokens are written back to the same file, keeping unknown
fields, and the write is abandoned when Kiro rotated the token first. A
rejected `KIRO_API_KEY` is reported as the key's.

## Z.ai

- Auth: `ZAI_API_KEY`; Claude Code `settings.json` whose
  `env.ANTHROPIC_BASE_URL` points at `api.z.ai` or `open.bigmodel.cn`; then
  OpenCode's `$XDG_DATA_HOME/opencode/auth.json` entries `zai-coding-plan`,
  `zai`, `zhipuai-coding-plan`, and `zhipuai`
- Usage: `GET /api/monitor/usage/quota/limit` on `api.z.ai` or
  `open.bigmodel.cn`
- Metrics: Session, Daily, Weekly, Web Searches

Zhipu keys go only to `open.bigmodel.cn`, the others only to `api.z.ai`.
`TOKENS_LIMIT` and `CREDIT_LIMIT` windows are classified by `unit` × `number`;
`TIME_LIMIT` is Web Searches.

## Command Code

- Auth: `COMMAND_CODE_API_KEY`, then `apiKey` in `~/.commandcode/auth.json`
  (written by `cmd login`)
- Usage: `GET https://api.commandcode.ai/alpha/whoami?limits=1` for the
  organization, then `GET https://api.commandcode.ai/alpha/billing/credits`
  (with `orgId` when there is one), the endpoints the CLI's `/usage` reads
- Metrics: Session (five-hour), Weekly

Each window is `used` of `cap` from `windowLimits.fiveHour` and
`windowLimits.weekly`, resetting at `resetAt`; the plan is `credits.planId`.

## Token Harbor

- Auth: `TOKENHARBOR_API_KEY`, then `key` in `~/.tokenharbor/config.json`
  (written by `tokenharbor connect`), then Claude Code `settings.json` whose
  `env.ANTHROPIC_BASE_URL` points at `tokenharbor.ai`
- Usage: `GET https://tokenharbor.ai/api/cli/free-tier`, Token Harbor's
  documented allowance endpoint
- Metric: Weekly

On a Pass the window is `plan_used_pct`; otherwise it is the free models'
`used_pct`. The window runs from `period_started_at` to `reset_at`. The key is
sent only to `tokenharbor.ai`.

All credential rotations use source-aware, mode-`0600` writes and avoid
overwriting a concurrent login.
