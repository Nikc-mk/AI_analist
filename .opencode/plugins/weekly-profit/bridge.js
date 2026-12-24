import { spawn } from "node:child_process"
import { readdir, realpath } from "node:fs/promises"
import { join } from "node:path"
import { createInterface } from "node:readline"

const command = ["python3", "-B", "-E", "-s", "-S", "-X", "utf8", "-m", "analytics.weekly"]
const stages = ["Q6a", "Q6b", "days", "items"]
const sourceName = "ssas_execute_query"
const files = ["knowledge/cards", "knowledge/INDEX.md", "knowledge/__init__.py",
  "analytics/__init__.py", "analytics/scope.py", "analytics/p1.py", "analytics/weekly.py", "analytics/weekly_dax.py",
  "analytics/weekly_output.py"]
const summaryKeys = ["status", "scope", "periods", "totals", "flags", "checked_facts", "macro",
  "offers", "details", "rules", "row_counts", "numeric_formats", "gp_checks", "version_checked", "limits",
  "output_mode", "checked_facts_count", "item_profiles"]
const amounts = new Set(["checked_facts", "gp", "cost", "revenue", "delta_gp", "current_gp", "unit_gp",
  "unit_revenue", "delta_unit_gp", "delta_unit_revenue", "declines", "offsets", "covered", "remaining",
  "macro_declines", "macro_offsets"])

function hasAmounts(value) {
  return value !== null && typeof value === "object" &&
    Object.entries(value).some(([key, child]) => amounts.has(key) || hasAmounts(child))
}

async function cardPaths(root) {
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
export async function weeklyProfit(root, input, context, source, authorize) {
  if (context.agent !== "build" || typeof authorize !== "function") throw Error("weekly_profit: только Build")
  const audit = []
  const mode = input.output_mode === "percent_only" ? "percent_only" : "full"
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
    await wait(() => authorize("weekly_profit"))
    if (source?.id !== sourceName || source.options?.namespace !== "ssas" || source.options.codemode !== false ||
        typeof source.execute !== "function") return blocked("source", "Нужен прямой ssas_execute_query в этой сессии.")
    await wait(() => authorize("read", files))
    const cards = await cardPaths(root).catch(() => null)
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
        if (msg.result.status === "BLOCKED") {
          const { step, reason, row_counts, numeric_formats, gp_checks } = msg.result
          if (mode === "percent_only") {
            if (![...stages, "P1", "output", "input", "knowledge"].includes(step)) break
            // Do not forward arbitrary numerical diagnostics from a stale or damaged worker.
            const safe = typeof reason === "string" && /^[\p{L} ,.:()−-]+$/u.test(reason)
              ? reason : "Проверка не пройдена. См. этап, типы полей и результаты сверки."
            return { ...blocked(step, safe), row_counts, numeric_formats, gp_checks }
          }
          return { ...blocked(step, reason), row_counts, numeric_formats, gp_checks }
        }
        const checked = mode === "percent_only" ? msg.result.checked_facts_count : msg.result.checked_facts?.length
        if (msg.result.status !== "PRELIMINARY" || audit.length !== stages.length || !msg.result.item_profiles ||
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
