import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.plasma.plasmoid
import org.kde.plasma.components as PlasmaComponents
import org.kde.plasma.extras as PlasmaExtras
import org.kde.kirigami as Kirigami

PlasmaExtras.Representation {
    id: full

    Layout.minimumWidth: Kirigami.Units.gridUnit * 18
    Layout.minimumHeight: Kirigami.Units.gridUnit * 14
    Layout.preferredWidth: Kirigami.Units.gridUnit * 24
    Layout.preferredHeight: Kirigami.Units.gridUnit * 28

    header: PlasmaExtras.PlasmoidHeading {
        RowLayout {
            anchors.fill: parent
            spacing: Kirigami.Units.smallSpacing

            Kirigami.Heading {
                Layout.fillWidth: true
                Layout.leftMargin: Kirigami.Units.smallSpacing
                level: 1
                text: i18n("AI Usage")
                elide: Text.ElideRight
            }

            RowLayout {
                spacing: 0

                PlasmaComponents.ToolButton {
                    id: leftButton
                    text: i18nc("@option:radio show how much is left", "Left")
                    checkable: true
                    autoExclusive: true
                    checked: root.usageMode !== "used"
                    onClicked: {
                        root.setUsageMode("remaining")
                        leftButton.checked = Qt.binding(() => root.usageMode !== "used")
                    }
                    QQC2.ToolTip.text: i18n("Show how much of each limit is left")
                    QQC2.ToolTip.visible: hovered
                    QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
                }
                PlasmaComponents.ToolButton {
                    id: usedButton
                    text: i18nc("@option:radio show how much is used", "Used")
                    checkable: true
                    autoExclusive: true
                    checked: root.usageMode === "used"
                    onClicked: {
                        root.setUsageMode("used")
                        usedButton.checked = Qt.binding(() => root.usageMode === "used")
                    }
                    QQC2.ToolTip.text: i18n("Show how much of each limit is used")
                    QQC2.ToolTip.visible: hovered
                    QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
                }
            }

            Kirigami.Separator {
                Layout.fillHeight: true
                Layout.topMargin: Kirigami.Units.smallSpacing
                Layout.bottomMargin: Kirigami.Units.smallSpacing
            }

            PlasmaComponents.ToolButton {
                icon.name: "view-refresh"
                display: QQC2.AbstractButton.IconOnly
                text: i18n("Refresh Now")
                enabled: !root.refreshing
                onClicked: root.refresh()
                QQC2.ToolTip.text: text
                QQC2.ToolTip.visible: hovered
                QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
            }
            PlasmaComponents.ToolButton {
                icon.name: "configure"
                display: QQC2.AbstractButton.IconOnly
                text: i18n("Configure AI Usage…")
                onClicked: Plasmoid.internalAction("configure").trigger()
                QQC2.ToolTip.text: text
                QQC2.ToolTip.visible: hovered
                QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
            }
        }
    }

    contentItem: ColumnLayout {
        spacing: 0

        Kirigami.InlineMessage {
            Layout.fillWidth: true
            Layout.margins: Kirigami.Units.smallSpacing
            visible: !!root.updateInfo && root.updateInfo.update_available
            type: Kirigami.MessageType.Positive
            text: root.updateInfo
                ? i18n("AI Usage %1 is available.", root.updateInfo.latest_version)
                : ""
            actions: [
                Kirigami.Action {
                    text: i18n("View Release")
                    icon.name: "software-update-available"
                    onTriggered: root.openUpdate()
                }
            ]
        }

        PlasmaExtras.PlaceholderMessage {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.margins: Kirigami.Units.largeSpacing
            visible: !root.hasData && root.lastError !== ""
            iconName: "network-disconnect"
            text: i18n("Couldn't load usage")
            explanation: root.lastError
        }

        PlasmaExtras.PlaceholderMessage {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: !root.hasData && root.lastError === ""
            iconName: "speedometer"
            text: i18n("Reading your usage…")
        }

        PlasmaExtras.PlaceholderMessage {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.margins: Kirigami.Units.largeSpacing
            visible: root.hasData && root.installedProviderIds.length === 0
            iconName: "system-search"
            text: i18n("No supported tools found")
            explanation: i18n("Sign in to a supported AI coding tool, then refresh.")
        }

        PlasmaExtras.PlaceholderMessage {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.margins: Kirigami.Units.largeSpacing
            visible: root.hasData && root.installedProviderIds.length > 0
                && root.visibleProviders.length === 0
            iconName: "view-hidden"
            text: i18n("No tools are tracked")
            explanation: i18n("Choose the tools to track in the widget's settings.")
            helpfulAction: Kirigami.Action {
                text: i18n("Configure…")
                icon.name: "configure"
                onTriggered: Plasmoid.internalAction("configure").trigger()
            }
        }

        PlasmaComponents.ScrollView {
            id: providerScroll
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: root.hasData && root.visibleProviders.length > 0
            contentWidth: availableWidth
            QQC2.ScrollBar.horizontal.policy: QQC2.ScrollBar.AlwaysOff

            ColumnLayout {
                width: providerScroll.availableWidth
                spacing: Kirigami.Units.largeSpacing

                Repeater {
                    model: root.visibleProviders

                    delegate: ColumnLayout {
                        id: entry
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true
                        Layout.topMargin: entry.index === 0 ? Kirigami.Units.smallSpacing : 0
                        spacing: Kirigami.Units.largeSpacing

                        ProviderSection {
                            Layout.fillWidth: true
                            provider: entry.modelData
                            availableWidth: providerScroll.availableWidth
                        }

                        Kirigami.Separator {
                            Layout.fillWidth: true
                            visible: entry.index < root.visibleProviders.length - 1
                            opacity: 0.5
                        }
                    }
                }

                Item {
                    implicitHeight: Kirigami.Units.smallSpacing
                }
            }
        }
    }

    footer: PlasmaExtras.PlasmoidHeading {
        position: PlasmaComponents.ToolBar.Footer

        RowLayout {
            anchors.fill: parent
            spacing: Kirigami.Units.smallSpacing

            PlasmaComponents.BusyIndicator {
                visible: root.refreshing
                running: visible
                Layout.preferredWidth: Kirigami.Units.iconSizes.small
                Layout.preferredHeight: Kirigami.Units.iconSizes.small
            }
            PlasmaComponents.Label {
                Layout.fillWidth: true
                Layout.leftMargin: root.refreshing ? 0 : Kirigami.Units.smallSpacing
                text: root.hasData
                    ? i18nc("@info:status", "Updated %1",
                            Qt.formatTime(root.lastUpdate, Qt.locale().timeFormat(Locale.ShortFormat)))
                    : i18nc("@info:status", "Reading your usage…")
                font: Kirigami.Theme.smallFont
                opacity: 0.65
                elide: Text.ElideRight
            }
            PlasmaComponents.Label {
                Layout.rightMargin: Kirigami.Units.smallSpacing
                text: i18nc("@info:status refresh interval", "Every %1", full.intervalText(root.refreshInterval))
                font: Kirigami.Theme.smallFont
                opacity: 0.65
            }
        }
    }

    function intervalText(seconds) {
        if (seconds >= 3600)
            return i18ncp("@info refresh interval", "%1 hour", "%1 hours", Math.round(seconds / 3600))
        return i18ncp("@info refresh interval", "%1 minute", "%1 minutes", Math.round(seconds / 60))
    }
}
