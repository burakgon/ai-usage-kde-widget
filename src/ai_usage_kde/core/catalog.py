from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MetricDescriptor:
    metric_id: str
    title: str
    short_label: str

    def as_dict(self) -> dict[str, str]:
        return {
            "id": self.metric_id,
            "title": self.title,
            "short_label": self.short_label,
        }


METRICS = {
    item.metric_id: item
    for item in (
        MetricDescriptor("session", "Session", "S"),
        MetricDescriptor("weekly", "Weekly", "W"),
        MetricDescriptor("daily", "Daily", "D"),
        MetricDescriptor("sonnet", "Sonnet", "So"),
        MetricDescriptor("fable", "Fable", "F"),
        MetricDescriptor("spark", "Spark", "Sp"),
        MetricDescriptor("spark_weekly", "Spark Weekly", "SpW"),
        MetricDescriptor("total_usage", "Total Usage", "T"),
        MetricDescriptor("auto_usage", "Auto Usage", "A"),
        MetricDescriptor("api_usage", "API Usage", "API"),
        MetricDescriptor("chat", "Chat", "Ch"),
        MetricDescriptor("completions", "Completions", "Co"),
        MetricDescriptor("claude_pool", "Claude", "Cl"),
        MetricDescriptor("claude_pool_weekly", "Claude Weekly", "ClW"),
        MetricDescriptor("argon_weekly", "Argon Weekly", "ArW"),
        MetricDescriptor("web_searches", "Web Searches", "WS"),
        MetricDescriptor("free_trial", "Free Trial", "FT"),
        MetricDescriptor("extra_usage", "Extra Usage", "E"),
        MetricDescriptor("credits", "Credits", "C"),
        MetricDescriptor("resets", "Resets", "R"),
    )
}


@dataclass(frozen=True)
class ProviderCatalogEntry:
    provider_id: str
    display_name: str
    executable_names: tuple[str, ...]
    installation_indicators: tuple[str, ...]
    supported_metrics: tuple[str, ...]
    default_metric: str
    color: str
    # A provider with no app or CLI of its own counts as installed while
    # another local tool holds a credential for it.
    detected_by_credential: bool = False

    @property
    def icon(self) -> str:
        return f"provider-{self.provider_id}.svg"

    def as_dict(self) -> dict:
        return {
            "provider_id": self.provider_id,
            "display_name": self.display_name,
            "icon": self.icon,
            "executable_names": list(self.executable_names),
            "installation_indicators": list(self.installation_indicators),
            "detected_by_credential": self.detected_by_credential,
            "default_metric": self.default_metric,
            "color": self.color,
            "metrics": [METRICS[metric].as_dict() for metric in self.supported_metrics],
        }


PROVIDER_CATALOG = (
    ProviderCatalogEntry(
        "claude", "Claude Code", ("claude",),
        ("~/.claude", "~/.config/claude"),
        ("session", "weekly", "sonnet", "fable", "extra_usage", "resets"),
        "weekly", "#d97757",
    ),
    ProviderCatalogEntry(
        "codex", "Codex", ("codex",),
        ("~/.codex", "~/.config/codex"),
        ("session", "weekly", "spark", "spark_weekly", "credits", "resets"),
        "weekly", "#10a37f",
    ),
    ProviderCatalogEntry(
        "cursor", "Cursor", ("cursor", "cursor-agent"),
        ("~/.cursor", "~/.config/Cursor", "~/.config/cursor/auth.json"),
        ("total_usage", "auto_usage", "api_usage", "extra_usage"),
        "total_usage", "#5b5bd6",
    ),
    ProviderCatalogEntry(
        "antigravity", "Antigravity", ("antigravity", "agy", "agy-ide"),
        ("~/.config/Antigravity", "~/.antigravity"),
        ("session", "weekly", "argon_weekly", "claude_pool", "claude_pool_weekly"),
        "weekly", "#4285f4",
    ),
    ProviderCatalogEntry(
        "copilot", "GitHub Copilot", ("copilot", "github-copilot"),
        (
            "~/.config/github-copilot/apps.json",
            "~/.config/github-copilot/hosts.json",
            "~/.config/gh/hosts.yml",
        ),
        ("credits", "chat", "completions"),
        "credits", "#8957e5",
    ),
    ProviderCatalogEntry(
        "devin", "Devin", ("devin",),
        ("~/.local/share/devin", "~/.config/Devin"),
        ("daily", "weekly"),
        "weekly", "#2f81f7",
    ),
    ProviderCatalogEntry(
        "grok", "Grok", ("grok",),
        ("~/.grok",),
        ("weekly",),
        "weekly", "#111111",
    ),
    ProviderCatalogEntry(
        "kiro", "Kiro", ("kiro", "kiro-cli"),
        (
            "~/.aws/sso/cache/kiro-auth-token.json",
            "~/.aws/sso/cache/kiro-auth-token-cli.json",
            "~/.kiro",
            "~/.config/Kiro",
            "~/.local/bin/kiro-cli",
        ),
        ("credits", "free_trial", "extra_usage"),
        "credits", "#9046ff",
    ),
    ProviderCatalogEntry(
        "zai", "Z.ai", (),
        (),
        ("session", "daily", "weekly", "web_searches"),
        "weekly", "#2563eb",
        detected_by_credential=True,
    ),
    # The command-code package installs `cmd`, `commandcode`, and
    # `command-code` together. `cmd` alone is too generic a name to count as
    # Command Code, and the other two always come with it.
    ProviderCatalogEntry(
        "commandcode", "Command Code", ("commandcode", "command-code"),
        ("~/.commandcode",),
        ("session", "weekly"),
        "weekly", "#f97316",
    ),
    ProviderCatalogEntry(
        "tokenharbor", "Token Harbor", (),
        (),
        ("weekly",),
        "weekly", "#0ea5e9",
        detected_by_credential=True,
    ),
)

CATALOG_BY_ID = {entry.provider_id: entry for entry in PROVIDER_CATALOG}
PROVIDER_IDS = tuple(CATALOG_BY_ID)


def catalog_json() -> list[dict]:
    return [entry.as_dict() for entry in PROVIDER_CATALOG]
