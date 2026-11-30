import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.components as PlasmaComponents
import org.kde.kirigami as Kirigami
import "ProviderCatalog.js" as Catalog

MouseArea {
    id: compactRoot

    readonly property bool vertical: Plasmoid.formFactor === PlasmaCore.Types.Vertical
    readonly property int markSize: Kirigami.Units.iconSizes.small

    implicitWidth: content.implicitWidth + Kirigami.Units.smallSpacing * 2
    implicitHeight: content.implicitHeight + Kirigami.Units.smallSpacing
    Layout.minimumWidth: vertical ? -1 : implicitWidth
    Layout.preferredWidth: implicitWidth
    Layout.maximumWidth: vertical ? Number.POSITIVE_INFINITY : implicitWidth
    Layout.preferredHeight: implicitHeight
    Layout.fillWidth: vertical
    Layout.fillHeight: !vertical

    hoverEnabled: true
    acceptedButtons: Qt.LeftButton | Qt.MiddleButton
    onClicked: (mouse) => {
        if (mouse.button === Qt.MiddleButton)
            root.refresh()
        else
            root.expanded = !root.expanded
    }

    GridLayout {
        id: content
        anchors.centerIn: parent
        columns: compactRoot.vertical ? 1 : Math.max(root.compactGroups.length, 1)
        rowSpacing: Kirigami.Units.smallSpacing
        columnSpacing: Kirigami.Units.largeSpacing

        RowLayout {
            visible: root.compactGroups.length === 0
            spacing: Kirigami.Units.smallSpacing

            Kirigami.Icon {
                source: "speedometer"
                Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
            }
            PlasmaComponents.Label {
                visible: !root.hasData
                text: "…"
                font.bold: true
            }
        }

        Repeater {
            model: root.compactGroups

            delegate: RowLayout {
                id: group
                required property var modelData
                readonly property bool showsLabels: group.modelData.readings.length > 1
                spacing: Kirigami.Units.smallSpacing / 2

                Kirigami.Icon {
                    source: root.providerIconSource(group.modelData.provider_id)
                    Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
                    Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
                    Layout.rightMargin: Kirigami.Units.smallSpacing / 2
                    isMask: true
                    color: Kirigami.Theme.textColor
                }

                PlasmaComponents.Label {
                    visible: group.modelData.readings.length === 0
                    text: "—"
                    font.bold: true
                    opacity: 0.7
                }

                Repeater {
                    model: group.modelData.readings

                    delegate: RowLayout {
                        id: reading
                        required property var modelData
                        required property int index
                        spacing: 1
                        Layout.leftMargin: reading.index > 0 ? Kirigami.Units.smallSpacing : 0

                        PlasmaComponents.Label {
                            // The reset count's ↻ already says what it is.
                            visible: group.showsLabels && reading.modelData.metric !== "resets"
                            text: Catalog.metric(group.modelData.provider_id, reading.modelData.metric)
                                ? Catalog.metric(group.modelData.provider_id, reading.modelData.metric).short_label
                                : ""
                            opacity: 0.65
                            font.pixelSize: Math.max(Kirigami.Theme.smallFont.pixelSize - 1, 7)
                            Layout.alignment: Qt.AlignBaseline
                        }
                        PlasmaComponents.Label {
                            text: root.readingText(reading.modelData)
                            font.bold: true
                            font.features: ({ "tnum": 1 })
                            Layout.alignment: Qt.AlignBaseline
                        }
                        // A session on pace to run out before its reset. Stale
                        // data makes the pace doubtful, so stale wins.
                        Kirigami.Icon {
                            visible: reading.modelData.atRisk && !group.modelData.stale
                            source: "chronometer"
                            Layout.preferredWidth: compactRoot.markSize
                            Layout.preferredHeight: compactRoot.markSize
                            color: Kirigami.Theme.neutralTextColor
                            isMask: true
                        }
                    }
                }

                Kirigami.Icon {
                    visible: group.modelData.stale
                    source: "data-warning"
                    Layout.preferredWidth: compactRoot.markSize
                    Layout.preferredHeight: compactRoot.markSize
                }
            }
        }
    }
}
