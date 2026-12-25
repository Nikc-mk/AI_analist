import { spawn } from "node:child_process"
import { readdir, realpath } from "node:fs/promises"
import { join } from "node:path"
import { createInterface } from "node:readline"

const python = ["python3", "-B", "-E", "-s", "-S", "-X", "utf8", "-m"]
const sourceName = "ssas_execute_query"
const commonFiles = ["knowledge/cards", "knowledge/INDEX.md", "knowledge/__init__.py",
  "analytics/__init__.py", "analytics/scope.py", "analytics/p1.py", "analytics/weekly.py", "analytics/weekly_dax.py",
  "analytics/weekly_output.py"]
const summaryKeys = ["status", "scope", "periods", "totals", "flags", "checked_facts", "macro",
  "offers", "details", "rules", "row_counts", "numeric_formats", "gp_checks", "version_checked", "limits",
  "output_mode", "checked_facts_count", "item_profiles"]
const cabinet = {
  tool: "weekly_profit", command: [...python, "analytics.weekly"], files: commonFiles,
  stages: ["Q6a", "Q6b", "days", "items"], steps: ["P1"], defaultMode: "full",
}
const market = {
  tool: "weekly_market", command: [...python, "analytics.weekly_market"],
  files: [...commonFiles, "analytics/market_dax.py", "analytics/seasonality.py", "analytics/weekly_market.py"],
  stages: ["market"], steps: ["reconcile", "coverage", "history"], defaultMode: "full",
}
const marketItems = {
  ...market, tool: "weekly_market_items", command: [...python, "analytics.market_items"],
  files: [...market.files, "analytics/market_items.py"], steps: [...market.steps, "items"],
}
const marketKeys = ["status", "output_mode", "scope", "periods", "totals", "macro", "rules", "limits",
  "row_counts", "version_checked", "checks", "funnel_checks", "seasonality", "created_by_scheme"]
const amounts = new Set(["checked_facts", "gp", "cost", "revenue", "delta_gp", "current_gp", "unit_gp",
  "unit_revenue", "delta_unit_gp", "delta_unit_revenue", "declines", "offsets", "covered", "remaining",
  "macro_declines", "macro_offsets", "created_revenue", "average_price", "delta_created_revenue",
  "delta_average_price", "delta_revenue"])

function hasAmounts(value) {
  return value !== null && typeof value === "object" &&
    Object.entries(value).some(([key, child]) => amounts.has(key) || hasAmounts(child))
}

const count = n => Number.isSafeInteger(n) && n >= 0
const scalar = v => v === null || Number.isFinite(v)
const series = n => v => Array.isArray(v) && v.length === n && v.every(scalar)
const pair = series(2)
const week = series(7)
const fortnight = series(14)
const period = w => Array.isArray(w) && w.length === 2 &&
  w.every(d => typeof d === "string" && /^\d{4}-\d\d-\d\d$/.test(d))
const exact = (obj, fields) => obj && Object.keys(obj).length === Object.keys(fields).length &&
  Object.entries(fields).every(([k, valid]) => valid(obj[k]))
const schemes = values => Array.isArray(values) && values.length <= 4 && new Set(values).size === values.length &&
  values.every(s => ["C&C", "DBS", "express", "FBS", "FBO", "FBP"].includes(s))

function validMarketCounts(counts, drill, trace) {
  const parts = ["scope", "total", "day", "macro", "hist_total", "hist_day", "hist_macro"]
  if (drill) parts.push("detail", "item")
  if (trace) parts.push("trace_total", "trace")
  return counts && Object.keys(counts).length === parts.length && parts.every(k => count(counts[k])) &&
    Object.values(counts).reduce((a, b) => a + b, 0) <= 10000
}

