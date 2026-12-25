import { expect, test } from "bun:test"
import { execFileSync } from "node:child_process"
import { cp, mkdir, mkdtemp, rm, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { resolve } from "node:path"
import * as bridge from "../.opencode/plugins/weekly-profit/bridge.js"

const root = resolve(import.meta.dir, "..")
const [request, table, sparse, items, holiday, ordered, traced, shared, matrix] = JSON.parse(execFileSync("python3", ["-B", "-E", "-s", "-S", "-X", "utf8", "-c",
  `import json
from analytics.scope import MATRIX
from analytics.test_market import REQUEST, fixture, sparse_fixture, ordered_funnels
from analytics.test_market_items import item_fixture, traced_fixture, shared_yd_fixture
from analytics.test_seasonality import holiday
print(json.dumps([REQUEST, fixture(), sparse_fixture(), item_fixture(), holiday(), ordered_funnels(item_fixture()),
                  traced_fixture(), shared_yd_fixture(), [[*key, schemes] for key, schemes in MATRIX.items()]]))`,
], { cwd: root, encoding: "utf8" }))

function fixture(data = table, tool = bridge.weeklyMarket) {
  const calls = [], actions = [], updates = []
  const context = { agent: "build", signal: new AbortController().signal, progress: async event => updates.push(event) }
  const source = {
    id: "ssas_execute_query", options: { namespace: "ssas", codemode: false },
    async execute(input, nested) {
      calls.push(input)
      await nested.progress({ status: "PRIVATE_PROGRESS" })
      return { content: JSON.stringify({ ...data, internal: "PRIVATE_METADATA" }) }
    },
  }
  const authorize = async (action, resources) => actions.push([action, resources])
  const run = (options = {}, check = authorize) => tool(root, { ...request, ...options }, context, source, check)
  return { run, context, actions, calls, source, updates }
}

test("market item drill defaults to full and redacts both money and macro names on request", async () => {
  const { run, calls, actions, updates } = fixture(items, bridge.weeklyMarketItems)
  const result = await run({ inspect_macros: ["A", "B"], output_mode: "percent_only" })
  expect(result).toMatchObject({ status: "PRELIMINARY", output_mode: "percent_only", checks: { item_totals: true },
    item_profiles: { count: 4, shown: 4 }, totals: { unit_gp_growth_pct: -26.67 },
    macro: { count: 4, gp_bridge: { declines_pp: -56.67, selected_pp: -56.67, offsets_pp: 66.67 } } })
  expect(actions.map(([name]) => name)).toEqual(["weekly_market_items", "read", "read", "shell", "ssas_execute_query"])
  expect(actions[1][1]).toContain("analytics/market_items.py")
  expect(calls).toHaveLength(1)
  expect(JSON.stringify({ result, updates })).not.toMatch(/PRIVATE_|private-version|cab-|EVALUATE|"(gp|revenue|cost|unit_gp|average_price|delta_gp|delta_revenue|rows)":/)
  const fullRun = fixture(items, bridge.weeklyMarketItems)
  const full = await fullRun.run({ inspect_macros: ["A", "B"] })
  expect(full).toMatchObject({ status: "PRELIMINARY", output_mode: "full" })
  expect(full.macro.profiles.find(p => p.key === "A").name).toBe("Категория А")
  expect(JSON.stringify(result)).not.toContain("Категория А")
  expect(full.item_profiles.profiles.find(p => p.key === "repeat")).toMatchObject({
    gp: [80, 32], average_price: [60, 55], unit_gp: [20, 4], delta_gp: -48,
  })
  expect(fullRun.calls).toEqual(calls)
})

test("ЕКОМ YD uses an isolated shared source even with another FBO and inactive schemes", async () => {
  const { run } = fixture(shared, bridge.weeklyMarketItems)
  const input = { channel: "ЕКОМ", inspect_macros: ["A", "B"], inspect_items: ["repeat", "in", "out"] }
  for (const options of [input, { ...input, output_mode: "percent_only" }]) {
    const r = await run(options)
    expect(r.status).toBe("PRELIMINARY")
    expect(r.output_mode).toBe(options.output_mode ?? "full")
    expect(r.scope.sales_cabinets_by_scheme.DBS).toEqual([0, 0])
    expect(r.created_by_scheme["FBO+FBS"].paired_sales.qty).toEqual([14, 19])
    expect(r.item_profiles.profiles[0].created_by_scheme["FBO+FBS"].paired_sales.qty).toEqual([4, 6])
    if (options.output_mode) expect(JSON.stringify(r)).not.toMatch(/Категория А|YD ECOM|"(gp|revenue|name)":/)
  }
})

test("the summary validator accepts the Python fact matrix for every channel and market", async () => {
  for (const [channel, market, schemes] of matrix) {
    const data = structuredClone(items)
    for (const row of data.rows) {
      row[1] = channel
      row[2] = market
      if (row[4]) row[3] = schemes["abcd".indexOf(row[4].at(-1)) % schemes.length]
    }
    const result = await fixture(data, bridge.weeklyMarketItems).run({ channel, market, inspect_macros: ["A", "B"] })
    expect(result.status).toBe("PRELIMINARY")
    expect(result.scope.schemes).toEqual(schemes)
  }
})

test("requested item traces keep both schemes, sales and funnel independent and redact amounts", async () => {
  const { run, calls } = fixture(traced, bridge.weeklyMarketItems)
  const args = { market: "OZON", inspect_macros: ["A", "B"], inspect_items: ["repeat", "in", "out"], output_mode: "percent_only" }
  const result = await run(args)
  expect(result.status).toBe("PRELIMINARY")
  expect(result.checks.item_sources).toBe(true)
  expect(result.row_counts).toMatchObject({ trace: 28, trace_total: 14 })
  expect(result.item_profiles.profiles[0]).toMatchObject({ key: "repeat",
    sales_by_scheme: { "C&C": { qty: [4, null] }, DBS: { qty: [null, 8] } },
    created_by_scheme: { DBS: { ordered_qty: [null, null] } },
  })
  expect(JSON.stringify(result)).not.toMatch(/"(gp|revenue|unit_gp|created_revenue|rows)":|cab-|RawOrderedQty/)
  expect(calls).toHaveLength(1)
  const blocked = await run({ ...args, inspect_items: ["repeat"] })
  expect(blocked.status).toBe("BLOCKED")
  expect(blocked).not.toHaveProperty("item_profiles")
  expect(calls).toHaveLength(2)
})

test("daily item and source diagnostics are relative and use one SSAS statement", async () => {
  const { run, calls } = fixture(ordered, bridge.weeklyMarketItems)
  const result = await run({ market: "OZON", inspect_macros: ["A", "B"], output_mode: "percent_only" })
  expect(result.status).toBe("PRELIMINARY")
  expect(result.created_by_scheme["C&C"]).toMatchObject({
    ordered_qty: [70, 35], created_contribution_pp: -16, created_unit_growth_pct: 60,
  })
  const daily = result.item_profiles.profiles.find(p => p.key === "repeat").daily
  expect(daily.qty).toEqual([null, null, null, 1, 1, 1, 1, null, null, null, 2, 2, 2, 2])
  expect(daily.gp_contribution_pp).toEqual([null, null, null, -5.71, -5.71, -5.71, -5.71])
  expect(JSON.stringify(result)).not.toMatch(/"(revenue|gp|unit_gp|created_revenue|average_price|rows)":|cab-|RawOrderedQty/)
  expect(calls).toHaveLength(1)
})

test("unit gross profit bridge uses the entire inspected scope without disclosing amounts", async () => {
  const data = structuredClone(items)
  data.rows = data.rows.filter(r => !["detail", "item"].includes(r[0]) || r[6] === "A")
  data.row_count = data.rows.length
  const { run, calls } = fixture(data, bridge.weeklyMarketItems)
  const result = await run({ inspect_macros: ["A"], output_mode: "percent_only" })
  expect(result.item_profiles.unit_gp_bridge).toEqual({ inspected_qty: [7, 14], other_qty: [7, 7],
    inspected_qty_share_pct: [50, 66.67], inspected_gp_share_pct: [66.67, 24.24], mix_pp: 11.11, within_pp: -37.78 })
  expect(calls).toHaveLength(1)
  expect(JSON.stringify(result)).not.toMatch(/"(gp|revenue|unit_gp|rows)":/)
})

test("item permissions, required codes, filters and failures are enforced before disclosing results", async () => {
  const data = structuredClone(items)
  const { run, calls, context } = fixture(data, bridge.weeklyMarketItems)
  const input = { inspect_macros: ["A", "B"] }
  context.agent = "manager"
  await expect(run(input)).rejects.toThrow("Build")
  context.agent = "build"
  await expect(run(input, async action => {
    if (action === "ssas_execute_query") throw Error("denied")
  })).rejects.toThrow("denied")
  for (const invalid of [{}, { ...input, item: "x" }, { ...input, scheme: "FBS" }, { ...input, cabinet: "cab-a" }]) {
    expect(await run(invalid)).toMatchObject({ status: "BLOCKED", step: "input" })
  }
  expect(calls).toHaveLength(0)
  data.rows.find(r => r[0] === "item")[data.columns.indexOf("[RawGP]")] = 9654321
  const blocked = await run(input)
  expect(blocked).toMatchObject({ status: "BLOCKED", step: "items", row_counts: { item: 28, detail: 28 } })
  expect(JSON.stringify(blocked)).not.toMatch(/9654321|private|cab-|"(item_profiles|totals|profiles|rows)":/)
  expect(calls).toHaveLength(1)
  data.truncated = true
  const cut = await run(input)
  expect(cut).toMatchObject({ status: "BLOCKED", step: "market" })
  expect(cut.reason).toContain("усечён")
})

test("one Build call returns both weeks and all macros without amounts in percent_only", async () => {
  const { run, calls, actions, updates } = fixture()
  expect(typeof bridge.weeklyMarket).toBe("function")
  const result = await run({ output_mode: "percent_only" })
  expect(result.status).toBe("PRELIMINARY")
  expect(result.output_mode).toBe("percent_only")
  expect(result.seasonality.calendar).toMatchObject({ status: "incomplete", days: [0, 0] })
  expect(result.totals).toMatchObject({ revenue_growth_pct: 50, gp_growth_pct: 10, created_revenue_growth_pct: 20,
    average_price_growth_pct: 0, unit_gp_growth_pct: -26.67, markup_change_pp: -10, qty: [14, 21] })
  expect(result.macro.gp_bridge).toEqual({ declines_pp: -56.67, selected_pp: -56.67, offsets_pp: 66.67 })
  expect(JSON.stringify(result)).not.toMatch(/"buyout[^"]*":/)
  expect(result.macro.profiles).toHaveLength(4)
  expect(result.macro.profiles.find(p => p.key === "A").growth_gap_contribution_pp).toBe(-90)
  expect(calls).toHaveLength(1)
  expect(result.audit).toEqual([{ step: "market", status: "received", max_rows: calls[0].max_rows }])
  expect(actions.map(([action]) => action)).toEqual(["weekly_market", "read", "read", "shell", "ssas_execute_query"])
  expect(JSON.stringify({ result, updates })).not.toMatch(/PRIVATE_|private-version|cab-a|EVALUATE|"(gp|revenue|cost|created_revenue|average_price|delta_gp|delta_revenue|declines|offsets|checked_facts|rows)":/)
})

test("one statement compares calendar, weekdays and pre-base trend; history errors release no figures", async () => {
  const data = structuredClone(holiday)
  const { run, calls, actions } = fixture(data)
  const input = { end_date: "2027-01-10", output_mode: "percent_only" }
  const relative = await run(input)
  expect(relative).toMatchObject({
    status: "PRELIMINARY", row_counts: { hist_total: 43, hist_day: 86, hist_macro: 86 },
    seasonality: {
      calendar: { status: "observed", gp_prior_growth_pct: -50, gp_diff_pp: 0, gp_yoy_pct: [100, 100] },
      weekdays: { revenue_diff_pp: -3.85 }, trend: { gp_vs_median_pct: [71.43, -14.29], gp_vs_last_prebase_pct: [0, -50] },
    },
  })
  expect(relative.macro.profiles.find(p => p.key === "A").calendar_gp_diff_pp).toBe(0)
  expect(calls).toHaveLength(1)
  expect(actions[1][1]).toContain("analytics/seasonality.py")
  const full = await run({ ...input, output_mode: "full" })
  expect(full.seasonality).toEqual(relative.seasonality)
  expect(calls[0]).toEqual(calls[1])
  data.rows.find(r => r[0] === "hist_macro")[data.columns.indexOf("[RawGP]")] = 9654321
  const blocked = await run(input)
  expect(blocked).toMatchObject({ status: "BLOCKED", step: "history" })
  expect(blocked).not.toHaveProperty("seasonality")
  expect(JSON.stringify({ relative, blocked })).not.toMatch(/9654321|private|cab-|"(gp|revenue|RawGP|rows|cost)":/)
})

test("compact summaries keep all market profiles and their own historical references", async () => {
  const data = structuredClone(holiday)
  // Split every current category but A into daily keys. The history still has A and B.
  let i = 0
  for (const row of data.rows) {
    if (row[0] === "macro" && row[6] !== "A") row[6] = `part-${i++}`
  }
  const { run } = fixture(data)
  const result = await run({ end_date: "2027-01-10" })
  expect(result.status).toBe("PRELIMINARY")
  const { profile_fields: fields, profiles } = result.macro
  expect(profiles).toHaveLength(29)
  expect(fields).toContain("calendar_gp_diff_pp")
  const a = profiles.find(row => row[fields.indexOf("key")] === "A")
  expect(a[fields.indexOf("name")]).toBe("Категория А")
  expect(a[fields.indexOf("calendar_gp_diff_pp")]).toBe(0)
  expect(a[fields.indexOf("calendar_gp_yoy_pct")]).toEqual([100, 100])
  const relative = await run({ end_date: "2027-01-10", output_mode: "percent_only" })
  expect(relative.status).toBe("PRELIMINARY")
  expect(relative.macro.count).toBe(29)
  expect(JSON.stringify(relative)).not.toMatch(/Категория А|"(name|gp|revenue|delta_gp|delta_revenue)"/)
})

test("full uses the same statement; private source metadata never enters the summary", async () => {
  const normal = fixture(), privateRun = fixture()
  const full = await normal.run()
  expect(full.output_mode).toBe("full")
  expect(full.status).toBe("PRELIMINARY")
  expect(full.totals.average_price).toEqual([50, 50])
  expect(full.totals.created_revenue).toEqual([875, 1050])
  expect(normal.calls[0].query).not.toMatch(/Выкупаемость|Buyout/)
  expect(JSON.stringify(full)).not.toMatch(/"buyout[^"]*":/)
  expect(JSON.stringify(full)).not.toMatch(/PRIVATE_|private-version|cab-a|EVALUATE/)
  const relative = await privateRun.run({ output_mode: "percent_only" })
  expect(relative.status).toBe("PRELIMINARY")
  expect(privateRun.calls).toEqual(normal.calls)
  expect(normal.actions[1][1]).toContain("analytics/market_dax.py")
  expect(normal.actions[1][1]).toContain("analytics/weekly_market.py")
  expect(normal.actions[3][1]).toEqual(["python3 -B -E -s -S -X utf8 -m analytics.weekly_market"])
})

test("market forbids widening a request or losing tool permissions", async () => {
  const { run, calls, context, source } = fixture()
  context.agent = "analyst"
  await expect(run()).rejects.toThrow("Build")
  context.agent = "build"
  await expect(run({}, async action => {
    if (action === "ssas_execute_query") throw Error("denied")
  })).rejects.toThrow("denied")
  for (const filters of [{ scheme: "DBS" }, { cabinet: "cab-a" }, { inspect_macros: ["A"] }, { query: "x" }]) {
    expect(await run(filters)).toMatchObject({ status: "BLOCKED", step: "input" })
  }
  source.options.codemode = true
  expect(await run()).toMatchObject({ status: "BLOCKED", step: "source" })
  expect(calls).toHaveLength(0)
})

test("market rejects conflicting representations and returns no rows or monetary gaps", async () => {
  const corrupt = structuredClone(table)
  corrupt.rows.find(row => row[0] === "total")[corrupt.columns.indexOf("[RawCreated]")] = 9654321
  const { run } = fixture(corrupt)
  const blocked = await run({ output_mode: "percent_only" })
  expect(blocked).toMatchObject({ status: "BLOCKED", step: "market", output_mode: "percent_only" })
  expect(blocked.reason).toContain("Created")
  expect(JSON.stringify(blocked)).not.toMatch(/PRIVATE_|9654321|cab-a|private-version|"(rows|totals|profiles)":/)
  const ambiguous = fixture()
  ambiguous.source.execute = async () => ({ content: JSON.stringify(table), structuredContent: corrupt })
  expect(await ambiguous.run()).toMatchObject({ status: "BLOCKED", step: "market" })
  const truncated = fixture()
  const cut = { ...table, truncated: true }
  truncated.source.execute = async () => ({ content: JSON.stringify(cut), structuredContent: cut })
  expect((await truncated.run()).reason).toContain("усечён")
})

test("first invalid calendar key identifies the failing part without exposing the cell or retrying", async () => {
  const data = structuredClone(table)
  data.rows.sort((a, b) => Number(b[0] === "total") - Number(a[0] === "total"))
  data.rows[0][data.columns.indexOf("[DayKey]")] = "2026-12-13T00:00:00+03:00"
  const { run, calls } = fixture(data)
  const result = await run({ output_mode: "percent_only" })
  expect(result).toMatchObject({
    status: "BLOCKED", step: "market", row_counts: { scope: 0, total: 0, day: 0, macro: 0 },
    audit: [{ step: "market", status: "received", max_rows: 10000 }],
  })
  expect(calls).toHaveLength(1)
  expect(result.reason).toMatch(/DayKey.*total/)
  expect(JSON.stringify(result)).not.toMatch(/2026|03:00|PRIVATE_|cab-a|private-version|"(rows|totals|profiles)":/)
})

test("a missing weekly funnel counter returns only safe checks from the same SSAS response", async () => {
  const data = structuredClone(table)
  data.rows.sort((a, b) => Number(b[0] === "total") - Number(a[0] === "total"))
  data.rows[0][data.columns.indexOf("[FunnelRows]")] = null
  data.rows[0][data.columns.indexOf("[Created]")] = 9654321
  const { run, calls } = fixture(data)
  const result = await run({ output_mode: "percent_only" })
  expect(calls).toHaveLength(1)
  expect(result).toMatchObject({
    status: "BLOCKED", step: "market", output_mode: "percent_only",
    audit: [{ step: "market", status: "received", max_rows: 10000 }],
    funnel_checks: {
      base: { empty: false, funnel_rows: null, created_present: true, funnel_days: 7, sales_days: 7 },
      current: { empty: false, funnel_rows: 7, created_rows: 7, funnel_sources: 1 },
    },
  })
  expect(result.reason).toContain("FunnelRows")
  expect(result.funnel_checks.base).not.toHaveProperty("buyout_present")
  expect(JSON.stringify(result)).not.toMatch(/9654321|PRIVATE_|cab-a|private-version|"(rows|totals|profiles|Created|RawCreated)":/)
})

test("sparse amounts reconcile once; quantity without an amount blocks without disclosure", async () => {
  const data = structuredClone(sparse)
  const { run, calls } = fixture(data)
  const result = await run({ output_mode: "percent_only" })
  expect(calls).toHaveLength(1)
  expect(result).toMatchObject({
    status: "PRELIMINARY", totals: { created_revenue_growth_pct: 20, revenue_growth_pct: 50 },
    funnel_checks: {
      base: { funnel_rows: 70, created_rows: 14, blank_created_rows: 56, qty_without_amount_rows: 0,
        funnel_sources: 2, amount_sources: 1, created_sources: 1, created_schemes: ["C&C"] },
      current: { funnel_rows: 84, created_rows: 21, blank_created_rows: 63 },
    },
  })
  const week = data.rows.find(r => r[0] === "total")
  week[data.columns.indexOf("[QtyWithoutAmountRows]")] = 1
  week[data.columns.indexOf("[RawCreated]")] = 9654321
  const blocked = await fixture(data).run()
  expect(blocked).toMatchObject({ status: "BLOCKED", step: "market",
    funnel_checks: { base: { qty_without_amount_rows: 1, funnel_schemes: ["C&C", "DBS"] } } })
  expect(blocked).not.toHaveProperty("totals")
  expect(JSON.stringify([result, blocked])).not.toMatch(/PRIVATE_|9654321|cab-|private-version|"(rows|Created|RawCreated|created_revenue|gp|revenue)":/)
})

test("scope and weekly checks coexist without daily conclusions or raw identifiers", async () => {
  const data = structuredClone(table)
  data.rows.find(r => r[0] === "scope")[4] = "private-cabinet "
  data.rows.find(r => r[0] === "day")[3] = "private-scheme"
  data.rows.find(r => r[0] === "total")[data.columns.indexOf("[FunnelRows]")] = null
  const { run, calls } = fixture(data)
  const result = await run({ output_mode: "percent_only" })
  expect(calls).toHaveLength(1)
  expect(result).toMatchObject({
    status: "BLOCKED", step: "market", output_mode: "percent_only",
    scope_checks: {
      scope: { cabinet_errors: { edge_space: 1 } }, day: { scheme_errors: { outside_matrix: 1 } },
    },
    funnel_checks: {
      base: { funnel_rows: null, sales_days: null, created_days: null },
      current: { funnel_rows: 7, funnel_days: null, funnel_sources: null, amount_sources: null,
        created_sources: null, created_schemes: null, amount_schemes: null, funnel_schemes: null },
    },
  })
  expect(result.reason).toContain("Отклонены ключи: кабинет (scope), схема (day)")
  expect(JSON.stringify(result)).not.toMatch(/private|PRIVATE_|cab-a|"(rows|totals|profiles|Created|RawCreated)":/)
})

test("unassigned activity does not enter the summary; corrupt keys and B2B still fail", async () => {
  const data = structuredClone(table)
  const blank = data.columns.indexOf("[CabinetBlank]")
  const orphan = [...data.rows.find(r => r[0] === "scope")]
  orphan[4] = null
  orphan[blank] = 1
  data.rows.push(orphan)
  data.row_count++
  const day = data.rows.find(r => r[0] === "day")
  const extra = [...day]
  extra[4] = null
  extra[blank] = 1
  extra[data.columns.indexOf("[GP]")] = 9654321
  extra[data.columns.indexOf("[Qty]")] = 30
  data.rows.push(extra)
  data.row_count++
  const { run, calls } = fixture(data)
  const overview = await run()
  expect(calls).toHaveLength(1)
  expect(overview).toMatchObject({
    status: "PRELIMINARY", scope: { cabinet_count: 4, blank_cabinet_groups: 1,
      created_cabinets_by_scheme: { "C&C": [1, 1] } },
    totals: { qty: [14, 21], gp_growth_pct: 10, created_revenue_growth_pct: 20 },
  })
  expect(JSON.stringify(overview)).not.toContain("9654321")
  for (const [name, flag, code] of [[null, 0, "wire_null"], ["PRIVATE_b2b", 0, "b2b"]]) {
    day[4] = name
    day[blank] = flag
    const result = await fixture(data).run()
    expect(result).toMatchObject({
      status: "BLOCKED", step: "market", scope_checks: { day: { cabinet_errors: { [code]: 1 } } },
      funnel_checks: { current: { funnel_days: null } },
    })
    expect(result).not.toHaveProperty("macro")
    expect(JSON.stringify(result)).not.toMatch(/PRIVATE_|cab-a|"(totals|rows)":/)
  }
})

test("unexpected diagnostic fields from a damaged market worker never reach the model", async () => {
  const dir = await mkdtemp(resolve(tmpdir(), "market-worker-"))
  try {
    const { context, source } = fixture()
    await mkdir(resolve(dir, "analytics"))
    await mkdir(resolve(dir, "knowledge"))
    for (const name of ["knowledge/cards", "knowledge/__init__.py", "knowledge/INDEX.md", "analytics/__init__.py",
      "analytics/weekly.py", "analytics/weekly_dax.py", "analytics/weekly_output.py", "analytics/p1.py",
      "analytics/scope.py", "analytics/market_dax.py", "analytics/seasonality.py"]) {
      await cp(resolve(root, name), resolve(dir, name), { recursive: true })
    }
    const counts = { scope: 0, total: 2, day: 0, macro: 0, hist_total: 0, hist_day: 0, hist_macro: 0 }
    const checks = (await fixture().run()).funnel_checks
    for (const reason of ["Категория А", "Я".repeat(25000)]) {
      const out = { result: { status: "BLOCKED", step: "market", reason, output_mode: "percent_only", row_counts: counts } }
      await writeFile(resolve(dir, "analytics/weekly_market.py"), `print(${JSON.stringify(JSON.stringify(out))})\n`)
      const blocked = await bridge.weeklyMarket(dir, { ...request, output_mode: "percent_only" }, context, source, async () => {})
      expect(blocked.status).toBe("BLOCKED")
      expect(JSON.stringify(blocked)).not.toContain(reason)
      expect(Buffer.byteLength(JSON.stringify(blocked))).toBeLessThan(48 * 1024)
    }
    for (const invalid of [{ row_counts: { ...counts, extra: "PRIVATE_VALUE" } },
      { funnel_checks: { ...checks, base: { ...checks.base, created_schemes: ["PRIVATE_VALUE"] } } },
      { funnel_checks: { ...checks, base: { ...checks.base, blank_created_rows: "PRIVATE_VALUE" } } },
      { scope_checks: { scope: { cabinet_errors: { PRIVATE_VALUE: 1 } }, day: {} } }]) {
      const out = { result: { status: "BLOCKED", step: "market", reason: "Ошибка", output_mode: "percent_only",
        row_counts: counts, ...invalid } }
      await writeFile(resolve(dir, "analytics/weekly_market.py"), `print(${JSON.stringify(JSON.stringify(out))})\n`)
      const blocked = await bridge.weeklyMarket(dir, { ...request, output_mode: "percent_only" }, context, source, async () => {})
      expect(JSON.stringify(blocked)).not.toContain("PRIVATE_VALUE")
      expect([blocked.status, blocked.step]).toEqual(["BLOCKED", "worker"])
    }
    const input = { ...request, inspect_macros: ["A", "B"], output_mode: "percent_only" }
    const { run } = fixture(items, bridge.weeklyMarketItems)
    const { source: _, audit, ...verified } = await run(input)
    const page = verified.item_profiles
    const badPages = [
      { ...page, profiles: [{ ...page.profiles[0], daily: { ...page.profiles[0].daily, raw: 9654321 } },
        ...page.profiles.slice(1)] },
      { ...page, unit_gp_bridge: { raw: 9654321 } },
      { ...page, profiles: [{ ...page.profiles[0], unexpected: "PRIVATE_VALUE" }, ...page.profiles.slice(1)] },
      { ...page, shown: 1 }, { ...page, next_offset: 1 }, { ...page, categories: page.categories.slice(1) },
    ]
    const history = verified.seasonality
    const macro = verified.macro
    async function rejects(input, result) {
      const worker = `import json\nprint(json.dumps(dict(step="market", query="EVALUATE\\nROW(\\"x\\",1)", max_rows=10000)),flush=True)\ninput()\nprint(${JSON.stringify(JSON.stringify({ result }))})\n`
      await writeFile(resolve(dir, "analytics/market_items.py"), worker)
      const blocked = await bridge.weeklyMarketItems(dir, input, context, source, async () => {})
      expect([blocked.status, blocked.step]).toEqual(["BLOCKED", "worker"])
      expect(blocked.audit).toHaveLength(1)
      expect(JSON.stringify(blocked)).not.toMatch(/PRIVATE_VALUE|9654321/)
    }
    const focus = { ...input, market: "OZON", inspect_items: ["repeat", "in", "out"] }
    const { source: origin, audit: steps, ...valid } = await fixture(traced, bridge.weeklyMarketItems).run(focus)
    const yd = { ...focus, channel: "ЕКОМ", market: "YD" }
    const { source: ys, audit: ya, ...pairResult } = await fixture(shared, bridge.weeklyMarketItems).run(yd)
    pairResult.item_profiles.profiles[0].created_by_scheme["FBO+FBS"].funnel_source_counts.fill(2)
    await rejects(yd, pairResult)
    for (const corrupt of [
      r => { r.checks.rows = [{ RawGP: 9654321 }] },
      r => { r.row_counts.trace = 0 },
      r => { r.row_counts.trace_total = 29 },
      r => { r.item_profiles.profiles[0].sales_by_scheme.DBS.raw = 9654321 },
      r => { r.item_profiles.profiles[1].created_by_scheme["C&C"].daily_ordered_qty = [9654321] },
      r => { r.item_profiles.profiles[1].created_by_scheme["C&C"].funnel_source_counts.fill(0) },
      r => { r.item_profiles.profiles.reverse() },
      r => { delete r.item_profiles.profiles[1].sales_by_scheme },
      r => {
        r.scope.schemes = ["C&C"]
        delete r.created_by_scheme.DBS
        for (const key of ["sales_cabinets_by_scheme", "funnel_cabinets_by_scheme", "created_cabinets_by_scheme"])
          delete r.scope[key].DBS
        for (const p of r.item_profiles.profiles.slice(0, 3)) {
          delete p.sales_by_scheme.DBS
          delete p.created_by_scheme.DBS
        }
      },
    ]) {
      const result = structuredClone(valid)
      corrupt(result)
      await rejects(focus, result)
    }
    for (const invalid of [
      ...badPages.map(item_profiles => ({ item_profiles })),
      { created_by_scheme: { ...verified.created_by_scheme, PRIVATE_VALUE: {} } },
      { created_by_scheme: { ...verified.created_by_scheme, express: {
        ...verified.created_by_scheme.express, daily_created_growth_pct: [9654321] } } },
      { seasonality: undefined },
      { seasonality: { ...history, calendar: { ...history.calendar, gp_yoy_pct: [9654321, null] } } },
      { seasonality: { ...history, trend: { ...history.trend, raw: "PRIVATE_VALUE" } } },
      { totals: { ...verified.totals, unit_gp_growth_pct: "PRIVATE_VALUE" } },
      { totals: { ...verified.totals, rows: [{ RawGP: 9654321 }] } },
      { rules: { ...verified.rules, "GP-01": "PRIVATE_VALUE" } },
      { limits: [...verified.limits, { names: ["PRIVATE_VALUE"] }] },
      { periods: [["PRIVATE_VALUE"]] },
      { version_checked: ["PRIVATE_VALUE"] },
      { macro: { ...macro, names: { A: "PRIVATE_VALUE" } } },
      { macro: { ...macro, gp_bridge: { ...macro.gp_bridge, raw: 9654321 } } },
      { macro: { ...macro, gp_bridge: { declines_pp: -10, selected_pp: -13, offsets_pp: 20 } } },
      { macro: { ...macro, profiles: macro.profiles.map(p => ({ ...p, calendar_gp_prior: "PRIVATE_VALUE" })) } },
      { macro: { ...macro, profiles: macro.profiles.map(p => ({ ...p, name: "PRIVATE_VALUE" })) } },
      { macro: { ...macro, profile_fields: ["key", "prior_gp"], profiles: macro.profiles.map(p => [p.key, 9654321]) } },
    ]) {
      await rejects(input, { ...verified, ...invalid })
    }
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
