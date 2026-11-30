import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.plasma.components as PlasmaComponents
import org.kde.kirigami as Kirigami
import "UsageLogic.js" as Logic

// One quota window: how much is left or used, a bar, and when it resets.
Rectangle {
    id: tile

    required property var quota
    required property string providerId

    readonly property real rawUsed: Number(tile.quota.used_percent)
    readonly property real shown: Logic.displayedPercent(tile.rawUsed, root.usageMode)
    readonly property real resetAt: Date.parse(tile.quota.resets_at)
    readonly property real exhaustsAt: Date.parse(tile.quota.exhausts_at)
    readonly property bool atRisk: Logic.isAtRisk(tile.quota, root.now)
    readonly property string resetText: {
        if (!isFinite(tile.resetAt))
            return ""
        const left = root.countdownText(tile.resetAt)
        return left ? i18nc("@info quota reset countdown", "Resets in %1", left)
                    : i18nc("@info", "Resetting…")
    }
    readonly property string exhaustionText: {
        const left = root.countdownText(tile.exhaustsAt)
        return left ? i18nc("@info pace forecast", "Runs out in %1", left)
                    : i18nc("@info pace forecast", "Runs out soon")
    }

    implicitHeight: content.implicitHeight + Kirigami.Units.largeSpacing * 2
    radius: Kirigami.Units.cornerRadius
    color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.05)

    ColumnLayout {
        id: content
        anchors {
            left: parent.left
            right: parent.right
            top: parent.top
            margins: Kirigami.Units.largeSpacing
        }
        spacing: Kirigami.Units.smallSpacing

        RowLayout {
            Layout.fillWidth: true
            spacing: Kirigami.Units.smallSpacing

            PlasmaComponents.Label {
                Layout.fillWidth: true
                text: root.metricTitle(tile.providerId, tile.quota.kind)
                elide: Text.ElideRight
                opacity: 0.8
            }
            PlasmaComponents.Label {
                text: root.formatPercent(tile.shown, true)
                font.bold: true
                font.features: ({ "tnum": 1 })
                color: root.valueColor(tile.rawUsed)
            }
            PlasmaComponents.Label {
                text: root.usageMode === "used" ? i18nc("@label quota used", "used") : i18nc("@label quota left", "left")
                font: Kirigami.Theme.smallFont
                opacity: 0.6
            }
        }

        Item {
            Layout.fillWidth: true
            implicitHeight: Math.max(Math.round(Kirigami.Units.gridUnit * 0.3), 4)

            Rectangle {
                anchors.fill: parent
                radius: height / 2
                color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.12)
            }
            Rectangle {
                anchors {
                    left: parent.left
                    top: parent.top
                    bottom: parent.bottom
                }
                width: parent.width * Math.max(0, Math.min(1, tile.shown / 100))
                radius: height / 2
                color: root.barColor(tile.rawUsed)
                Behavior on width {
                    NumberAnimation {
                        duration: Kirigami.Units.longDuration
                        easing.type: Easing.OutCubic
                    }
                }
            }
        }

        PlasmaComponents.Label {
            Layout.fillWidth: true
            visible: tile.resetText !== ""
            text: tile.resetText
            font: Kirigami.Theme.smallFont
            opacity: 0.65
            elide: Text.ElideRight
        }

        RowLayout {
            Layout.fillWidth: true
            visible: tile.atRisk
            spacing: Kirigami.Units.smallSpacing / 2

            Kirigami.Icon {
                source: "chronometer"
                Layout.preferredWidth: Kirigami.Units.iconSizes.small
                Layout.preferredHeight: Kirigami.Units.iconSizes.small
                isMask: true
                color: Kirigami.Theme.neutralTextColor
            }
            PlasmaComponents.Label {
                Layout.fillWidth: true
                text: tile.exhaustionText
                font: Kirigami.Theme.smallFont
                color: Kirigami.Theme.neutralTextColor
                elide: Text.ElideRight
            }
        }
    }

    HoverHandler {
        id: hover
    }

    QQC2.ToolTip.visible: hover.hovered && tile.atRisk
    QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
    QQC2.ToolTip.text: i18nc(
        "@info:tooltip",
        "At its pace since this window started, it runs out before it resets."
    )
}
