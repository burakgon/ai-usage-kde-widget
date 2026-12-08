.pragma library
.import "ProviderCatalog.js" as Catalog

// Pure helpers shared by the widget and its settings page. Everything that
// is shown to people stays in QML so it can be translated.

const MINUTE_MS = 60 * 1000
const HOUR_MS = 60 * MINUTE_MS
// Claude Code checks its reset grants only occasionally, and Anthropic answers
// a polled grants read with 429. The Codex expiration list is optional
// detail: hourly, or after five minutes when its count no longer matches.
const RESET_DETAIL_INTERVAL_MS = HOUR_MS
const CODEX_LIST_RECHECK_MS = 5 * MINUTE_MS
const EXPIRING_SOON_MS = 24 * HOUR_MS
const SCHEMA_VERSION = 3

const CURRENCY_SYMBOLS = {
    USD: "$", EUR: "€", GBP: "£", JPY: "¥", CNY: "¥", INR: "₹", KRW: "₩",
    TRY: "₺", BRL: "R$", CAD: "CA$", AUD: "A$", NZD: "NZ$", MXN: "MX$",
    HKD: "HK$", SGD: "S$", ILS: "₪", RUB: "₽", UAH: "₴", VND: "₫",
    PHP: "₱", THB: "฿", NGN: "₦", PLN: "zł"
}

function parseJson(value, fallback) {
    try {
        const parsed = JSON.parse(value || "")
        if (parsed !== null && parsed !== undefined)
            return parsed
    } catch (error) {
    }
    return fallback
}

function knownIds(list) {
    const result = []
    for (const id of Array.isArray(list) ? list : []) {
        if (Catalog.byId(id) !== null && result.indexOf(id) < 0)
            result.push(id)
    }
    return result
}

// The stored order without duplicates or unknown IDs, followed by any
// provider it does not know yet in catalog order.
function normalizedOrder(stored) {
    const result = knownIds(stored)
    for (const id of Catalog.providerIds()) {
        if (result.indexOf(id) < 0)
            result.push(id)
    }
    return result
}

function sortedByOrder(ids, order) {
    const normalized = normalizedOrder(order)
    return ids.slice().sort((left, right) => normalized.indexOf(left) - normalized.indexOf(right))
}

function moved(order, fromIndex, toIndex) {
    const result = order.slice()
    if (fromIndex < 0 || fromIndex >= result.length)
        return result
    const target = Math.min(Math.max(toIndex, 0), result.length - 1)
    const item = result.splice(fromIndex, 1)[0]
    result.splice(target, 0, item)
    return result
}

// Tracks each provider added since `fromVersion` once.
function migratedTracked(tracked, fromVersion) {
    const result = knownIds(tracked)
    for (let version = fromVersion + 1; version <= SCHEMA_VERSION; version++) {
        for (const id of Catalog.addedInSchema[version] || []) {
            if (result.indexOf(id) < 0)
                result.push(id)
        }
    }
    return result
}

// Five minutes, doubling with each consecutive limit, up to an hour.
function backoffMs(strikes) {
    const doublings = Math.min(Math.max(strikes - 1, 0), 4)
    return Math.min(300 * Math.pow(2, doublings), 3600) * 1000
}

// Anthropic answers frequent usage reads with an hour of 429s, so Claude is
// read at most every 15 minutes, and other tools at every refresh. When a
// tool read now may be read again, or 0 when it isn't paced.
function nextReadMs(providerId, nowMs) {
    return providerId === "claude" ? nowMs + 15 * 60 * 1000 : 0
}

// Ends a rate-limit wait whose stored login changed since it began: signing in
// again starts a fresh budget. Waits that are over drop their tag.
function cooldownsAfterLoginChanges(cooldowns, cooldownTags, tags, nowMs) {
    const nextCooldowns = Object.assign({}, cooldowns)
    const nextTags = Object.assign({}, cooldownTags)
    const lifted = []
    for (const providerId of Object.keys(nextTags)) {
        if (!(Number(nextCooldowns[providerId] || 0) > nowMs)) {
            delete nextTags[providerId]
        } else if (tags[providerId] && tags[providerId] !== nextTags[providerId]) {
            delete nextCooldowns[providerId]
            delete nextTags[providerId]
            lifted.push(providerId)
        }
    }
    return { cooldowns: nextCooldowns, cooldownTags: nextTags, lifted: lifted }
}

function isClaudeGrantsReadDue(cache, nowMs) {
    return !cache || !(cache.checkedAt > 0) || nowMs - cache.checkedAt >= RESET_DETAIL_INTERVAL_MS
}

// `latest` is the reset count the last Codex reading carried.
function isCodexListReadDue(cache, latest, nowMs) {
    if (!cache || !(cache.checkedAt > 0))
        return true
    if (latest && cache.account !== latest.account)
        return true
    const age = nowMs - cache.checkedAt
    if (age >= RESET_DETAIL_INTERVAL_MS)
        return true
    if (!latest)
        return false
    if (!cache.list || cache.list.available_count !== latest.available_count)
        return age >= CODEX_LIST_RECHECK_MS
    return false
}

function dueResetDetails(providerIds, caches, states, nowMs) {
    const result = []
    if (providerIds.indexOf("claude") >= 0 && isClaudeGrantsReadDue(caches.claude, nowMs))
        result.push("claude")
    const codex = states.codex
    if (providerIds.indexOf("codex") >= 0
            && isCodexListReadDue(caches.codex, codex && codex.resets ? codex.resets : null, nowMs))
        result.push("codex")
    return result
}

