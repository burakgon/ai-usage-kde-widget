# Privacy

AI Usage reads existing local sign-in state only for providers the user tracks
and that are detected as installed. Credentials are sent only to the matching
provider's first-party OAuth and usage endpoints. AI Usage never asks for a
key, a password, or an account.

The helper does not print or log access tokens, refresh tokens, API keys,
credential fingerprints, or raw provider responses. Its JSON output contains
only display metadata, quota percentages and their timing, billing summaries,
banked-reset counts and expirations, plan names, and timestamps. To keep a
cached Codex reset list from being applied to another account, it adds a
short one-way tag derived from the ChatGPT account ID; the ID itself is never
printed.

Usage snapshots, stale readings, banked-reset details, and rate-limit
cooldowns live only in the Plasma widget process, which shares them with its
own settings page in memory. They disappear when Plasma
restarts. Session forecasts are worked out from the current reading alone. AI
Usage does not read local chat transcripts and does not keep usage history.
Resets are shown read-only and never redeemed.

Two providers need a derived access-token cache, because AI Usage must not
write the token back to the tool's own store:

- Antigravity, whose Secret Service entry can contain only a refresh token:
  `$XDG_CACHE_HOME/ai-usage-kde/antigravity-auth.json`
- The Cursor CLI, whose login is only read:
  `$XDG_CACHE_HOME/ai-usage-kde/cursor-cli-auth.json`

Each is written with mode `0600` (falling back to `~/.cache`) and contains a
short-lived access token, its expiry, and a SHA-256 fingerprint of the refresh
token it came from. It never contains the refresh token, and a different
refresh token invalidates it.

So a Claude rate-limit wait can end when you sign in again, the helper also
reports a short tag that changes whenever Claude Code's credentials file is
rewritten. It is derived from the file's metadata (inode, modification time,
and size), never from its contents.

When Google does not share an account's Antigravity quota, AI Usage asks a
running Antigravity app or `agy` CLI instead. It inspects only the current
user's own processes through `/proc` to find that tool's loopback port and
CSRF token, and sends the request to `127.0.0.1` only. Nothing read from other
processes is printed or stored.

The optional update check contacts GitHub's public Releases API without
credentials. No analytics or telemetry are collected.
