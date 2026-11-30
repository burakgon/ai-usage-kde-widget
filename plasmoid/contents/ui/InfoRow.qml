import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.plasma.components as PlasmaComponents
import org.kde.kirigami as Kirigami

// A full-width line for extra usage, credits, or banked resets.
Rectangle {
    id: row

    property string iconName
    property string title
    property string value
    property string detail
    property color detailColor: Kirigami.Theme.textColor
    property string toolTip

    implicitHeight: line.implicitHeight + Kirigami.Units.smallSpacing * 2 + Kirigami.Units.smallSpacing
    radius: Kirigami.Units.cornerRadius
    color: Qt.rgba(Kirigami.Theme.textColor.r, Kirigami.Theme.textColor.g, Kirigami.Theme.textColor.b, 0.05)

    RowLayout {
        id: line
        anchors {
            left: parent.left
            right: parent.right
            verticalCenter: parent.verticalCenter
            leftMargin: Kirigami.Units.largeSpacing
            rightMargin: Kirigami.Units.largeSpacing
        }
        spacing: Kirigami.Units.smallSpacing

        Kirigami.Icon {
            source: row.iconName
            Layout.preferredWidth: Kirigami.Units.iconSizes.small
            Layout.preferredHeight: Kirigami.Units.iconSizes.small
            isMask: true
            color: Kirigami.Theme.textColor
            opacity: 0.7
        }
        PlasmaComponents.Label {
            text: row.title
            opacity: 0.8
        }
        Item {
            Layout.fillWidth: true
        }
        PlasmaComponents.Label {
            text: row.value
            font.bold: true
            font.features: ({ "tnum": 1 })
        }
        PlasmaComponents.Label {
            visible: row.detail !== ""
            text: row.detail
            font: Kirigami.Theme.smallFont
            color: row.detailColor
            opacity: row.detailColor === Kirigami.Theme.textColor ? 0.65 : 1
        }
    }

    HoverHandler {
        id: hover
    }

    QQC2.ToolTip.visible: hover.hovered && row.toolTip !== ""
    QQC2.ToolTip.delay: Kirigami.Units.toolTipDelay
    QQC2.ToolTip.text: row.toolTip
}