function validMarketScope(scope, { channel, market }) {
  // Match the fact matrix in analytics/scope.py independently of the worker.
  const expected = {
    CL: { OZON: ["C&C", "DBS"], WB: ["C&C", "DBS"], YD: ["C&C", "DBS", "express", "FBS"] },
    ЕКОМ: { OZON: ["FBO", "FBP", "FBS"], WB: ["FBO", "FBP"], YD: ["DBS", "FBO", "FBP", "FBS"] },
  }[channel]?.[market]
  if (!Array.isArray(expected)) return false
  const cabinetCounts = v => v && Object.keys(v).length === expected.length &&
    expected.every(s => pair(v[s]) && v[s].every(n => count(n) && n <= scope.cabinet_count))
  return exact(scope, {
    channel: v => v === channel, market: v => v === market, cabinet_count: count, blank_cabinet_groups: count,
    schemes: v => schemes(v) && v.length === expected.length && expected.every(s => v.includes(s)),
    sales_cabinets_by_scheme: cabinetCounts, funnel_cabinets_by_scheme: cabinetCounts,
    created_cabinets_by_scheme: cabinetCounts,
    unavailable_funnel_fields: v => Array.isArray(v) && v.every(k => typeof k === "string" && /^[a-z_]+$/.test(k)),
  })
}

function validMarketChecks(checks, drill, trace) {
  const yes = v => v === true
  return exact(checks, {
    days: n => n === 14, direct_measures: yes, ratios: yes, macro_totals: yes,
    ...(drill ? { item_totals: yes } : {}), ...(trace ? { item_sources: yes } : {}),
  })
}

const sourceCounts = v => fortnight(v) && v.every(count)

function validCreatedSources({ created_by_scheme: sources, scope }, item = false) {
  if (!sources || !schemes(scope?.schemes) || !scope.schemes.length) return false
  let expected = scope.schemes
  if (scope.market === "YD") {
    expected = scope.channel === "CL" ? ["C&C", "express"] : [...expected, "FBO+FBS"]
  }
  if (Object.keys(sources).length !== expected.length) return false
  const counts = (s, v) => sourceCounts(v) && (s !== "FBO+FBS" || v.every(n => n <= 1))
  return expected.every(s => exact(sources[s], {
    source_counts: v => counts(s, v),
    ...(s === "FBO+FBS" ? { paired_sales: v => validSalesSource(v) && v.source_counts.every(n => n <= 2) } : {}),
    ...(item ? { funnel_source_counts: v => counts(s, v) && v.every((n, i) => n >= sources[s].source_counts[i]) } : {}),
    ordered_qty: pair, daily_ordered_qty: fortnight, ordered_qty_growth_pct: scalar,
    created_unit_growth_pct: scalar, created_growth_pct: scalar, created_contribution_pp: scalar,
    daily_created_growth_pct: week, daily_created_contribution_pp: week,
  }))
}

function validMarketSummary({ periods, version_checked, rules, limits, totals }, mode, cards) {
  if (!Array.isArray(periods) || periods.length !== 2 || !periods.every(period) ||
      typeof version_checked !== "boolean" || !Array.isArray(limits) || !limits.every(s => typeof s === "string") ||
      !rules || !Object.keys(rules).length || !Object.entries(rules).every(([id, value]) =>
        cards.includes(`knowledge/cards/${id}.md`) && typeof value === "string" &&
        (mode === "full" || ["confirmed", "verified", "detected"].includes(value)))) return false
  const fields = {
    qty: pair, qty_growth_pct: scalar, delta_qty: scalar, markup_pct: pair, markup_change_pp: scalar,
    gp_minus_revenue_growth_pp: scalar, unit_gp_growth_pct: scalar,
  }
  for (const k of ["revenue", "created_revenue", "gp", "average_price"]) {
    fields[k + "_growth_pct"] = scalar
    fields["delta_" + k + "_sign"] = v => [null, -1, 0, 1].includes(v)
    if (mode === "full") {
      fields[k] = pair
      fields["delta_" + k] = scalar
    }
  }
  return exact(totals, fields)
}

