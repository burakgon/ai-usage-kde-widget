import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasma5support as Plasma5Support
import org.kde.kirigami as Kirigami
import "ProviderCatalog.js" as Catalog
import "UsageLogic.js" as Logic

PlasmoidItem {
    id: root

    property var snapshot: ({
        "schema_version": 2,
        "catalog": Catalog.providers,
        "installed_provider_ids": [],
        "providers": []
    })
    property var providerStates: ({})
    property var lastGoodProviders: ({})
    property var cooldownUntil: ({})
    // Consecutive Claude rate limits; Anthropic keeps its own penalty, so
    // repeated limits wait progressively longer.
    property var rateLimitStrikes: ({})
    // Banked-reset details read at most hourly, held in memory only.
    property var resetCaches: ({})
    property var pendingResetDetails: ({})
    // The stored-login tag a Claude rate-limit wait started with. A new sign-in
    // changes it and ends the wait, as it starts a fresh budget.
    property var cooldownTags: ({})
    property bool hasData: false
    property string lastError: ""
    property date lastUpdate: new Date(0)
    property var updateInfo: null
    property string updateError: ""
    property bool updateChecking: false
    property bool refreshing: false
    // A settings change waiting for the running refresh, which saves the
    // shared reading with the settings it started with.
    property bool shareQueued: false
    // Countdowns and forecasts are re-evaluated against this clock.
    property double now: Date.now()

    readonly property string version: "2.2.1"
    readonly property int refreshInterval: normalizedRefresh(
        Plasmoid.configuration.refreshInterval || 300
    )
    readonly property string usageMode:
        Plasmoid.configuration.usageMode === "used" ? "used" : "remaining"
    readonly property bool usageSharing: Plasmoid.configuration.usageSharing === true
    readonly property var providerOrder: Logic.normalizedOrder(
        Logic.parseJson(Plasmoid.configuration.providerOrder, [])
    )
    readonly property var trackedProviders: Logic.knownIds(
        Logic.parseJson(Plasmoid.configuration.trackedProviders, Catalog.providerIds())
    )
    readonly property var panelProviders: Logic.knownIds(
        Logic.parseJson(Plasmoid.configuration.panelProviders, ["claude", "codex"])
    )
    readonly property var configuredMetrics: {
        const parsed = Logic.parseJson(Plasmoid.configuration.providerMetrics, null)
        return parsed && typeof parsed === "object" && !Array.isArray(parsed)
            ? parsed : {"claude": ["weekly"], "codex": ["weekly"]}
    }
    readonly property var installedProviderIds: root.snapshot.installed_provider_ids || []
    readonly property var visibleProviders: {
        const result = []
        for (const providerId of root.providerOrder) {
            if (root.installedProviderIds.indexOf(providerId) >= 0
                    && root.trackedProviders.indexOf(providerId) >= 0
                    && root.providerStates[providerId]) {
                result.push(root.providerStates[providerId])
            }
        }
        return result
    }
    readonly property var compactGroups: {
        const result = []
        for (const providerId of root.providerOrder) {
            if (root.panelProviders.indexOf(providerId) < 0
                    || root.trackedProviders.indexOf(providerId) < 0
                    || (root.hasData && root.installedProviderIds.indexOf(providerId) < 0)) {
                continue
            }
            const metrics = root.selectedMetrics(providerId)
            if (metrics.length === 0)
                continue
            const descriptor = Catalog.byId(providerId)
            const provider = root.providerStates[providerId] || null
            result.push({
                provider_id: providerId,
                descriptor: descriptor,
                provider: provider,
                stale: !!provider && provider.status === "stale",
                readings: Logic.panelReadings(
                    provider,
                    metrics,
                    descriptor.default_metric,
                    root.usageMode,
                    root.now
                )
            })
        }
        return result
    }

    function normalizedRefresh(value) {
        const choices = [60, 300, 900, 1800, 3600]
        let closest = choices[0]
        for (const choice of choices) {
            if (Math.abs(choice - value) < Math.abs(closest - value))
                closest = choice
        }
        return closest
    }

    function selectedMetrics(providerId) {
        const configured = root.configuredMetrics[providerId]
        if (!Array.isArray(configured))
            return []
        return configured.filter(metricId => Catalog.metric(providerId, metricId) !== null)
    }

    function metricTitle(providerId, metricId) {
        const metric = Catalog.metric(providerId, metricId)
        return metric ? metric.title : metricId
    }

    function providerIconSource(providerId) {
        const descriptor = Catalog.byId(providerId)
        return descriptor ? Qt.resolvedUrl("../images/" + descriptor.icon) : "speedometer"
    }

    // MARK: - Presentation shared by the panel, popup, and tooltip

    function barColor(rawUsed) {
        const severity = Logic.severity(rawUsed)
        if (severity === "critical")
            return Kirigami.Theme.negativeTextColor
        if (severity === "warning")
            return Kirigami.Theme.neutralTextColor
        return Kirigami.Theme.highlightColor
    }

    function valueColor(rawUsed) {
        const severity = Logic.severity(rawUsed)
        if (severity === "critical")
            return Kirigami.Theme.negativeTextColor
        if (severity === "warning")
            return Kirigami.Theme.neutralTextColor
        return Kirigami.Theme.textColor
    }

    function formatPercent(value, precise) {
        const rounded = precise ? Math.round(value * 10) / 10 : Math.round(value)
        const decimals = rounded % 1 === 0 ? 0 : 1
        return i18nc("@label percentage", "%1%", Number(rounded).toLocaleString(Qt.locale(), "f", decimals))
    }

    function formatMoney(amount, currency) {
        return Number(amount || 0).toLocaleCurrencyString(Qt.locale(), Logic.currencySymbol(currency))
    }

    function formatCount(value) {
        return Number(value || 0).toLocaleString(Qt.locale(), "f", 0)
    }

    function countdownText(targetMs) {
        const parts = Logic.countdown(targetMs, root.now)
        if (!parts)
            return ""
        if (parts.days > 0)
            return parts.hours > 0
                ? i18nc("@label duration", "%1d %2h", parts.days, parts.hours)
                : i18nc("@label duration", "%1d", parts.days)
        if (parts.hours > 0)
            return i18nc("@label duration", "%1h %2m", parts.hours, parts.minutes)
        return i18nc("@label duration", "%1m", parts.minutes)
    }

    function readingText(reading) {
        if (!reading)
            return "—"
        if (reading.type === "percentage")
            return root.formatPercent(reading.value, false)
        if (reading.type === "money")
            return root.formatMoney(reading.value, reading.currency)
        if (reading.type === "credits")
            return root.formatMoney(reading.usd, "USD")
        if (reading.type === "resets")
            return i18nc("@label banked usage-limit resets in the panel", "↻%1", reading.value)
        return "—"
    }

    function retryText(iso) {
        const target = Date.parse(iso)
        if (!isFinite(target))
            return ""
        const left = root.countdownText(target)
        return left ? i18nc("@info", "Retry in %1.", left) : i18nc("@info", "Ready to retry.")
    }

    // MARK: - Refresh

    function activeProviderIds() {
        const nowMs = Date.now()
        const result = []
        for (const providerId of root.providerOrder) {
            if (root.trackedProviders.indexOf(providerId) < 0)
                continue
            if (root.hasData && root.installedProviderIds.indexOf(providerId) < 0)
                continue
            // Anthropic budgets the usage endpoint per account, so a cooldown
            // holds for manual refreshes too.
            if (Number(root.cooldownUntil[providerId] || 0) > nowMs)
                continue
            result.push(providerId)
        }
        return result
    }

    function refresh() {
        const providerIds = activeProviderIds()
        const tagged = root.trackedProviders.indexOf("claude") >= 0 ? ["claude"] : []
        const waitingForLogin = tagged.some(
            providerId => Number(root.cooldownUntil[providerId] || 0) > Date.now()
        )
        if (root.hasData && providerIds.length === 0 && !waitingForLogin) {
            // Nothing to read now, as during a rate-limit wait. Saving the
            // shared reading again still tells other apps the widget runs.
            if (root.usageSharing)
                root.syncShare()
            return
        }
        const details = Logic.dueResetDetails(
            providerIds,
            root.resetCaches,
            root.providerStates,
            Date.now()
        )
        let command = "python3 -m ai_usage_kde --json --providers=" + providerIds.join(",")
        if (details.length > 0)
            command += " --reset-details=" + details.join(",")
        if (tagged.length > 0)
            command += " --login-tags=" + tagged.join(",")
        if (root.usageSharing)
            command += " --share" + root.shareArguments()
        const pending = Object.assign({}, root.pendingResetDetails)
        pending[command] = details
        root.pendingResetDetails = pending
        root.refreshing = true
        usageSource.connectSource(command)
    }

    function applySnapshot(payload, requestedDetails) {
        if (!payload || payload.schema_version !== 2)
            throw new Error("Unsupported helper schema")
        const nowMs = Date.now()
        const states = Object.assign({}, root.providerStates)
        const goods = Object.assign({}, root.lastGoodProviders)
        const cooldowns = Object.assign({}, root.cooldownUntil)
        const strikes = Object.assign({}, root.rateLimitStrikes)
        const caches = Object.assign({}, root.resetCaches)
        const cooldownTags = Object.assign({}, root.cooldownTags)
        const tags = payload.login_tags || {}

        for (const result of payload.providers || []) {
            const current = Object.assign({}, result)
            const providerId = current.provider_id
            caches[providerId] = Logic.updatedResetCache(
                providerId,
                caches[providerId],
                current,
                requestedDetails.indexOf(providerId) >= 0,
                nowMs
            )
            if (current.status === "ok") {
                current.resets = Logic.resolvedResets(providerId, current, caches[providerId])
                const metrics = (current.available_metrics || []).slice()
                if (current.resets && metrics.indexOf("resets") < 0)
                    metrics.push("resets")
                current.available_metrics = metrics
                current.stale = false
                states[providerId] = current
                goods[providerId] = current
                delete cooldowns[providerId]
                delete strikes[providerId]
                delete cooldownTags[providerId]
                // Claude's next read waits as a rate limit's does: for manual
                // refreshes too, and a new sign-in ends the wait.
                const nextRead = Logic.nextReadMs(providerId, nowMs)
                if (nextRead > 0) {
                    cooldowns[providerId] = nextRead
                    if (tags[providerId])
                        cooldownTags[providerId] = tags[providerId]
                }
                continue
            }
            if (current.failure_kind === "rate_limited") {
                let retry = Date.parse(current.retry_at)
                if (!isFinite(retry))
                    retry = nowMs + 5 * 60 * 1000
                if (providerId === "claude") {
                    strikes[providerId] = (strikes[providerId] || 0) + 1
                    retry = Math.max(retry, nowMs + Logic.backoffMs(strikes[providerId]))
                }
                cooldowns[providerId] = retry
                current.retry_at = new Date(retry).toISOString()
                if (tags[providerId])
                    cooldownTags[providerId] = tags[providerId]
            }
            const preserves = current.failure_kind === "transient"
                || current.failure_kind === "rate_limited"
                || current.failure_kind === "invalid_response"
            if (preserves && goods[providerId]) {
                states[providerId] = Object.assign({}, goods[providerId], {
                    status: "stale",
                    stale: true,
                    failure_kind: current.failure_kind,
                    error_message: current.error_message,
                    retry_at: current.retry_at
                })
            } else {
                current.stale = false
                states[providerId] = current
                if (!preserves)
                    delete goods[providerId]
            }
        }

        const waits = Logic.cooldownsAfterLoginChanges(cooldowns, cooldownTags, tags, nowMs)
        for (const providerId of waits.lifted)
            delete strikes[providerId]

        root.providerStates = states
        root.lastGoodProviders = goods
        root.cooldownUntil = waits.cooldowns
        root.rateLimitStrikes = strikes
        root.cooldownTags = waits.cooldownTags
        root.resetCaches = caches
        root.snapshot = {
            schema_version: 2,
            generated_at: payload.generated_at,
            catalog: payload.catalog && payload.catalog.length ? payload.catalog : Catalog.providers,
            installed_provider_ids: payload.installed_provider_ids || [],
            providers: payload.providers || []
        }
        root.hasData = true
        root.lastError = ""
        root.lastUpdate = new Date()
        root.now = Date.now()
        if (waits.lifted.length > 0)
            Qt.callLater(root.refresh)
    }

    // MARK: - Sharing

    // The settings the helper saves the shared reading with. Readings never go
    // on a command line, which other accounts can see: the helper carries them
    // in the file itself.
    function shareArguments() {
        const order = root.providerOrder.filter(
            providerId => root.trackedProviders.indexOf(providerId) >= 0
        )
        const panel = []
        for (const providerId of order) {
            if (root.panelProviders.indexOf(providerId) < 0)
                continue
            const metrics = root.selectedMetrics(providerId)
            if (metrics.length > 0)
                panel.push(providerId + ":" + metrics.join("+"))
        }
        return " --share-order=" + order.join(",")
            + " --share-panel=" + panel.join(",")
            + " --share-mode=" + (root.usageMode === "used" ? "used" : "left")
            + " --share-interval=" + root.refreshInterval
    }

    // Saves the last reading again under the current settings, or removes it
    // when sharing is off. Neither reads a login or uses the network.
    function syncShare() {
        if (root.refreshing) {
            root.shareQueued = true
            return
        }
        shareSource.connectSource(root.usageSharing
            ? "python3 -m ai_usage_kde --share-only" + root.shareArguments()
            : "python3 -m ai_usage_kde --share-remove")
    }

    function setUsageMode(mode) {
        Plasmoid.configuration.usageMode = mode === "used" ? "used" : "remaining"
    }

    function checkForUpdates() {
        root.updateChecking = true
        root.updateError = ""
        updateSource.connectSource("python3 -m ai_usage_kde --check-update")
    }

    function openUpdate() {
        const url = root.updateInfo && root.updateInfo.release_url
            ? root.updateInfo.release_url
            : "https://github.com/burakgon/ai-usage-kde-widget/releases"
        Qt.openUrlExternally(url)
    }

    function migrateConfiguration() {
        const version = Number(Plasmoid.configuration.configSchemaVersion || 2)
        if (version >= 3)
            return
        const stored = Logic.parseJson(Plasmoid.configuration.trackedProviders, null)
        if (Array.isArray(stored)) {
            const migrated = Logic.migratedTracked(stored, version)
            if (JSON.stringify(migrated) !== JSON.stringify(stored))
                Plasmoid.configuration.trackedProviders = JSON.stringify(migrated)
        }
        Plasmoid.configuration.configSchemaVersion = 3
    }

    Plasma5Support.DataSource {
        id: usageSource
        engine: "executable"
        connectedSources: []
        onNewData: (source, data) => {
            usageSource.disconnectSource(source)
            const pending = Object.assign({}, root.pendingResetDetails)
            const requested = pending[source] || []
            delete pending[source]
            root.pendingResetDetails = pending
            root.refreshing = usageSource.connectedSources.length > 0
            const code = data["exit code"]
            const output = (data["stdout"] || "").toString()
            if (code === 0 && output.trim().length > 0) {
                try {
                    root.applySnapshot(JSON.parse(output), requested)
                } catch (error) {
                    root.lastError = i18n("Could not read the helper's output.")
                }
            } else {
                const errorText = (data["stderr"] || "").toString().trim()
                root.lastError = errorText.length > 0
                    ? errorText.split("\n").pop()
                    : i18n("The helper exited with code %1.", code)
            }
            if (root.shareQueued && !root.refreshing) {
                root.shareQueued = false
                root.syncShare()
            }
        }
    }

    Plasma5Support.DataSource {
        id: shareSource
        engine: "executable"
        connectedSources: []
        onNewData: (source, data) => shareSource.disconnectSource(source)
    }

    Plasma5Support.DataSource {
        id: updateSource
        engine: "executable"
        connectedSources: []
        onNewData: (source, data) => {
            updateSource.disconnectSource(source)
            root.updateChecking = false
            try {
                const payload = JSON.parse((data["stdout"] || "").toString())
                root.updateInfo = payload.update || null
                root.updateError = root.updateInfo && root.updateInfo.error
                    ? root.updateInfo.error : ""
            } catch (error) {
                root.updateError = i18n("Could not check for updates.")
            }
        }
    }

    Timer {
        interval: root.refreshInterval * 1000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: root.refresh()
    }

    Timer {
        interval: 30 * 1000
        running: true
        repeat: true
        onTriggered: root.now = Date.now()
    }

    Timer {
        interval: 24 * 60 * 60 * 1000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: root.checkForUpdates()
    }

    // Shares these readings with the widget's settings page, in memory only, so
    // the page never starts a second helper that could race this one or skip
    // a rate-limit wait. Triggering it refreshes.
    PlasmaCore.Action {
        id: statusChannel
        text: i18n("Refresh Now")
        visible: false
        property string summary: JSON.stringify({
            loaded: root.hasData,
            refreshing: root.refreshing,
            installed: root.installedProviderIds,
            states: root.providerStates
        })
        onTriggered: root.refresh()
    }

    Timer {
        id: firstRunSettingsTimer
        interval: 1200
        repeat: false
        onTriggered: Plasmoid.internalAction("configure").trigger()
    }

    Component.onCompleted: {
        Plasmoid.setInternalAction("aiUsageStatus", statusChannel)
        root.migrateConfiguration()
        if (Plasmoid.configuration.refreshInterval !== root.refreshInterval)
            Plasmoid.configuration.refreshInterval = root.refreshInterval
        if (!Plasmoid.configuration.initialSetupComplete) {
            Plasmoid.configuration.initialSetupComplete = true
            firstRunSettingsTimer.start()
        }
        // A shared reading left by a session that ended with sharing on.
        if (!root.usageSharing)
            root.syncShare()
    }

    onTrackedProvidersChanged: root.refresh()
    onUsageSharingChanged: {
        if (root.usageSharing)
            root.refresh()
        else
            root.syncShare()
    }
    onUsageModeChanged: if (root.usageSharing) Qt.callLater(root.syncShare)
    onProviderOrderChanged: if (root.usageSharing) Qt.callLater(root.syncShare)
    onPanelProvidersChanged: if (root.usageSharing) Qt.callLater(root.syncShare)
    onConfiguredMetricsChanged: if (root.usageSharing) Qt.callLater(root.syncShare)
    onRefreshIntervalChanged: if (root.usageSharing) Qt.callLater(root.syncShare)
    onExpandedChanged: {
        root.now = Date.now()
        if (root.expanded)
            root.refresh()
    }

    Plasmoid.icon: "speedometer"
    Plasmoid.busy: !root.hasData && root.lastError === ""
    toolTipMainText: i18n("AI Usage")
    toolTipSubText: {
        if (root.lastError !== "" && !root.hasData)
            return i18n("Error: %1", root.lastError)
        if (!root.hasData)
            return i18n("Loading…")
        if (root.compactGroups.length === 0)
            return i18n("No panel metrics selected.")
        const lines = []
        for (const group of root.compactGroups) {
            const values = group.readings.map(reading => {
                let text = root.metricTitle(group.provider_id, reading.metric)
                    + " " + root.readingText(reading)
                if (reading.atRisk)
                    text += " " + i18nc("@info:tooltip", "(runs out before it resets)")
                return text
            })
            let line = group.descriptor.display_name + ": "
                + (values.length > 0 ? values.join(" · ") : "—")
            if (group.stale)
                line += " " + i18nc("@info:tooltip", "(last reading)")
            lines.push(line)
        }
        return lines.join("\n")
    }

    compactRepresentation: CompactRepresentation {}
    fullRepresentation: FullRepresentation {}

    Plasmoid.contextualActions: [
        PlasmaCore.Action {
            text: i18n("Refresh Now")
            icon.name: "view-refresh"
            onTriggered: root.refresh()
        },
        PlasmaCore.Action {
            visible: !!root.updateInfo && root.updateInfo.update_available
            text: i18n("Update Available…")
            icon.name: "software-update-available"
            onTriggered: root.openUpdate()
        }
    ]
}
