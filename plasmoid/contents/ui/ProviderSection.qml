import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.plasma.components as PlasmaComponents
import org.kde.kirigami as Kirigami
import "UsageLogic.js" as Logic

// A provider's header, its state, its quota tiles, and its extra lines.
ColumnLayout {
    id: section

    required property var provider
    property real availableWidth: width

    readonly property string providerId: section.provider.provider_id
    readonly property var windows: section.provider.windows || []
    readonly property var billing: section.provider.billing_usage || null
    readonly property var resets: Logic.activeResets(section.provider.resets, root.now)
    readonly property bool hasContent: section.windows.length > 0 || !!section.billing
        || (!!section.resets && section.resets.count > 0)

    spacing: Kirigami.Units.smallSpacing

    RowLayout {
        Layout.fillWidth: true
        spacing: Kirigami.Units.smallSpacing

        Kirigami.Icon {
            source: root.providerIconSource(section.providerId)
            Layout.preferredWidth: Kirigami.Units.iconSizes.smallMedium
            Layout.preferredHeight: Kirigami.Units.iconSizes.smallMedium
            isMask: true
            color: Kirigami.Theme.textColor
        }
        Kirigami.Heading {
            Layout.fillWidth: true
            level: 4
            text: section.provider.display_name
            elide: Text.ElideRight
        }
        PlasmaComponents.Label {
            visible: !!section.provider.plan
            text: section.provider.plan || ""
            font: Kirigami.Theme.smallFont
            opacity: 0.7
            elide: Text.ElideRight
            Layout.maximumWidth: section.availableWidth * 0.45
        }
    }

    Kirigami.InlineMessage {
        Layout.fillWidth: true
        visible: section.provider.status !== "ok"
        showCloseButton: false
        type: {
            if (section.provider.status === "stale" || section.provider.failure_kind === "rate_limited")
                return Kirigami.MessageType.Warning
            if (section.provider.failure_kind === "authentication")
                return Kirigami.MessageType.Information
            return Kirigami.MessageType.Error
        }
        text: {
            let message = section.provider.error_message || ""
            if (section.provider.status === "stale")
                message = i18nc("@info", "Showing the last reading. %1", message)
            if (section.provider.retry_at)
                message += " " + root.retryText(section.provider.retry_at)
            return message
        }
    }

    PlasmaComponents.Label {
        Layout.fillWidth: true
        visible: section.provider.status === "ok" && !section.hasContent
        text: i18nc("@info", "No usage limits reported for this account.")
        font: Kirigami.Theme.smallFont
        opacity: 0.65
        wrapMode: Text.WordWrap
    }

    GridLayout {
        Layout.fillWidth: true
        visible: section.windows.length > 0
        columns: 2
        columnSpacing: Kirigami.Units.smallSpacing
        rowSpacing: Kirigami.Units.smallSpacing

        Repeater {
            model: section.windows

            delegate: QuotaTile {
                required property var modelData
                quota: modelData
                providerId: section.providerId
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: (section.availableWidth - Kirigami.Units.smallSpacing) / 2
            }
        }
    }

    InfoRow {
        Layout.fillWidth: true
        visible: !!section.billing
        iconName: section.billing && section.billing.kind === "flex_credit_balance"
            ? "view-financial-account-savings" : "wallet-open"
        title: section.billing && section.billing.kind === "flex_credit_balance"
            ? i18nc("@label", "Credits") : i18nc("@label", "Extra usage")
        value: section.billingValue(section.billing)
        detail: section.billingDetail(section.billing)
    }

    InfoRow {
        Layout.fillWidth: true
        visible: !!section.resets && section.resets.count > 0
        iconName: "view-history"
        title: i18nc("@label banked usage-limit resets", "Resets")
        value: section.resets
            ? i18ncp("@info banked usage-limit resets", "%1 available", "%1 available", section.resets.count)
            : ""
        detail: section.resets && section.resets.nextExpiration
            ? i18nc("@info", "next expires in %1", root.countdownText(section.resets.nextExpiration))
            : ""
        detailColor: section.resets && section.resets.expiringSoon
            ? Kirigami.Theme.neutralTextColor : Kirigami.Theme.textColor
        toolTip: section.resetsToolTip(section.resets)
    }

    function billingValue(billing) {
        if (!billing)
            return ""
        const currency = billing.currency_code || "USD"
        if (billing.kind === "bounded_spend") {
            const used = Number(billing.used_amount || 0)
            const limit = Number(billing.limit_amount || 0)
            return root.usageMode === "used"
                ? i18nc("@info spent of a monthly limit", "%1 of %2",
                        root.formatMoney(used, currency), root.formatMoney(limit, currency))
                : i18nc("@info left of a monthly limit", "%1 of %2",
                        root.formatMoney(Math.max(limit - used, 0), currency),
                        root.formatMoney(limit, currency))
        }
        if (billing.kind === "unbounded_spend")
            return root.formatMoney(billing.used_amount, currency)
        if (billing.kind === "flex_credit_balance")
            return root.formatMoney(billing.usd_value, "USD")
        return ""
    }

    function billingDetail(billing) {
        if (!billing)
            return ""
        if (billing.kind === "bounded_spend")
            return root.usageMode === "used" ? i18nc("@info money", "spent") : i18nc("@info money", "left")
        if (billing.kind === "unbounded_spend")
            return i18nc("@info money, no monthly limit", "spent")
        if (billing.kind === "flex_credit_balance")
            return i18ncp("@info", "%1 credit", "%1 credits", root.formatCount(billing.remaining_credits))
        return ""
    }

    function resetsToolTip(resets) {
        if (!resets)
            return ""
        const lines = [i18nc("@info:tooltip", "Banked usage-limit resets. Redeem them in the provider's own app.")]
        for (const expiration of resets.expirations)
            lines.push(i18nc("@info:tooltip", "Expires %1",
                             Qt.formatDateTime(new Date(expiration), Qt.locale().dateTimeFormat(Locale.ShortFormat))))
        if (resets.unknown > 0)
            lines.push(i18ncp("@info:tooltip", "%1 reset without a known expiration",
                              "%1 resets without a known expiration", resets.unknown))
        return lines.join("\n")
    }
}