function validMarketProfiles({ seasonality, macro, totals }, mode) {
  if (!seasonality || Object.keys(seasonality).length !== 3 ||
      !Array.isArray(macro?.profiles) || !macro.count || macro.count !== macro.profiles.length ||
      Object.keys(macro).length !== (macro.profile_fields === undefined ? 6 : 7) ||
      !count(macro.selected) || macro.selected > macro.count || !scalar(macro.share) ||
      !Number.isFinite(macro.target)) return false
  const flow = macro.gp_bridge
  if (totals.gp_growth_pct === null) {
    if (flow !== null) return false
  } else if (!exact(flow, { declines_pp: Number.isFinite, selected_pp: Number.isFinite, offsets_pp: Number.isFinite }) ||
    flow.declines_pp > flow.selected_pp || flow.selected_pp > 0 || flow.offsets_pp < 0) return false
  const profile = {
    key: k => k === null || typeof k === "string",
    presence: v => ["both", "only_base", "only_current"].includes(v),
    in_loss_selection: v => typeof v === "boolean",
    gp_growth_pct: scalar, revenue_growth_pct: scalar, delta_gp_sign: scalar, delta_revenue_sign: scalar,
    gp_growth_contribution_pp: scalar, revenue_growth_contribution_pp: scalar,
    growth_gap_contribution_pp: scalar, gp_minus_revenue_growth_pp: scalar,
  }
  if (mode === "full") Object.assign(profile, {
    name: v => v === null || (typeof v === "string" && v.length > 0 && [...v].length <= 150 &&
      v === v.trim() && !/[\p{C}\p{Zl}\p{Zp}]/u.test(v)),
    gp: pair, revenue: pair, delta_gp: scalar, delta_revenue: scalar,
  })
  for (const label of ["weekdays", "calendar", "trend"]) {
    const ref = seasonality[label]
    if (!Array.isArray(ref?.days) || !Array.isArray(ref.periods)) return false
    const trend = label === "trend"
    const n = ref.status === "calendar_mismatch" ? 0 : trend ? 4 : 2
    if (ref.days.length !== n || ref.periods.length !== n || !ref.days.every(d => count(d) && d <= 7) ||
        !ref.periods.every(period)) return false
    if (!n || ref.days.some(d => d < 7)) {
      if (Object.keys(ref).length !== 3 || (n && ref.status !== "incomplete")) return false
      continue
    }
    if (!["observed", "scope_changed"].includes(ref.status)) return false
    const fields = {}
    for (const k of ["revenue", "gp"]) {
      if (trend) fields[k + "_vs_median_pct"] = pair
      else {
        fields[k + "_prior_growth_pct"] = scalar
        fields[k + "_diff_pp"] = scalar
        fields[k + "_yoy_pct"] = pair
      }
    }
    for (const [k, valid] of Object.entries(fields)) profile[label + "_" + k] = valid
    if (trend) Object.assign(fields, {
      revenue_prior_vs_median_pct: series(4), gp_prior_vs_median_pct: series(4),
      revenue_vs_last_prebase_pct: pair, gp_vs_last_prebase_pct: pair,
    })
    if (Object.keys(ref).length !== 3 + Object.keys(fields).length ||
        !Object.entries(fields).every(([k, valid]) => valid(ref[k]))) return false
  }
  const keys = macro.profile_fields
  if (keys === undefined) return macro.profiles.every(p => exact(p, profile))
  // Compact rows have no keys: validate their schema before accepting their values.
  return Array.isArray(keys) && keys.length === Object.keys(profile).length && new Set(keys).size === keys.length &&
    keys.every(k => typeof k === "string" && Object.hasOwn(profile, k)) &&
    macro.profiles.every(p => Array.isArray(p) && p.length === keys.length && keys.every((k, i) => profile[k](p[i])))
}

function validSalesSource(value) {
  return exact(value, {
    source_counts: sourceCounts, daily_qty: fortnight, daily_gp_contribution_pp: week,
    qty: pair, qty_growth_pct: scalar, revenue_growth_pct: scalar, gp_growth_pct: scalar,
    average_price_growth_pct: scalar, unit_gp_growth_pct: scalar,
    revenue_contribution_pp: scalar, gp_contribution_pp: scalar,
  })
}

function validSalesSources(sources, expected) {
  if (!sources || !schemes(expected) || !expected.length || Object.keys(sources).length !== expected.length) return false
  return expected.every(s => validSalesSource(sources[s]))
}

