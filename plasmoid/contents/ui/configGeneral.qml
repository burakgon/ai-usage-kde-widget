import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kcmutils as KCM
import org.kde.kirigami as Kirigami
import org.kde.plasma.plasmoid
import org.kde.plasma.plasma5support as Plasma5Support
import "ProviderCatalog.js" as Catalog
import "UsageLogic.js" as Logic

KCM.ScrollViewKCM {
    id: page

    property string cfg_trackedProviders: JSON.stringify(Catalog.providerIds())
    property string cfg_trackedProvidersDefault: JSON.stringify(Catalog.providerIds())
    property string cfg_panelProviders: "[\"claude\",\"codex\"]"
    property string cfg_panelProvidersDefault: "[\"claude\",\"codex\"]"
    property string cfg_providerMetrics: "{\"claude\":[\"weekly\"],\"codex\":[\"weekly\"]}"
    property string cfg_providerMetricsDefault: "{\"claude\":[\"weekly\"],\"codex\":[\"weekly\"]}"
    property string cfg_providerOrder: "[]"
    property string cfg_providerOrderDefault: "[]"
    property string cfg_usageMode: "remaining"
    property string cfg_usageModeDefault: "remaining"
    property int cfg_refreshInterval: 300
    property int cfg_refreshIntervalDefault: 300
    property bool cfg_usageSharing: false
    property bool cfg_usageSharingDefault: false
    property int cfg_configSchemaVersion: 3
    property int cfg_configSchemaVersionDefault: 2
    property bool cfg_initialSetupComplete: false
    property bool cfg_initialSetupCompleteDefault: false

    readonly property string version: "2.2.1"
    readonly property var catalogModel: Catalog.providers
    // The widget's own readings, shared in memory. The page never runs a
    // second helper: it could race the widget's token refreshes or skip a
    // rate-limit wait.
    readonly property var statusChannel: Plasmoid.internalAction("aiUsageStatus")
    readonly property var widgetStatus: Logic.parseJson(
        page.statusChannel ? page.statusChannel.summary : "", null
    )
    readonly property var installedProviderIds: page.widgetStatus ? page.widgetStatus.installed || [] : []
    readonly property var providerResults: page.widgetStatus ? page.widgetStatus.states || {} : ({})
    readonly property bool statusLoaded: !!page.widgetStatus && !!page.widgetStatus.loaded
    readonly property bool checkingProviders: !!page.widgetStatus && !!page.widgetStatus.refreshing
    property var updateInfo: null
    property string updateMessage: ""
    property bool checkingUpdate: false
    readonly property var refreshChoices: [
        { value: 60, text: i18n("Every minute") },
        { value: 300, text: i18n("Every 5 minutes") },
        { value: 900, text: i18n("Every 15 minutes") },
        { value: 1800, text: i18n("Every 30 minutes") },
        { value: 3600, text: i18n("Every hour") }
    ]

    // MARK: - Configuration

    function tracked() {
        return Logic.knownIds(Logic.parseJson(page.cfg_trackedProviders, Catalog.providerIds()))
    }

    function panel() {
        return Logic.knownIds(Logic.parseJson(page.cfg_panelProviders, ["claude", "codex"]))
    }

    function metrics() {
        const parsed = Logic.parseJson(page.cfg_providerMetrics, {})
        return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {}
    }

    function withMember(list, value, enabled) {
        const result = list.filter(item => item !== value)
        if (enabled)
            result.push(value)
        return result
    }

    function descriptor(providerId) {
        for (const item of page.catalogModel) {
            if (item.provider_id === providerId)
                return item
        }
        return Catalog.byId(providerId)
    }

    function setTracked(providerId, enabled) {
        page.cfg_trackedProviders = JSON.stringify(page.withMember(page.tracked(), providerId, enabled))
        if (!enabled)
            page.cfg_panelProviders = JSON.stringify(page.withMember(page.panel(), providerId, false))
    }

    function selectedMetrics(providerId) {
        const result = page.metrics()[providerId]
        return Array.isArray(result) ? result : []
    }

    function setPanel(providerId, enabled) {
        const selections = page.metrics()
        if (enabled) {
            page.cfg_trackedProviders = JSON.stringify(page.withMember(page.tracked(), providerId, true))
            if (!Array.isArray(selections[providerId]) || selections[providerId].length === 0) {
                selections[providerId] = [page.descriptor(providerId).default_metric]
                page.cfg_providerMetrics = JSON.stringify(selections)
            }
        }
        page.cfg_panelProviders = JSON.stringify(page.withMember(page.panel(), providerId, enabled))
    }

    function setMetric(providerId, metricId, enabled) {
        const selections = page.metrics()
        const order = (page.descriptor(providerId).metrics || []).map(metric => metric.id)
        const selected = page.withMember(page.selectedMetrics(providerId), metricId, enabled)
            .sort((left, right) => order.indexOf(left) - order.indexOf(right))
        if (selected.length > 0)
            selections[providerId] = selected
        else
            delete selections[providerId]
        page.cfg_providerMetrics = JSON.stringify(selections)
        if (enabled) {
            page.cfg_trackedProviders = JSON.stringify(page.withMember(page.tracked(), providerId, true))
            page.cfg_panelProviders = JSON.stringify(page.withMember(page.panel(), providerId, true))
        } else if (selected.length === 0) {
            page.cfg_panelProviders = JSON.stringify(page.withMember(page.panel(), providerId, false))
        }
    }

    function refreshIndex(value) {
        for (let index = 0; index < page.refreshChoices.length; index++) {
            if (page.refreshChoices[index].value === value)
                return index
        }
        return 1
    }

    // MARK: - Order

    function fillProviderModel() {
        providerModel.clear()
        for (const providerId of Logic.normalizedOrder(Logic.parseJson(page.cfg_providerOrder, [])))
            providerModel.append({ providerId: providerId })
    }

    function saveOrder() {
        const ids = []
        for (let index = 0; index < providerModel.count; index++)
            ids.push(providerModel.get(index).providerId)
        page.cfg_providerOrder = JSON.stringify(ids)
    }

    function moveProvider(fromIndex, toIndex) {
        if (toIndex < 0 || toIndex >= providerModel.count || fromIndex === toIndex)
            return
        providerModel.move(fromIndex, toIndex, 1)
        page.saveOrder()
    }

    // MARK: - Status

    function status(providerId) {
        const descriptor = page.descriptor(providerId)
        if (page.tracked().indexOf(providerId) < 0)
            return { text: i18nc("@info:status provider not tracked", "Off"), icon: "media-playback-pause-symbolic", tone: "muted", detail: "" }
        if (!page.statusLoaded)
            return { text: i18nc("@info:status", "Checking…"), icon: "chronometer", tone: "muted", detail: "" }
        if (page.installedProviderIds.indexOf(providerId) < 0) {
            return descriptor && descriptor.detected_by_credential
                ? { text: i18nc("@info:status", "No key found"), icon: "dialog-password", tone: "muted", detail: "" }
                : { text: i18nc("@info:status", "Not installed"), icon: "list-remove", tone: "muted", detail: "" }
        }
        const result = page.providerResults[providerId]
        if (!result)
            return { text: page.checkingProviders ? i18nc("@info:status", "Checking…") : i18nc("@info:status", "Waiting for usage"), icon: "chronometer", tone: "muted", detail: "" }
        if (result.status === "ok") {
            return {
                text: result.plan ? i18nc("@info:status", "Connected · %1", result.plan) : i18nc("@info:status", "Connected"),
                icon: "checkmark",
                tone: "positive",
                detail: ""
            }
        }
        if (result.status === "stale")
            return { text: i18nc("@info:status", "Showing the last reading"), icon: "data-warning", tone: "neutral", detail: result.error_message || "" }
        if (result.failure_kind === "authentication")
            return { text: i18nc("@info:status", "Not logged in"), icon: "user-offline-symbolic", tone: "neutral", detail: result.error_message || "" }
        if (result.failure_kind === "rate_limited")
            return { text: i18nc("@info:status", "Rate limited"), icon: "chronometer", tone: "neutral", detail: result.error_message || "" }
        return { text: i18nc("@info:status", "Temporarily unavailable"), icon: "data-warning", tone: "neutral", detail: result.error_message || "" }
    }

    function toneColor(tone) {
        if (tone === "positive")
            return Kirigami.Theme.positiveTextColor
        if (tone === "neutral")
            return Kirigami.Theme.neutralTextColor
        return Kirigami.Theme.disabledTextColor
    }

    function metricAvailable(providerId, metricId) {
        const result = page.providerResults[providerId]
        return !result || result.status !== "ok" || !Array.isArray(result.available_metrics)
            || result.available_metrics.indexOf(metricId) >= 0
            || (metricId === "resets" && (providerId === "claude" || providerId === "codex"))
    }

    function refreshProviders() {
        if (page.statusChannel)
            page.statusChannel.trigger()
    }

    function checkForUpdates() {
        page.checkingUpdate = true
        page.updateMessage = ""
        updateSource.connectSource("python3 -m ai_usage_kde --check-update")
    }

    Component.onCompleted: {
        let version = Number(page.cfg_configSchemaVersion || 2)
        if (version < 3) {
            const stored = Logic.parseJson(page.cfg_trackedProviders, null)
            if (Array.isArray(stored))
                page.cfg_trackedProviders = JSON.stringify(Logic.migratedTracked(stored, version))
        }
        page.cfg_configSchemaVersion = 3
        page.cfg_initialSetupComplete = true
        page.cfg_refreshInterval = page.refreshChoices[page.refreshIndex(page.cfg_refreshInterval)].value
        page.fillProviderModel()
    }

    ListModel {
        id: providerModel
    }

    Plasma5Support.DataSource {
        id: updateSource
        engine: "executable"
        connectedSources: []
        onNewData: (source, data) => {
            updateSource.disconnectSource(source)
            page.checkingUpdate = false
            try {
                const payload = JSON.parse((data["stdout"] || "").toString())
                page.updateInfo = payload.update || null
                if (page.updateInfo.error)
                    page.updateMessage = page.updateInfo.error
                else if (page.updateInfo.update_available)
                    page.updateMessage = i18n("Version %1 is available.", page.updateInfo.latest_version)
                else
                    page.updateMessage = i18n("AI Usage is up to date.")
            } catch (error) {
                page.updateMessage = i18n("Could not check for updates.")
            }
        }
    }

    view: ListView {
        id: providerList

        readonly property real inset: Kirigami.Units.largeSpacing

        clip: true
        spacing: Kirigami.Units.smallSpacing
        flickableDirection: Flickable.VerticalFlick
        model: providerModel
        reuseItems: false

        moveDisplaced: Transition {
            YAnimator {
                duration: Kirigami.Units.longDuration
                easing.type: Easing.InOutQuad
            }
        }

        header: Item {
            width: providerList.width
            implicitHeight: headerColumn.implicitHeight

            ColumnLayout {
                id: headerColumn
                anchors {
                    left: parent.left
                    right: parent.right
                    leftMargin: providerList.inset
                    rightMargin: providerList.inset
                }
                spacing: Kirigami.Units.largeSpacing

                Kirigami.FormLayout {
                    Layout.fillWidth: true

                    QQC2.ComboBox {
                        Kirigami.FormData.label: i18n("Show:")
                        model: [i18n("How much is left"), i18n("How much is used")]
                        currentIndex: page.cfg_usageMode === "used" ? 1 : 0
                        onActivated: page.cfg_usageMode = currentIndex === 1 ? "used" : "remaining"
                    }

                    QQC2.ComboBox {
                        Kirigami.FormData.label: i18n("Refresh:")
                        textRole: "text"
                        valueRole: "value"
                        model: page.refreshChoices
                        currentIndex: page.refreshIndex(page.cfg_refreshInterval)
                        onActivated: page.cfg_refreshInterval = currentValue
                    }

                    QQC2.CheckBox {
                        Kirigami.FormData.label: i18n("Sharing:")
                        text: i18n("Share with other apps")
                        checked: page.cfg_usageSharing
                        onToggled: page.cfg_usageSharing = checked
                    }

                    QQC2.Label {
                        Layout.fillWidth: true
                        text: i18n("Saves your limits to ~/.local/state/ai-usage/usage.json after every refresh, so terminals and other apps can show them. It never holds a sign-in token.")
                        wrapMode: Text.WordWrap
                        opacity: 0.7
                    }

                    QQC2.Label {
                        Kirigami.FormData.label: i18n("Startup:")
                        Layout.fillWidth: true
                        text: i18n("Starts with Plasma while the widget stays on a panel.")
                        wrapMode: Text.WordWrap
                    }
                }

                Kirigami.Separator {
                    Layout.fillWidth: true
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.smallSpacing

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0

                        Kirigami.Heading {
                            level: 2
                            text: i18n("Tools")
                        }
                        QQC2.Label {
                            Layout.fillWidth: true
                            text: i18n("Track the tools you use, pick what the panel shows, and drag to set their order.")
                            wrapMode: Text.WordWrap
                            opacity: 0.7
                        }
                    }
                    QQC2.Button {
                        text: page.checkingProviders ? i18n("Checking…") : i18n("Check Again")
                        icon.name: "view-refresh"
                        enabled: !page.checkingProviders
                        onClicked: page.refreshProviders()
                    }
                }

                Item {
                    implicitHeight: 0
                }
            }
        }

        delegate: Item {
            id: rowContainer

            required property string providerId
            required property int index

            width: providerList.width
            implicitHeight: rowItem.implicitHeight

            QQC2.Control {
                id: rowItem
                x: providerList.inset
                width: rowContainer.width - providerList.inset * 2

                readonly property string providerId: rowContainer.providerId
                readonly property var entry: page.descriptor(rowItem.providerId)
                readonly property bool isTracked: page.tracked().indexOf(rowItem.providerId) >= 0
                readonly property bool inPanel: page.panel().indexOf(rowItem.providerId) >= 0
                readonly property var providerStatus: page.status(rowItem.providerId)

                hoverEnabled: true
                focusPolicy: Qt.TabFocus
                padding: Kirigami.Units.largeSpacing
                Accessible.name: rowItem.entry ? rowItem.entry.display_name : rowItem.providerId
                Accessible.description: i18n("Press Alt+Up or Alt+Down to change the order.")

                Keys.onPressed: (event) => {
                    if (!(event.modifiers & Qt.AltModifier))
                        return
                    if (event.key === Qt.Key_Up) {
                        page.moveProvider(rowContainer.index, rowContainer.index - 1)
                        event.accepted = true
                    } else if (event.key === Qt.Key_Down) {
                        page.moveProvider(rowContainer.index, rowContainer.index + 1)
                        event.accepted = true
                    }
                }

                background: Rectangle {
                    radius: Kirigami.Units.cornerRadius
                    color: dragHandle.dragActive
                        ? Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g, Kirigami.Theme.highlightColor.b, 0.15)
                        : Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, rowItem.hovered ? 0.07 : 0.045)
                    border.width: rowItem.visualFocus ? 1 : 0
                    border.color: Kirigami.Theme.focusColor
                }

                contentItem: ColumnLayout {
                    spacing: Kirigami.Units.smallSpacing

                    RowLayout {
                        Layout.fillWidth: true
                        spacing: Kirigami.Units.largeSpacing

                        Kirigami.ListItemDragHandle {
                            id: dragHandle
                            listItem: rowItem
                            listView: providerList
                            onMoveRequested: (oldIndex, newIndex) => providerModel.move(oldIndex, newIndex, 1)
                            onDropped: page.saveOrder()
                            QQC2.ToolTip.text: i18n("Drag to reorder")
                            QQC2.ToolTip.visible: dragHover.hovered && !dragActive
                            QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay

                            HoverHandler {
                                id: dragHover
                            }
                        }

                        Kirigami.Icon {
                            source: rowItem.entry ? Qt.resolvedUrl("../images/" + rowItem.entry.icon) : "speedometer"
                            Layout.preferredWidth: Kirigami.Units.iconSizes.medium
                            Layout.preferredHeight: Kirigami.Units.iconSizes.medium
                            isMask: true
                            color: Kirigami.Theme.textColor
                            opacity: rowItem.isTracked ? 1 : 0.5
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 0

                            Kirigami.Heading {
                                Layout.fillWidth: true
                                level: 4
                                text: rowItem.entry ? rowItem.entry.display_name : rowItem.providerId
                                elide: Text.ElideRight
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: Kirigami.Units.smallSpacing / 2

                                Kirigami.Icon {
                                    source: rowItem.providerStatus.icon
                                    Layout.preferredWidth: Kirigami.Units.iconSizes.small
                                    Layout.preferredHeight: Kirigami.Units.iconSizes.small
                                    isMask: true
                                    color: page.toneColor(rowItem.providerStatus.tone)
                                }
                                QQC2.Label {
                                    Layout.fillWidth: true
                                    text: rowItem.providerStatus.detail !== ""
                                        ? i18nc("@info:status status and its reason", "%1 · %2", rowItem.providerStatus.text, rowItem.providerStatus.detail)
                                        : rowItem.providerStatus.text
                                    color: rowItem.providerStatus.tone === "muted" ? Kirigami.Theme.disabledTextColor : Kirigami.Theme.textColor
                                    font: Kirigami.Theme.smallFont
                                    elide: Text.ElideRight

                                    HoverHandler {
                                        id: statusHover
                                    }
                                    QQC2.ToolTip.text: rowItem.providerStatus.detail
                                    QQC2.ToolTip.visible: statusHover.hovered && rowItem.providerStatus.detail !== "" && truncated
                                    QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
                                }
                            }
                        }

                        QQC2.Switch {
                            text: i18nc("@option:check track this provider", "Track")
                            checked: rowItem.isTracked
                            onToggled: page.setTracked(rowItem.providerId, checked)
                        }
                        QQC2.Switch {
                            text: i18nc("@option:check show this provider in the panel", "Panel")
                            checked: rowItem.isTracked && rowItem.inPanel
                            onToggled: page.setPanel(rowItem.providerId, checked)
                        }
                    }

                    Flow {
                        Layout.fillWidth: true
                        Layout.leftMargin: dragHandle.width + Kirigami.Units.iconSizes.medium + Kirigami.Units.largeSpacing * 2
                        spacing: Kirigami.Units.smallSpacing

                        Repeater {
                            model: rowItem.entry ? rowItem.entry.metrics : []

                            delegate: QQC2.CheckBox {
                                id: metricCheck
                                required property var modelData
                                readonly property bool available: page.metricAvailable(rowItem.providerId, metricCheck.modelData.id)
                                text: metricCheck.modelData.title
                                opacity: metricCheck.available ? 1 : 0.6
                                checked: page.selectedMetrics(rowItem.providerId).indexOf(metricCheck.modelData.id) >= 0
                                onToggled: page.setMetric(rowItem.providerId, metricCheck.modelData.id, checked)
                                QQC2.ToolTip.text: metricCheck.available
                                    ? i18n("Show %1 in the panel", metricCheck.modelData.title)
                                    : i18n("This account doesn't report %1 right now.", metricCheck.modelData.title)
                                QQC2.ToolTip.visible: hovered
                                QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
                            }
                        }
                    }
                }
            }
        }

        footer: Item {
            width: providerList.width
            implicitHeight: footerColumn.implicitHeight

            ColumnLayout {
                id: footerColumn
                anchors {
                    left: parent.left
                    right: parent.right
                    leftMargin: providerList.inset
                    rightMargin: providerList.inset
                }
                spacing: Kirigami.Units.largeSpacing

                Item {
                    implicitHeight: Kirigami.Units.smallSpacing
                }
                Kirigami.Separator {
                    Layout.fillWidth: true
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Kirigami.Units.largeSpacing

                    Kirigami.Icon {
                        source: "speedometer"
                        Layout.preferredWidth: Kirigami.Units.iconSizes.large
                        Layout.preferredHeight: Kirigami.Units.iconSizes.large
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0

                        Kirigami.Heading {
                            level: 3
                            text: i18n("AI Usage %1", page.version)
                        }
                        QQC2.Label {
                            Layout.fillWidth: true
                            text: i18n("Reads the logins your tools already saved on this computer and asks only each provider's own usage endpoint. No account, analytics, or usage history.")
                            wrapMode: Text.WordWrap
                            opacity: 0.7
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true

                    QQC2.Button {
                        text: page.checkingUpdate ? i18n("Checking…") : i18n("Check for Updates")
                        icon.name: "software-update-available"
                        enabled: !page.checkingUpdate
                        onClicked: page.checkForUpdates()
                    }
                    QQC2.Button {
                        text: i18n("Source Code")
                        icon.name: "internet-services"
                        onClicked: Qt.openUrlExternally("https://github.com/burakgon/ai-usage-kde-widget")
                    }
                    Item {
                        Layout.fillWidth: true
                    }
                    QQC2.Button {
                        text: i18n("Remove Widget…")
                        icon.name: "edit-delete"
                        onClicked: {
                            const dialog = removeDialogFactory.createObject(page)
                            if (dialog)
                                dialog.open()
                        }
                    }
                }
                QQC2.Label {
                    visible: page.updateMessage !== ""
                    Layout.fillWidth: true
                    text: page.updateMessage
                    wrapMode: Text.WordWrap
                    opacity: 0.75
                }
                Item {
                    implicitHeight: Kirigami.Units.largeSpacing
                }
            }
        }
    }

    Component {
        id: removeDialogFactory

        QQC2.Dialog {
            parent: page
            anchors.centerIn: parent
            modal: true
            title: i18n("Remove AI Usage?")
            standardButtons: QQC2.Dialog.Cancel | QQC2.Dialog.Ok
            onAccepted: Plasmoid.internalAction("remove").trigger()
            onClosed: destroy()

            QQC2.Label {
                width: Kirigami.Units.gridUnit * 18
                text: i18n("This removes the widget from the panel. Your tools' logins are not changed.")
                wrapMode: Text.WordWrap
            }
        }
    }
}