// The in-memory reset detail after one reading. `requested` says whether
// the widget asked for the detail this time.
function updatedResetCache(providerId, cache, result, requested, nowMs) {
    const detail = result ? result.reset_detail : null
    if (providerId === "claude") {
        if (detail && detail.source === "claude_grants")
            return { checkedAt: nowMs, resets: detail.resets }
        // A throttled grants read waits an hour and keeps what was known;
        // the next reads stay plain. Either the whole read was limited, or
        // the helper read the usage without the grants and marked whatever
        // it returned.
        const throttled = (result && result.failure_kind === "rate_limited")
            || (detail && detail.source === "claude_grants_throttled")
        if (requested && throttled)
            return Object.assign({}, cache || { resets: null }, { checkedAt: nowMs })
        return cache || null
    }
    if (providerId === "codex" && detail && detail.source === "codex_list") {
        const account = detail.resets && detail.resets.account !== undefined
            ? detail.resets.account
            : result.resets ? result.resets.account : undefined
        // A failed read keeps what was known about the same account.
        const kept = cache && cache.account === account ? cache.list : null
        return { checkedAt: nowMs, account: account, list: detail.resets || kept || null }
    }
    return cache || null
}

// The resets to show: Claude's from its last grants read, Codex's current
// count with the list's expirations while the two agree.
function resolvedResets(providerId, result, cache) {
    const current = result ? result.resets : null
    if (providerId === "claude")
        return current || (cache ? cache.resets : null) || null
    if (providerId === "codex" && current) {
        if ((current.expirations || []).length > 0)
            return current
        const list = cache ? cache.list : null
        if (list && cache.account === current.account
                && list.available_count === current.available_count)
            return Object.assign({}, current, { expirations: list.expirations || [] })
        return current
    }
    return current || null
}

// The resets still usable at `nowMs`, soonest expiration first.
function activeResets(resets, nowMs) {
    if (!resets)
        return null
    const known = (resets.expirations || [])
        .map(value => Date.parse(value))
        .filter(value => isFinite(value))
        .sort((left, right) => left - right)
    const expired = known.filter(value => value <= nowMs).length
    const live = known.filter(value => value > nowMs)
    const count = Math.max(Number(resets.available_count || 0) - expired, 0)
    return {
        count: count,
        expirations: live.slice(0, count),
        unknown: Math.max(count - live.length, 0),
        nextExpiration: live.length > 0 ? live[0] : null,
        expiringSoon: live.length > 0 && live[0] - nowMs <= EXPIRING_SOON_MS
    }
}

// `{days, hours, minutes}` until `targetMs`, or null once it has passed.
function countdown(targetMs, nowMs) {
    const remaining = Math.floor((targetMs - nowMs) / 1000)
    if (!(remaining > 0))
        return null
    return {
        days: Math.floor(remaining / 86400),
        hours: Math.floor((remaining % 86400) / 3600),
        minutes: Math.max(1, Math.floor((remaining % 3600) / 60))
    }
}

function windowFor(provider, metricId) {
    for (const window of provider && provider.windows ? provider.windows : []) {
        if (window.kind === metricId)
            return window
    }
    return null
}

// A session that runs out before its reset at its pace when it was read.
function isAtRisk(window, nowMs) {
    if (!window || !window.exhausts_at || !window.resets_at)
        return false
    return nowMs < Date.parse(window.resets_at)
}

function displayedPercent(usedPercent, usageMode) {
    const used = Number(usedPercent)
    if (usageMode === "used")
        return used
    return 100 - Math.max(0, Math.min(100, used))
}

function reading(provider, metricId, usageMode, nowMs) {
    if (!provider)
        return null
    const window = windowFor(provider, metricId)
    if (window) {
        return {
            type: "percentage",
            rawUsed: Number(window.used_percent),
            value: displayedPercent(window.used_percent, usageMode),
            atRisk: isAtRisk(window, nowMs)
        }
    }
    if (metricId === "resets" && provider.resets) {
        const active = activeResets(provider.resets, nowMs)
        return { type: "resets", value: active.count, atRisk: false }
    }
    const billing = provider.billing_usage
    if (!billing)
        return null
    if (metricId === "extra_usage"
            && (billing.kind === "bounded_spend" || billing.kind === "unbounded_spend")) {
        let amount = Number(billing.used_amount || 0)
        if (usageMode === "remaining" && billing.kind === "bounded_spend")
            amount = Math.max(Number(billing.limit_amount || 0) - amount, 0)
        return { type: "money", value: amount, currency: billing.currency_code || "USD", atRisk: false }
    }
    if (metricId === "credits" && billing.kind === "flex_credit_balance") {
        return {
            type: "credits",
            value: Number(billing.remaining_credits || 0),
            usd: Number(billing.usd_value || 0),
            atRisk: false
        }
    }
    return null
}

// The readings a panel group shows. When none of the selected metrics are in
// the live reading, such as Claude's session on accounts without one, the
// provider's default metric stands in without changing the selection.
function panelReadings(provider, selected, defaultMetric, usageMode, nowMs) {
    if (!provider)
        return []
    let metrics = (selected || []).filter(id => reading(provider, id, usageMode, nowMs) !== null)
    if (metrics.length === 0) {
        const available = (provider.available_metrics || [])
            .filter(id => reading(provider, id, usageMode, nowMs) !== null)
        if (available.indexOf(defaultMetric) >= 0)
            metrics = [defaultMetric]
        else if (available.length > 0)
            metrics = [available[0]]
    }
    return metrics.map(id => Object.assign({ metric: id }, reading(provider, id, usageMode, nowMs)))
}

function currencySymbol(code) {
    const upper = String(code || "USD").toUpperCase()
    const symbol = CURRENCY_SYMBOLS[upper]
    return symbol !== undefined ? symbol : upper + " "
}

function severity(rawUsed) {
    if (rawUsed >= 85)
        return "critical"
    if (rawUsed >= 60)
        return "warning"
    return "normal"
}