function validItemPage({ item_profiles: page, scope, row_counts: counts }, input, mode) {
  const codes = input.inspect_macros
  if (!page || Object.keys(page).length !== 7 || !Array.isArray(codes) ||
      !Array.isArray(page.categories) || page.categories.length !== codes.length ||
      !count(page.count) || page.count > 10000 || !count(page.offset) || page.offset !== (input.item_offset ?? 0) ||
      !count(page.shown) || page.shown < 1 || page.shown > 32 || !Array.isArray(page.profiles) ||
      page.profiles.length !== page.shown || page.offset + page.shown > page.count) return false
  const end = page.offset + page.shown
  const ids = input.inspect_items ?? []
  if (!Array.isArray(ids) || ids.length > 3 || ids.length > page.shown) return false
  if (input.inspect_items !== undefined && (!ids.length || page.offset)) return false
  if (page.next_offset !== (!ids.length && end < page.count ? end : null)) return false
  const positiveQty = v => pair(v) && v.every(n => n > 0)
  if (page.unit_gp_bridge !== null && !exact(page.unit_gp_bridge, {
    inspected_qty: positiveQty, other_qty: positiveQty,
    inspected_qty_share_pct: v => pair(v) && v.every(n => n !== null && n >= 0 && n <= 100),
    inspected_gp_share_pct: v => pair(v) && v[0] !== null,
    mix_pp: Number.isFinite, within_pp: Number.isFinite,
  })) return false
  const labels = ["both", "only_base", "only_current"]
  const shares = { declines_share_pct: scalar, offsets_share_pct: scalar }
  const metrics = {
    qty: pair, qty_growth_pct: scalar, gp_sign: pair, gp_minus_revenue_growth_pp: scalar,
    margin_pct: pair, margin_change_pp: scalar, markup_pct: pair, markup_change_pp: scalar,
    average_price_growth_pct: scalar, unit_gp_growth_pct: scalar,
  }
  if (mode === "full") Object.assign(metrics, { average_price: pair, unit_gp: pair })
  const categories = page.categories.every((c, i) => exact(c, {
    ...metrics, key: k => k === codes[i], count, selected: count, share: scalar, target: Number.isFinite,
    shown: count, shown_selected: count,
    a01_count: count, presence: p => p && Object.keys(p).length === 3 &&
      labels.every(k => exact(p[k], { count, ...shares })) &&
      labels.reduce((sum, k) => sum + p[k].count, 0) === c.count,
  }) && c.count > 0 && c.selected <= c.count && c.a01_count <= c.count && c.shown <= c.count &&
    c.shown_selected <= Math.min(c.shown, c.selected))
  if (!categories || page.categories.reduce((sum, c) => sum + c.count, 0) !== page.count) return false
  const flag = v => typeof v === "boolean"
  const profile = {
    ...metrics, ...shares, key: k => typeof k === "string" && k.length > 0, macro_key: k => codes.includes(k),
    presence: v => labels.includes(v), in_loss_selection: flag, a01: flag,
    active_days: v => pair(v) && v.every(n => count(n) && n <= 7),
    daily: v => exact(v, {
      qty: fortnight, revenue_growth_pct: week, gp_growth_pct: week, average_price_growth_pct: week,
      unit_gp_growth_pct: week, gp_contribution_pp: week,
    }),
    gp_growth_pct: scalar, revenue_growth_pct: scalar, delta_gp_sign: scalar, delta_revenue_sign: scalar,
    gp_growth_contribution_pp: scalar, revenue_growth_contribution_pp: scalar, growth_gap_contribution_pp: scalar,
  }
  if (mode === "full") Object.assign(profile, { gp: pair, revenue: pair, delta_gp: scalar, delta_revenue: scalar })
  const pinned = {
    ...profile,
    sales_by_scheme: v => validSalesSources(v, scope.schemes),
    created_by_scheme: v => validCreatedSources({ created_by_scheme: v, scope }, true),
  }
  return page.profiles.every((p, i) => i < ids.length ? exact(p, pinned) && p.key === ids[i] : exact(p, profile)) &&
    new Set(page.profiles.map(p => p.key)).size === page.shown &&
    (!ids.length || (counts.trace_total <= Math.min(counts.trace, ids.length * 14) &&
      counts.trace >= page.profiles.slice(0, ids.length).reduce((n, p) => n + p.active_days[0] + p.active_days[1], 0))) &&
    page.categories.every(c => {
      const shown = page.profiles.filter(p => p.macro_key === c.key)
      return c.shown === shown.length && c.shown_selected === shown.filter(p => p.in_loss_selection).length
    })
}

