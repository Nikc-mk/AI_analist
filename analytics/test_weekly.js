import { expect, test } from "bun:test"
import { execFileSync } from "node:child_process"
import { cp, mkdir, mkdtemp, rm, symlink, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { weeklyProfit } from "../.opencode/plugins/weekly-profit/bridge.js"

const root = resolve(import.meta.dir, "..")
const [request, tables] = JSON.parse(execFileSync("python3", ["-B", "-E", "-s", "-S", "-X", "utf8", "-c",
  "import json; from analytics.test_weekly import REQUEST,fixture; print(json.dumps([REQUEST, fixture()]))",
], { cwd: root, encoding: "utf8" }))

function fixture(options = {}) {
  const controller = new AbortController()
  const updates = [], actions = [], calls = []
  const context = { agent: "build", signal: controller.signal, progress: async event => updates.push(event) }
  const source = {
    id: "ssas_execute_query", options: { namespace: "ssas", codemode: false },
    async execute(input, nested) {
      const step = ["Q6a", "Q6b", "days", "items"][calls.length]
      calls.push(input)
      await nested.progress({ status: "PRIVATE_PROGRESS" })
      const table = { ...tables[step], internal: "PRIVATE_METADATA" }
      if (step === "days") return { output: { result: table } }
      return { content: [{ type: "text", text: JSON.stringify(table) }] }
    },
  }
  const authorize = async (action, resources) => actions.push([action, resources])
  const run = (check = authorize) => weeklyProfit(root, { ...request, ...options }, context, source, check)
  return { run, context, actions, calls, source, controller, updates }
}

test("registered executor → isolated Python → only checked summary and stage audit", async () => {
  const { run, actions, calls, updates } = fixture()
  const result = await run()
  expect(result.status).toBe("PRELIMINARY")
  expect(result.checked_facts.length).toBeGreaterThan(0)
  expect(result.totals.delta_gp).toBe(27)
  expect(result.offers.share).toBe(.8)
  expect(result.macro.share).toBe(1)
  expect(result.offers.presence.both).toMatchObject({ count: 2, delta_gp: -13, margin_contribution_pp: -10.02 })
  expect(result.offers.presence.only_current.gp).toEqual([null, 120])
  expect(result.macro.profiles_checked).toBe(result.row_counts.Q6b)
  expect(result.macro.profiles.find(p => p.key === "B").presence.only_current.gp_growth_contribution_pp).toBeNull()
  expect(result.macro.profile_remainder.count).toBe(0)
  expect(result.item_profiles.profiles.find(p => p.key === "old").gp).toEqual([80, null])
  expect(result.audit.map(x => x.step)).toEqual(["Q6a", "Q6b", "days", "items"])
  expect(calls.map(x => x.max_rows)).toEqual([2, 1000, 15, 10000])
  expect(actions.filter(([action]) => action === "ssas_execute_query")).toHaveLength(4)
  expect(actions.find(([action]) => action === "shell")[1]).toEqual(["python3 -B -E -s -S -X utf8 -m analytics.weekly"])
  expect(JSON.stringify({ result, updates })).not.toContain("PRIVATE_")
  expect(JSON.stringify(result)).not.toContain("EVALUATE")
})

test("percent_only returns facts without amounts and preserves the four SSAS inputs", async () => {
  const standard = fixture()
  await standard.run()
  const { run, calls, actions } = fixture({ output_mode: "percent_only", inspect_items: ["new", "missing"] })
  const result = await run()
  expect(result.status).toBe("PRELIMINARY")
  expect(result.output_mode).toBe("percent_only")
  expect(result.checked_facts_count).toBe(2)
  expect(result.item_profiles.missing).toEqual(["missing"])
  expect(result.item_profiles.profiles[0].reasons).toContain("requested")
  expect(result.item_profiles.profiles[0].presence).toBe("only_current")
  expect(result.macro.largest_comparable_abs.delta_gp_sign).toBe(-1)
  expect(JSON.stringify(result)).not.toMatch(/"(gp|revenue|cost|delta_gp|macro_declines|macro_offsets|checked_facts|unit_gp|current_gp)":/)
  expect(calls).toEqual(standard.calls)
  expect(actions.find(([action]) => action === "read")[1]).toContain("analytics/weekly_output.py")
})

test("last page still reports a completed check with profiles outside this page", async () => {
  const { run, calls } = fixture({ output_mode: "percent_only", item_offset: 3 })
  const result = await run()
  expect(result.status).toBe("PRELIMINARY")
  expect(result.item_profiles).toMatchObject({ shown: 1, remaining_count: 3, next_offset: null })
  expect(result.item_profiles.page_note).toContain("1 из 4")
  expect(calls).toHaveLength(4)
})

test("percent_only suppresses discrepancy values on a blocked reconciliation", async () => {
  const { run, source } = fixture({ output_mode: "percent_only" })
  const original = source.execute
  source.execute = async (...args) => {
    const reply = await original(...args)
    if (!args[0].query.includes("[Товар_Но]")) return reply
    const table = JSON.parse(reply.content[0].text)
    table.rows[0][9] += 7654321
    return { content: JSON.stringify(table) }
  }
  const result = await run()
  expect(result.status).toBe("BLOCKED")
  expect(result.step).toBe("items")
  expect(result.reason).toContain("GP")
  expect(JSON.stringify(result)).not.toContain("7654321")
})

test("Q6a reports safe column types and stops before requesting any more data", async () => {
  const { run, source, calls } = fixture()
  const original = source.execute
  source.execute = async (...args) => {
    const reply = await original(...args)
    const table = JSON.parse(reply.content[0].text)
    table.rows[0][4] = "830,0000"
    table.rows[0][6] = null
    table.rows[0][9] = "PRIVATE_AMOUNT"
    return { content: JSON.stringify(table) }
  }
  const result = await run()
  expect(result.status).toBe("BLOCKED")
  expect(calls).toHaveLength(1)
  expect(result.row_counts).toEqual({ Q6a: 1 })
  expect(result.numeric_formats.Q6a.Revenue0).toEqual(["string:comma"])
  expect(result.reason).toContain("GP0 (null)")
  expect(result.reason).toContain("Cost1 (string:invalid)")
  expect(JSON.stringify(result)).not.toContain("PRIVATE_")
  expect(JSON.stringify(result)).not.toContain("830")
})

test("Q6a blocks a direct GP measure mismatch without exposing amounts", async () => {
  const { run, source, calls } = fixture()
  const original = source.execute
  source.execute = async (...args) => {
    const reply = await original(...args)
    const table = JSON.parse(reply.content[0].text)
    table.rows[0][table.columns.indexOf("[Cost0]")] = "538,2500"
    table.rows[0][table.columns.indexOf("[GPMatch0]")] = 0
    return { content: JSON.stringify(table) }
  }
  const result = await run()
  expect(result.status).toBe("BLOCKED")
  expect(calls).toHaveLength(1)
  expect(result.gp_checks[0]).toMatchObject({ ok: false, measure_mismatches: ["GP"] })
  expect(result.gp_checks[1].ok).toBe(true)
  expect(JSON.stringify(result)).not.toMatch(/PRIVATE_|538|детализация|checked_facts/)
})

test("Build only; missing authorizer and revoked permission stop the chain", async () => {
  const { run, calls, context } = fixture()
  context.agent = "manager"
  await expect(run()).rejects.toThrow("Build")
  context.agent = "build"
  await expect(run(null)).rejects.toThrow("Build")
  expect(calls).toHaveLength(0)
  await expect(run(async action => {
    if (action === "ssas_execute_query" && calls.length === 1) throw Error("denied")
  })).rejects.toThrow("denied")
  expect(calls).toHaveLength(1)
})

test("transport errors and ambiguous responses do not leak query or server message", async () => {
  for (const reply of [null, { isError: true, content: "PRIVATE_ERROR" },
    { content: [{ type: "text", text: "PRIVATE_DATA" }, { type: "text", text: "more" }] },
    { content: "PRIVATE_INVALID_JSON" }]) {
    const { run, source } = fixture()
    source.execute = async () => {
      if (!reply) throw Error("PRIVATE_EXCEPTION")
      return reply
    }
    const result = await run()
    expect(result.status).toBe("BLOCKED")
    expect(result.reason).not.toContain("лимит")
    expect(result.step).toBe("Q6a")
    expect(JSON.stringify(result)).not.toContain("PRIVATE_")
  }
})

test("an oversized SSAS reply explicitly names the transport limit and stops", async () => {
  const { run, source } = fixture({ output_mode: "percent_only" })
  source.execute = async () => ({ content: "x".repeat(16 * 1024 * 1024) })
  const result = await run()
  expect(result.status).toBe("BLOCKED")
  expect(result.reason).toContain("лимит передачи")
  expect(result.audit).toEqual([{ step: "Q6a", max_rows: 2, status: "error" }])
  expect(result.item_profiles).toBeUndefined()
})

test("session cancellation stops Python even when a pending MCP call never returns", async () => {
  const { run, source, controller } = fixture()
  source.execute = (_, context) => {
    controller.abort()
    expect(context.signal.aborted).toBe(true)
    return new Promise(() => {})
  }
  const result = await run()
  expect(result.status).toBe("BLOCKED")
  expect(result.reason).toContain("Отмена")
})

test("cancellation during progress prevents dispatch", async () => {
  const { run, context, controller, calls } = fixture()
  context.progress = async () => controller.abort()
  expect((await run()).status).toBe("BLOCKED")
  expect(calls).toHaveLength(0)
})

test("cancellation during an outstanding permission request does not start a query", async () => {
  const { run, controller, calls } = fixture()
  const result = await run(async action => {
    if (action === "ssas_execute_query") {
      controller.abort()
      return new Promise(() => {})
    }
  })
  expect(result.status).toBe("BLOCKED")
  expect(calls).toHaveLength(0)
})

test("contradictory structured payload and errors inside the JSON must not pass", async () => {
  for (const corrupt of [
    table => ({ structuredContent: { ...table, truncated: true } }),
    table => ({ output: { result: { ...table, row_count: 7 } } }),
    table => ({ content: JSON.stringify({ ...table, error: "PRIVATE_ERROR" }) }),
  ]) {
    const { run, source } = fixture()
    let count = 0
    source.execute = async () => {
      count++
      return { content: JSON.stringify(tables.Q6a), ...corrupt(tables.Q6a) }
    }
    const result = await run()
    expect(count).toBe(1)
    expect(result.status).toBe("BLOCKED")
    expect(JSON.stringify(result)).not.toContain("PRIVATE_ERROR")
  }
})

test("missing resources, linked cards and corrupt worker output fail closed", async () => {
  const dir = await mkdtemp(join(tmpdir(), "weekly-project-"))
  try {
    const { calls, context, source } = fixture()
    const check = () => weeklyProfit(dir, request, context, source, async () => {})
    await mkdir(join(dir, "knowledge"))
    await mkdir(join(dir, "analytics"))
    for (const name of ["knowledge/__init__.py", "knowledge/INDEX.md", "analytics/__init__.py",
      "analytics/weekly.py", "analytics/weekly_dax.py", "analytics/weekly_output.py", "analytics/p1.py", "analytics/scope.py"]) {
      await cp(join(root, name), join(dir, name))
    }
    const cards = join(dir, "knowledge/cards")
    expect((await check()).status).toBe("BLOCKED")
    await symlink(join(root, "knowledge/cards"), cards)
    expect((await check()).status).toBe("BLOCKED")
    await rm(cards)
    await cp(join(root, "knowledge/cards"), cards, { recursive: true })
    for (const text of ["PRIVATE_DATA", JSON.stringify({ result: { status: "BLOCKED", rows: ["PRIVATE_DATA"] } })]) {
      await writeFile(join(dir, "analytics/weekly.py"), `print(${JSON.stringify(text)})\n`)
      const result = await check()
      expect(result.status).toBe("BLOCKED")
      expect(JSON.stringify(result)).not.toContain("PRIVATE_DATA")
    }
    const stale = JSON.stringify({ result: { status: "BLOCKED", step: "items", reason: "PRIVATE_GAP" } })
    await writeFile(join(dir, "analytics/weekly.py"), `print(${JSON.stringify(stale)})\n`)
    const staleResult = await weeklyProfit(dir, { ...request, output_mode: "percent_only" }, context, source, async () => {})
    expect(staleResult.status).toBe("BLOCKED")
    expect(JSON.stringify(staleResult)).not.toContain("PRIVATE_GAP")
    const unsafe = JSON.stringify({ result: { status: "BLOCKED", output_mode: "percent_only",
      step: "items", reason: "Невязка GP = 7654321" } })
    await writeFile(join(dir, "analytics/weekly.py"), `print(${JSON.stringify(unsafe)})\n`)
    const blocked = await weeklyProfit(dir, { ...request, output_mode: "percent_only" }, context, source, async () => {})
    expect(blocked.status).toBe("BLOCKED")
    expect(JSON.stringify(blocked)).not.toContain("7654321")
    expect(calls).toHaveLength(0)
  } finally {
    await rm(dir, { recursive: true, force: true })
  }
})
