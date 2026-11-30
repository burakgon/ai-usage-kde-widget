.pragma library

var providers = [
    {
        provider_id: "claude", display_name: "Claude Code",
        icon: "provider-claude.svg", color: "#d97757", default_metric: "weekly",
        metrics: [
            { id: "session", title: "Session", short_label: "S" },
            { id: "weekly", title: "Weekly", short_label: "W" },
            { id: "sonnet", title: "Sonnet", short_label: "So" },
            { id: "fable", title: "Fable", short_label: "F" },
            { id: "extra_usage", title: "Extra Usage", short_label: "E" },
            { id: "resets", title: "Resets", short_label: "R" }
        ]
    },
    {
        provider_id: "codex", display_name: "Codex",
        icon: "provider-codex.svg", color: "#10a37f", default_metric: "weekly",
        metrics: [
            { id: "session", title: "Session", short_label: "S" },
            { id: "weekly", title: "Weekly", short_label: "W" },
            { id: "spark", title: "Spark", short_label: "Sp" },
            { id: "spark_weekly", title: "Spark Weekly", short_label: "SpW" },
            { id: "credits", title: "Credits", short_label: "C" },
            { id: "resets", title: "Resets", short_label: "R" }
        ]
    },
    {
        provider_id: "cursor", display_name: "Cursor",
        icon: "provider-cursor.svg", color: "#5b5bd6", default_metric: "total_usage",
        metrics: [
            { id: "total_usage", title: "Total Usage", short_label: "T" },
            { id: "auto_usage", title: "Auto Usage", short_label: "A" },
            { id: "api_usage", title: "API Usage", short_label: "API" },
            { id: "extra_usage", title: "Extra Usage", short_label: "E" }
        ]
    },
    {
        provider_id: "antigravity", display_name: "Antigravity",
        icon: "provider-antigravity.svg", color: "#4285f4", default_metric: "weekly",
        metrics: [
            { id: "session", title: "Session", short_label: "S" },
            { id: "weekly", title: "Weekly", short_label: "W" },
            { id: "argon_weekly", title: "Argon Weekly", short_label: "ArW" },
            { id: "claude_pool", title: "Claude", short_label: "Cl" },
            { id: "claude_pool_weekly", title: "Claude Weekly", short_label: "ClW" }
        ]
    },
    {
        provider_id: "copilot", display_name: "GitHub Copilot",
        icon: "provider-copilot.svg", color: "#8957e5", default_metric: "credits",
        metrics: [
            { id: "credits", title: "Credits", short_label: "C" },
            { id: "chat", title: "Chat", short_label: "Ch" },
            { id: "completions", title: "Completions", short_label: "Co" }
        ]
    },
    {
        provider_id: "devin", display_name: "Devin",
        icon: "provider-devin.svg", color: "#2f81f7", default_metric: "weekly",
        metrics: [
            { id: "daily", title: "Daily", short_label: "D" },
            { id: "weekly", title: "Weekly", short_label: "W" }
        ]
    },
    {
        provider_id: "grok", display_name: "Grok",
        icon: "provider-grok.svg", color: "#111111", default_metric: "weekly",
        metrics: [
            { id: "weekly", title: "Weekly", short_label: "W" }
        ]
    },
    {
        provider_id: "kiro", display_name: "Kiro",
        icon: "provider-kiro.svg", color: "#9046ff", default_metric: "credits",
        metrics: [
            { id: "credits", title: "Credits", short_label: "C" },
            { id: "free_trial", title: "Free Trial", short_label: "FT" },
            { id: "extra_usage", title: "Extra Usage", short_label: "E" }
        ]
    },
    {
        provider_id: "zai", display_name: "Z.ai",
        icon: "provider-zai.svg", color: "#2563eb", default_metric: "weekly",
        metrics: [
            { id: "session", title: "Session", short_label: "S" },
            { id: "daily", title: "Daily", short_label: "D" },
            { id: "weekly", title: "Weekly", short_label: "W" },
            { id: "web_searches", title: "Web Searches", short_label: "WS" }
        ]
    },
    {
        provider_id: "commandcode", display_name: "Command Code",
        icon: "provider-commandcode.svg", color: "#f97316", default_metric: "weekly",
        metrics: [
            { id: "session", title: "Session", short_label: "S" },
            { id: "weekly", title: "Weekly", short_label: "W" }
        ]
    },
    {
        provider_id: "tokenharbor", display_name: "Token Harbor",
        icon: "provider-tokenharbor.svg", color: "#0ea5e9", default_metric: "weekly",
        metrics: [
            { id: "weekly", title: "Weekly", short_label: "W" }
        ]
    }
]

// Providers added after a release that stored its own tracking list. A
// schema upgrade tracks each once; turning one off later is kept.
var addedInSchema = {
    3: ["kiro", "zai", "commandcode", "tokenharbor"]
}

function byId(providerId) {
    for (let index = 0; index < providers.length; index++) {
        if (providers[index].provider_id === providerId)
            return providers[index]
    }
    return null
}

function metric(providerId, metricId) {
    const provider = byId(providerId)
    if (!provider)
        return null
    for (let index = 0; index < provider.metrics.length; index++) {
        if (provider.metrics[index].id === metricId)
            return provider.metrics[index]
    }
    return null
}

function providerIds() {
    const result = []
    for (let index = 0; index < providers.length; index++)
        result.push(providers[index].provider_id)
    return result
}