function validScopeChecks(checks) {
  const codes = new Set(["invalid_flag", "dax_blank", "dax_conflict", "wire_null", "non_text",
    "empty", "edge_space", "non_printable", "too_long", "case", "outside_matrix", "b2b"])
  const errors = (obj, rows) => obj && typeof obj === "object" && !Array.isArray(obj) &&
    Object.entries(obj).every(([key, n]) => codes.has(key) && count(n) && n > 0) &&
    Object.values(obj).reduce((a, b) => a + b, 0) <= rows
  return checks && Object.keys(checks).length === 2 && [checks.scope, checks.day].every(part =>
    part && Object.keys(part).length === 5 && count(part.rows_scanned) && part.rows_scanned <= 10000 &&
    count(part.cabinets) && part.cabinets <= part.rows_scanned && schemes(part.schemes) &&
    errors(part.scheme_errors, part.rows_scanned) && errors(part.cabinet_errors, part.rows_scanned))
}

function validFunnelChecks(checks, totalsOnly) {
  const flags = ["created_present", "raw_created_present", "ordered_present", "raw_ordered_present", "sales_rows_complete"]
  const counters = ["funnel_rows", "created_rows", "blank_created_rows", "qty_without_amount_rows", "ordered_rows", "paired_rows"]
  const days = ["sales_days", "funnel_days", "created_days"]
  const sources = ["funnel_sources", "amount_sources", "created_sources"]
  const lists = ["funnel_schemes", "amount_schemes", "created_schemes"]
  const size = flags.length + counters.length + days.length + sources.length + lists.length + 1
  return checks && Object.keys(checks).length === 2 && [checks.base, checks.current].every(w =>
    w && Object.keys(w).length === size && (w.empty === null || typeof w.empty === "boolean") &&
    flags.every(k => typeof w[k] === "boolean") && counters.every(k => w[k] === null || count(w[k])) &&
    (totalsOnly ? [...days, ...sources, ...lists].every(k => w[k] === null)
      : days.every(k => count(w[k]) && w[k] <= 7) && sources.every(k => count(w[k]) && w[k] <= 10000) &&
        lists.every(k => schemes(w[k]))))
}

// External diagnostics may identify checks and query parts, never arbitrary cell text.
const marketReasons = new Set([
  "MCP: ошибка источника", "MCP: ответ усечён", "MCP: ответ усечён или полнота неизвестна",
  "MCP: другой источник", "MCP: нет заголовков", "MCP: неверная схема столбцов",
  "MCP: неверная ширина строки", "MCP: нет однозначного ответа", "MCP: представления ответа не совпадают",
  "MCP: неверный формат ответа", "Проверьте формат ответа MCP.", "Неверная таблица измерения",
  "Проверьте канал, маркетплейс, дату и режим. Дополнительные фильтры запрещены.",
  "Проверьте срез, дату, режим, коды МАКРО и товаров. Для товаров по схемам нужно нулевое смещение.",
  "Указатель базы знаний устарел", "Не хватает обязательных правил", "Проверьте карточки и указатель.",
  "Не сошлась сверка товаров.", "Не сошлась сверка истории.", "Не сошлась сверка покрытия МАКРО.",
  "Не удалось сверить обзор.", "Проверка не пройдена. См. этап сверки.",
  "Некорректная версия данных", "Изменился канал или маркетплейс", "Неизвестная часть ответа",
  "Не подтверждены все схемы площадки с непустыми кабинетами. По воронке доступны только признаки недельных итогов.",
  "Для CL YD не подтверждены четыре разных кабинета по одному на схему. По воронке доступны только признаки недельных итогов.",
  "Лишний фильтр кабинета или схемы", "Лишний фильтр МАКРО", "Лишнее название МАКРО",
  "Неверный тип названия МАКРО", "Лишний фильтр товара", "В детализации есть незапрошенный МАКРО",
  "В разрезе схем есть незапрошенный товар", "Недостаточно покрытия снижений валовой прибыли",
  "Неверная доля снижений валовой прибыли", "Невязка МАКРО: разрыв темпов роста валовой прибыли и оборота: детализация расходится с контролем",
  "Нужны два итога с верными датами", "Кабинет вне справочника среза", "Нужны все дни продаж и МАКРО",
  "Нет подтверждения продаж по схеме за одну из недель", "Не все дни продаж подтверждены",
  "Неполный факт МАКРО", "Нет строк источника за день", "Некорректный МАКРО", "Некорректный ключ товара",
  "Нет результата ISEMPTY для воронки в части total", "Воронка общая МП: ISEMPTY сообщает о пустом срезе в части total",
  "Проверьте QtyWithoutAmountRows: нужен нулевой счётчик строк со штуками без суммы",
  "Воронка общая МП: не все дни подтверждены по FunnelRows", "Воронка общая МП: не все дни подтверждены по CreatedRows",
  "Не сходятся вклады схем в изменение созданного оборота площадки",
  "ЕКОМ YD: нулевая строка парного FBS не подтверждает день воронки.",
  "ЕКОМ YD: неверная схема участника общей воронки",
  "ЕКОМ YD: ненулевая воронка на парном кабинете FBS. Проверьте привязку.",
  "История: пустой набор строк при сверке", "История: разные даты итогов, кабинетов и МАКРО",
  "Выбранный МАКРО отсутствует в факте площадки", "Неполный состав дней выбранных МАКРО",
  "Товар относится к разным МАКРО", "Состав дней товаров расходится с МАКРО",
  "Не сходится изменение валовой прибыли на единицу", "Кабинет товара отсутствует в дневном срезе",
  "Слишком много операций товара в кабинете", "Состав строк воронки товара противоречит срезу кабинета",
  "Дни продаж или воронки товара не совпадают с контролем", "МАКРО товара расходится с фактом",
  "Запрошенный товар отсутствует в факте выбранных МАКРО", "Нет товаров по указанному смещению",
  "Размер сводки всех МАКРО и запрошенных товаров превышает лимит инструмента.",
])

