import QtQuick
import QtTest
import "../../plasmoid/contents/ui/ProviderCatalog.js" as Catalog

TestCase {
    name: "ProviderCatalog"

    function test_referenceProviderOrder() {
        compare(Catalog.providers.length, 11)
        compare(Catalog.providers[0].provider_id, "claude")
        compare(Catalog.providers[1].provider_id, "codex")
        compare(Catalog.providers[6].provider_id, "grok")
        compare(Catalog.providers[7].provider_id, "kiro")
        compare(Catalog.providers[8].provider_id, "zai")
        compare(Catalog.providers[9].provider_id, "commandcode")
        compare(Catalog.providers[10].provider_id, "tokenharbor")
    }

    function test_metricDefaultsAndShortLabels() {
        compare(Catalog.byId("cursor").default_metric, "total_usage")
        compare(Catalog.byId("copilot").default_metric, "credits")
        compare(Catalog.byId("kiro").default_metric, "credits")
        compare(Catalog.metric("codex", "spark_weekly").short_label, "SpW")
        compare(Catalog.metric("antigravity", "argon_weekly").short_label, "ArW")
        compare(Catalog.metric("claude", "resets").short_label, "R")
        verify(Catalog.metric("grok", "session") === null)
    }

    function test_everyProviderHasAnIcon() {
        for (const provider of Catalog.providers)
            compare(provider.icon, "provider-" + provider.provider_id + ".svg")
    }
}
