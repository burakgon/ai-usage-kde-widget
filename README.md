<div align="center">

# AI Usage — KDE Plasma widget

**Every AI coding limit, native in your Plasma panel.**

[![KDE Plasma 6](https://img.shields.io/badge/KDE%20Plasma-6-1d99f3?logo=kde&logoColor=white)](https://kde.org/plasma-desktop/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab?logo=python&logoColor=white)](https://www.python.org/)
![stdlib only](https://img.shields.io/badge/deps-stdlib%20only-44cc11)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

<br>

<img src="docs/preview.png" alt="AI Usage open above its panel item in a dark KDE Plasma session. Claude Code has 42% of its session left and is on pace to run out in 2h 2m, 64% of its weekly limit, extra usage, and two banked resets. Codex, Cursor, and Antigravity follow." width="1100">

</div>

AI Usage shows how much of each AI coding tool's limits you have left, and
when they reset, right in your Plasma panel. It reuses the logins your tools
already have, so there is nothing to set up. It is the Linux companion of the
[AI Usage menu bar app](https://github.com/burakgon/ai-usage-menubar) for
macOS.

## Supported tools

| Tool | What you see | Where the login comes from |
| --- | --- | --- |
| **Claude Code** | Session, weekly, Sonnet, and Fable limits, extra usage in your billing currency, banked resets | Claude Code's saved login |
| **Codex** | Session, weekly, and Spark limits, credits, banked resets | Codex's ChatGPT login |
| **Cursor** | Total, Auto, and API usage, on-demand spend | The Cursor CLI's login (`agent login`), or the editor's before Cursor 3.27 |
| **Antigravity** | Gemini session and weekly limits, Argon, Claude pool | Antigravity's Google login, or the running app or `agy` |
| **GitHub Copilot** | Credits, chat, and completions | Copilot's editor sign-in or the GitHub CLI (`gh auth login`) |
| **Devin** | Daily and weekly quota | Devin's login |
| **Grok** | Weekly quota | Grok CLI's login |
| **Kiro** | Credits, free-trial credits, and overage spend | Kiro's or `kiro-cli`'s sign-in, or `KIRO_API_KEY` |
| **Z.ai** | GLM Coding Plan session, weekly, and web search limits | The key Claude Code or OpenCode uses, or `ZAI_API_KEY` |
| **Command Code** | Five-hour and weekly limits | Command Code's login (`cmd login`) or `COMMAND_CODE_API_KEY` |
| **Token Harbor** | Weekly allowance of your Pass or the free models | `tokenharbor connect`, Claude Code pointed at Token Harbor, or `TOKENHARBOR_API_KEY` |

Only tools found on this computer get a card. A tool that is signed out stays
visible and says what to do.

## Features

- **Left or used.** Switch between what is left and what is used from the
  popup. Bars turn orange at 60% used and red at 85%.
- **Runs out early.** When a session is on pace to run out before it resets,
  its card says when, and a stopwatch marks it in the panel. The pace is the
  average since the session started, worked out from the current reading, so
  nothing is stored. Weekly and monthly limits get no estimate, because their
  pace depends on when you work.
- **Banked resets.** Claude Code and Codex usage-limit resets are counted, with
  each one's expiration in the tooltip. The next one turns orange in its final
  24 hours. They are shown read-only and never redeemed.
- **Your order, your panel.** Drag tools into the order you like in Settings;
  the popup and the panel follow it. Show any tool and any of its limits in the
  panel. A single limit shows just its number, several get tiny labels, and
  `↻2` counts banked resets. When a selected limit is missing, such as Claude's
  session on accounts without one, the tool's default limit stands in.
- **Calm about failures.** A temporary error or a rate limit keeps the last
  reading visible and marks it. Rate-limit waits honor `Retry-After` for at
  most an hour, and repeated Claude limits back off from five minutes up to an
  hour.
- **Native.** Plasma components and Kirigami throughout, in light and dark,
  with your accent color and locale's number and currency format.

<img src="docs/settings.png" alt="AI Usage settings in a dark KDE Plasma session: display and refresh options, then a card per tool with its connection status, Track and Panel switches, its limits as checkboxes, and a drag handle." width="1100">

Fresh installs track every tool, show Claude Code and Codex in the panel with
their weekly limits, display what is left, and refresh every five minutes.
Updates that add a tool start tracking it once; tools you turned off stay off.

## Share with other apps

Turn on **Share with other apps** in Settings and the widget saves what it
shows to `~/.local/state/ai-usage/usage.json` after every refresh, readable by
your user only and without any sign-in token. Shell prompts, status bars and
terminals can show your limits from it without touching your logins. It's off
until you turn it on, and turning it off deletes the file.

The file uses the format of the
[AI Usage menu bar app](https://github.com/burakgon/ai-usage-menubar), so one
reader works on both, documented in its
[sharing guide](https://github.com/burakgon/ai-usage-menubar/blob/main/docs/sharing.md).
Its [Herdr](https://herdr.dev) mod shows the limits of whichever computer the
selected space runs on, this one included.

## Install

```bash
./scripts/install.sh --restart-plasma
```

The script installs the dependency-free Python helper into the user Python
site, installs or upgrades the plasmoid, and optionally reloads Plasma.

Then right-click the panel, choose **Add Widgets…**, search for **AI Usage**,
and add it. The first launch opens Settings once.

Manual installation remains available:

```bash
python3 -m pip install --user --break-system-packages .
kpackagetool6 -t Plasma/Applet -i plasmoid
```

Use `-u plasmoid` instead of `-i` when the package is already installed.

## Helper CLI

```bash
ai-usage-kde --json
ai-usage-kde --providers=claude,codex
ai-usage-kde --providers=claude,codex --reset-details=claude,codex
ai-usage-kde --providers=codex --login-tags=claude
ai-usage-kde --catalog
ai-usage-kde --check-update
ai-usage-kde --share-only --share-order=claude,codex --share-mode=used
ai-usage-kde --share-remove
```

The JSON v2 response includes the provider catalog, detected provider IDs,
status and failure classification, available metrics, quota windows with
their start and any early run-out forecast, billing usage, banked resets, and
reset or retry times. It never contains credentials. `--reset-details` lets
the widget read Claude's reset grants and the Codex reset list, which it asks
for at most hourly. `--login-tags=claude` reports a tag that changes when
Claude Code's stored login does, without contacting Anthropic.

With sharing on, the widget adds `--share` and its settings (`--share-order`,
`--share-panel`, `--share-mode`, `--share-interval`) to each refresh, and the
helper saves the shared file too; a failed save never changes the JSON it
prints. `--share-only` saves the last reading again under new settings
without reading a login or using the network, and `--share-remove` deletes
it.

## Requirements

- KDE Plasma 6 and Qt 6
- Python 3.11 or newer; standard library only
- `secret-tool` when a tool keeps its login in the Linux Secret Service

## FAQ

<details>
<summary><b>Codex shows no usage.</b></summary>

Sign in to Codex with ChatGPT. API-key-only authentication can't read ChatGPT
subscription usage.

</details>

<details>
<summary><b>Why isn't <code>CLAUDE_CODE_OAUTH_TOKEN</code> used?</b></summary>

Setup tokens don't include the profile scope Claude's usage endpoint requires.
Sign in to Claude Code normally and AI Usage picks up that login.

</details>

<details>
<summary><b>Cursor says its editor login is encrypted.</b></summary>

Cursor 3.27 and later encrypt the editor's saved login with a key only Cursor
can read, and AI Usage doesn't open another app's private storage. It reads
the Cursor CLI's login instead: install the
[Cursor CLI](https://cursor.com/docs/cli/installation) and run `agent login`
once.

</details>

<details>
<summary><b>Antigravity shows no quota.</b></summary>

Google doesn't share the quota of some accounts. Open Antigravity or run
`agy`, and AI Usage reads the quota from it instead.

</details>

<details>
<summary><b>GitHub Copilot isn't detected.</b></summary>

AI Usage looks for Copilot's editor sign-in and the GitHub CLI. Run
`gh auth login` (the token may live in the system keyring) or sign in to
Copilot in your editor, then press **Check Again** in Settings.

</details>

<details>
<summary><b>Can I redeem a reset from AI Usage?</b></summary>

No. Resets are shown read-only. Redeem them in the provider's own app.

</details>

## Privacy

No tokens, credential fingerprints, raw API responses, local transcripts, or
usage history are printed or cached. Readings, reset details, and rate-limit
cooldowns live only in the Plasma widget's memory, unless you turn on
**Share with other apps**: then the latest reading is also saved for other
apps, as described above. The only authentication
caches AI Usage creates are short-lived access tokens it renewed itself for
Antigravity and the Cursor CLI, stored with mode `0600` under
`$XDG_CACHE_HOME/ai-usage-kde` and keyed to a one-way fingerprint of the
refresh token. See [Privacy](docs/privacy.md) and
[Provider contracts](docs/provider-contracts.md).

## Development

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[test]"
QT_QPA_PLATFORM=offscreen python -m pytest
python3 -m compileall -q src
qmllint plasmoid/contents/ui/*.qml
QT_QPA_PLATFORM=offscreen /usr/lib/qt6/bin/qmltestrunner -input tests/qml
```

The screenshots use made-up plans and quota values; no real credentials or
account usage are included.

## Credits

Provider behavior follows the AI Usage menu bar app, which adapts provider
contracts from [OpenUsage](https://github.com/robinebers/openusage). Provider
names and marks belong to their owners and don't imply endorsement. Command
Code and Token Harbor are shown with generic symbols.

## License

[MIT](LICENSE)