function validMarketReason(reason) {
  if (marketReasons.has(reason)) return true
  const field = reason.match(/^(?:Невязка (?:МАКРО )?|Неверное поле |Нет контроля |Нет меры |Ожидался пустой результат )([A-Za-z]+)(?:(?: pp)?: детализация расходится с контролем| \([a-z:]+\))?$/)
  if (field) return /^(?:Raw)?(?:Revenue|GP|Created|Cost|Qty|OrderedQty)$|^(?:FactRows|CompleteRows|FunnelRows|CreatedRows|BlankCreatedRows|OrderedRows|PairedRows|QtyWithoutAmountRows|FunnelEmpty|Markup|Price)$/.test(field[1])
  if (/^Отклонены ключи: (?:(?:кабинет|схема) \((?:scope|day)\)(?:, |\. )){1,4}По воронке доступны только признаки недельных итогов\.$/.test(reason) ||
      /^CL YD: (?:ненулевой созданный оборот|ненулевое количество заказанных штук) на (?:DBS|FBS)\. Проверьте привязку воронки\.$/.test(reason)) return true
  const part = reason.match(/^(.+) в части (?:scope|total|day|macro|hist (?:total|day|macro)|detail|item|trace(?: total)?)(?: \((?:str|int|float|bool|dict|list)\)|: проверьте дату и время в календаре)?$/)
  return part && [
    "Дубликат", "Пустой DayKey", "Неверный формат DayKey", "DayKey вне заданных недель", "Лишний DayKey",
    "Лишнее значение", "Лишний признак ключа", "Неверная схема", "Неверный кабинет", "История: неполный факт",
    "Нет подтверждения строк продаж FactRows", "Проверьте счётчики продаж FactRows и CompleteRows", "Неполные меры продаж",
    "Воронка общая МП: отсутствует счётчик FunnelRows", "Воронка общая МП: не сходятся FunnelRows, CreatedRows и BlankCreatedRows",
    "Не сходятся OrderedRows, PairedRows и CreatedRows", "Не сходятся OrderedQty, RawOrderedQty и OrderedRows",
    "Заказанные штуки без совместно заполненной суммы", "Нет заполненных сумм для Created и RawCreated",
    "При заполненном CreatedRows нужны Created и RawCreated",
  ].includes(part[1])
}

async function cardPaths(root, files) {
  for (const name of files) {
    const path = join(root, name)
    if (await realpath(path) !== path) throw Error()
  }
  const entries = await readdir(join(root, "knowledge/cards"), { withFileTypes: true })
  const cards = entries.filter(entry => entry.name.endsWith(".md"))
  if (!cards.length || cards.some(entry => !entry.isFile())) throw Error()
  return cards.map(entry => `knowledge/cards/${entry.name}`)
}

