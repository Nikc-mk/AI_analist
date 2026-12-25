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
  files: [...commonFiles, "analytics/market_dax.py", "analytics/weekly_market.py"],
  stages: ["market"], steps: ["reconcile", "coverage"], defaultMode: "percent_only",
}
const marketKeys = ["status", "output_mode", "scope", "periods", "totals", "macro", "rules", "limits",
  "row_counts", "version_checked", "checks", "funnel_checks"]
const amounts = new Set(["checked_facts", "gp", "cost", "revenue", "delta_gp", "current_gp", "unit_gp",
  "unit_revenue", "delta_unit_gp", "delta_unit_revenue", "declines", "offsets", "covered", "remaining",
  "macro_declines", "macro_offsets", "created_revenue", "average_price", "delta_created_revenue",
  "delta_average_price", "delta_revenue"])

function hasAmounts(value) {
  return value !== null && typeof value === "object" &&
    Object.entries(value).some(([key, child]) => amounts.has(key) || hasAmounts(child))
}

const count = n => Number.isSafeInteger(n) && n >= 0
const schemes = values => Array.isArray(values) && values.length <= 4 && new Set(values).size === values.length &&
  values.every(s => ["C&C", "DBS", "express", "FBS", "FBO", "FBP"].includes(s))

function validMarketCounts(counts) {
  const parts = ["scope", "total", "day", "macro"]
  return counts && Object.keys(counts).length === parts.length && parts.every(k => count(counts[k])) &&
    Object.values(counts).reduce((a, b) => a + b, 0) <= 10000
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
  const flags = ["created_present", "raw_created_present", "buyout_present", "sales_rows_complete"]
  const counters = ["funnel_rows", "created_rows", "blank_created_rows", "qty_without_amount_rows"]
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

async function run(spec, root, input, context, source, authorize) {
  const { tool, command, files, stages } = spec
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
        if (spec === market && !validMarketCounts(msg.result.row_counts)) break
        if (msg.result.status === "BLOCKED") {
          const { step, reason, row_counts, numeric_formats, gp_checks } = msg.result
          if (mode === "percent_only" || spec === market) {
            if (![...stages, ...spec.steps, "output", "input", "knowledge"].includes(step)) break
            // Do not forward arbitrary numerical diagnostics from a stale or damaged worker.
            const safe = typeof reason === "string" && /^[\p{L} ,.:()−-]+$/u.test(reason)
              ? reason : "Проверка не пройдена. См. этап, типы полей и результаты сверки."
            if (spec === market) {
              const result = { ...blocked(step, safe), row_counts }
              const scope = msg.result.scope_checks
              if (scope !== undefined) {
                if (step !== "market" || !validScopeChecks(scope)) break
                result.scope_checks = scope
              }
              const checks = msg.result.funnel_checks
              if (checks !== undefined) {
                if (!["market", "reconcile"].includes(step) || !validFunnelChecks(checks, scope !== undefined)) break
                result.funnel_checks = checks
              }
              return result
            }
            return { ...blocked(step, safe), row_counts, numeric_formats, gp_checks }
          }
          return { ...blocked(step, reason), row_counts, numeric_formats, gp_checks }
        }
        if (msg.result.status !== "PRELIMINARY" || audit.length !== stages.length) break
        if (spec === market) {
          const { macro, checks } = msg.result
          if (Object.keys(msg.result).some(key => !marketKeys.includes(key)) || checks?.days !== 14 ||
              !validFunnelChecks(msg.result.funnel_checks, false) ||
              checks.direct_measures !== true || checks.ratios !== true || checks.macro_totals !== true ||
              !Array.isArray(macro?.profiles) || !macro.count || macro.count !== macro.profiles.length) break
          const fields = macro.profile_fields
          if (fields !== undefined) {
            if (!Array.isArray(fields) || !fields.includes("key") ||
                (mode === "percent_only" && fields.some(k => amounts.has(k))) ||
                macro.profiles.some(p => !Array.isArray(p) || p.length !== fields.length)) break
          } else if (macro.profiles.some(p => !p || Array.isArray(p) || !Object.hasOwn(p, "key"))) break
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