function payload(reply) {
  if (!reply || reply.isError || reply.error || reply.truncated) throw Error()
  const parts = reply.content
  const formats = new Set()
  if (typeof parts === "string") formats.add(parts)
  else if (parts != null) {
    if (!Array.isArray(parts) || parts.length > 1 || (parts.length && parts[0].type !== "text")) throw Error()
    if (parts.length) formats.add(parts[0].text)
  }
  for (const data of [reply.output, reply.structuredContent]) {
    if (data != null) formats.add(typeof data === "object" && Object.keys(data).length === 1 && "result" in data
      ? data.result : data)
  }
  if (!formats.size) throw Error()
  return [...formats]
}

// Use the registered executor captured in this OpenCode tool snapshot. No URL,
// credentials, DAX or executable can be supplied as arguments by the model.
export function weeklyProfit(...args) {
  return run(cabinet, ...args)
}

export function weeklyMarket(...args) {
  return run(market, ...args)
}

export function weeklyMarketItems(...args) {
  return run(marketItems, ...args)
}

async function run(spec, root, input, context, source, authorize) {
  const { tool, command, files, stages } = spec
  const drill = spec === marketItems
  const trace = drill && input?.inspect_items !== undefined
  const isMarket = spec === market || drill
  if (context.agent !== "build" || typeof authorize !== "function") throw Error(`${tool}: только Build`)
  const audit = []
  const mode = ["percent_only", "full"].includes(input?.output_mode) ? input.output_mode : spec.defaultMode
  const blocked = (step, reason) => ({ status: "BLOCKED", output_mode: mode, step, reason, source: sourceName, audit })
  const timeout = new AbortController()
  const timer = setTimeout(() => timeout.abort(), 180000)
  const signal = AbortSignal.any([context.signal, timeout.signal])
  let child, lines, closed, onAbort
  const aborted = new Promise(resolve => {
    onAbort = () => { lines?.close(); resolve() }
  })
  signal.addEventListener("abort", onAbort, { once: true })
  const wait = async fn => {
    signal.throwIfAborted()
    const value = await Promise.race([fn(), aborted])
    signal.throwIfAborted()
    return value
  }
  try {
    await wait(() => authorize(tool))
    if (source?.id !== sourceName || source.options?.namespace !== "ssas" || source.options.codemode !== false ||
        typeof source.execute !== "function") return blocked("source", "Нужен прямой ssas_execute_query в этой сессии.")
    await wait(() => authorize("read", files))
    const cards = await cardPaths(root, files).catch(() => null)
    if (!cards) return blocked("knowledge", "Проверьте файлы проекта и карточки. Символические ссылки запрещены.")
    await wait(() => authorize("read", cards))
    await wait(() => authorize("shell", [command.join(" ")]))
    signal.throwIfAborted()
    try {
      child = spawn(command[0], command.slice(1), {
        cwd: root, stdio: ["pipe", "pipe", "ignore"], env: { PATH: process.env.PATH, LANG: "C.UTF-8" },
      })
    } catch {
      return blocked("worker", "Не удалось запустить python3.")
    }
    closed = new Promise(resolve => {
      child.once("error", () => resolve(-1))
      child.once("close", resolve)
    })
    lines = createInterface({ input: child.stdout })
    child.stdin.on("error", () => lines.close())
    child.stdin.write(JSON.stringify(input) + "\n")
    for await (const line of lines) {
      signal.throwIfAborted()
      let msg
      try { msg = JSON.parse(line) } catch { break }
      if (!msg || typeof msg !== "object") break
      if (msg.result) {
        child.stdin.end()
        if (await wait(() => closed) !== 0) break
        if (msg.result.output_mode !== mode || (mode === "percent_only" && hasAmounts(msg.result))) break
        if (isMarket && !validMarketCounts(msg.result.row_counts, drill, trace)) break
        if (msg.result.status === "BLOCKED") {
          const { step, reason, row_counts, numeric_formats, gp_checks } = msg.result
          if (mode === "percent_only" || isMarket) {
            if (![...stages, ...spec.steps, "output", "input", "knowledge"].includes(step)) break
            // Do not forward arbitrary numerical diagnostics from a stale or damaged worker.
            const safe = typeof reason === "string" && reason.length <= 256 && /^[\p{L} ,.:()−-]+$/u.test(reason) &&
              (!isMarket || mode === "full" || validMarketReason(reason))
              ? reason : "Проверка не пройдена. См. этап, типы полей и результаты сверки."
            if (isMarket) {
              const result = { ...blocked(step, safe), row_counts }
              const scope = msg.result.scope_checks
              if (scope !== undefined) {
                if (step !== "market" || !validScopeChecks(scope)) break
                result.scope_checks = scope
              }
              const checks = msg.result.funnel_checks
              if (checks !== undefined) {
                if (!(["market", "reconcile"].includes(step) || (trace && step === "items")) ||
                    !validFunnelChecks(checks, scope !== undefined)) break
                result.funnel_checks = checks
              }
              if (Buffer.byteLength(JSON.stringify(result)) > 48 * 1024) break
              return result
            }
            return { ...blocked(step, safe), row_counts, numeric_formats, gp_checks }
          }
          return { ...blocked(step, reason), row_counts, numeric_formats, gp_checks }
        }
        if (msg.result.status !== "PRELIMINARY" || audit.length !== stages.length) break
        if (isMarket) {
          if (!validMarketScope(msg.result.scope, input) || !validMarketChecks(msg.result.checks, drill, trace) ||
              !validMarketSummary(msg.result, mode, cards)) break
          if (drill && !validItemPage(msg.result, input, mode)) break
          const keys = drill ? [...marketKeys, "item_profiles"] : marketKeys
          if (Object.keys(msg.result).some(key => !keys.includes(key)) ||
              !validFunnelChecks(msg.result.funnel_checks, false) || !validCreatedSources(msg.result) ||
              !validMarketProfiles(msg.result, mode)) break
          const result = { ...msg.result, source: sourceName, audit }
          if (Buffer.byteLength(JSON.stringify(result)) > 48 * 1024) {
            return blocked("output", "Размер сводки всех МАКРО превышает лимит инструмента.")
          }
          return result
        }
        const checked = mode === "percent_only" ? msg.result.checked_facts_count : msg.result.checked_facts?.length
        if (!msg.result.item_profiles ||
            !Number.isInteger(checked) || checked < 1 || Object.keys(msg.result).some(key => !summaryKeys.includes(key))) break
        return { ...msg.result, source: sourceName, audit }
      }
      const { step, query, max_rows } = msg
      if (audit.length >= stages.length || step !== stages[audit.length] ||
          typeof query !== "string" || !query.startsWith("EVALUATE\n") ||
          !Number.isInteger(max_rows) || max_rows < 1 || max_rows > 10000) break
      // Nested executors do not create separate tool events. Check the original
      // action on every call and expose only a bounded audit of the stages.
      await wait(() => authorize(sourceName))
      await wait(() => context.progress({ status: `${sourceName}: ${step}` }))
      const entry = { step, max_rows, status: "request" }
      audit.push(entry)
      try {
        const nested = { ...context, signal, progress: async () => {} }
        const reply = await wait(() => source.execute({ query, max_rows }, nested))
        const data = JSON.stringify(payload(reply))
        if (!data) throw Error()
        if (Buffer.byteLength(data) > 16 * 1024 * 1024) {
          entry.status = "error"
          return blocked(step, "Размер ответа SSAS превышает лимит передачи данных.")
        }
        child.stdin.write(data + "\n")
        entry.status = "received"
      } catch (error) {
        if (signal.aborted) throw error
        entry.status = "error"
        return blocked(step, "Ошибка ssas_execute_query или формата ответа. Проверьте MCP.")
      }
    }
    signal.throwIfAborted()
    return blocked("worker", "Проверьте Python 3.11+ и комплект проекта.")
  } catch (error) {
    if (signal.aborted) return blocked("worker", "Отмена или тайм-аут.")
    throw error
  } finally {
    clearTimeout(timer)
    signal.removeEventListener("abort", onAbort)
    lines?.close()
    if (child && child.exitCode == null) child.kill()
    await closed
  }
}
