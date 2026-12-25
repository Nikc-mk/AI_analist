import { lstat, mkdir, open, unlink } from "node:fs/promises"
import { join } from "node:path"

const tag = name => body => `<${name}>${body}</${name}>`
const cell = name => (body, { align }) => {
  const style = `border:1px solid #becbd6;padding:7px 10px;text-align:${align || "left"};` +
    (name === "th" ? "background:#e8f1f5;" : "")
  return `<${name} style="${style}">${body}</${name}>`
}

// GFM silently drops surplus cells. Require consistent column counts before rendering.
function checkTables(source) {
  const cells = line => line.trim().replace(/^\||(?<!\\)\|$/g, "").split(/(?<!\\)\|/)
  const lines = source.split("\n").map(line => line.trim().replace(/^(?:>\s*)+/, ""))
  let count = 0
  for (let i = 1; i < lines.length; i++) {
    if (!lines[i].includes("|") || !lines[i - 1]) continue
    const row = cells(lines[i])
    if (!row.every(value => /^\s*:?-+:?\s*$/.test(value))) continue
    count++
    let j = i - 1
    for (; j < lines.length && lines[j]; j++) {
      if (cells(lines[j]).length !== row.length)
        throw new Error(`Проверь столбцы таблицы в строке ${j + 1}. Для | внутри ячейки используй \\|, после таблицы — пустую строку.`)
    }
    i = j
  }
  return count
}

function render(channel, markdown) {
  if (!["CL", "ЕКОМ"].includes(channel) || typeof markdown !== "string" || markdown.length > 100000)
    throw new Error("Нужны канал CL или ЕКОМ и отчёт до 100 000 символов")
  const source = markdown.trim().replace(/\r\n?/g, "\n")
  let tables = checkTables(source)
  // A line like “[Мера]: 120” would otherwise be an invisible Markdown link definition.
  const text = source.replace(/(^|[\t >])\[(?=[^\]\n]+\]:)/gm, "$1\\[")
  // Only generate our own tags. Link and image destinations never reach the page.
  const body = Bun.markdown.render(text, {
    text: Bun.escapeHTML,
    html: Bun.escapeHTML,
    heading: (body, { level }) => tag(`h${level}`)(body),
    paragraph: body => `<p>${body.replaceAll("\n", "<br>")}</p>`,
    blockquote: tag("blockquote"),
    strong: tag("strong"),
    emphasis: tag("em"),
    strikethrough: tag("del"),
    codespan: tag("code"),
    code: tag("pre"),
    hr: () => "<hr>",
    list: (body, { ordered, start }) => ordered ? `<ol start="${start}">${body}</ol>` : tag("ul")(body),
    listItem: tag("li"),
    table: rows => {
      tables--
      return `<table style="border-collapse:collapse;font-variant-numeric:tabular-nums">${rows}</table>`
    },
    thead: tag("thead"), tbody: tag("tbody"), tr: tag("tr"), th: cell("th"), td: cell("td"),
  }, { noHtmlBlocks: true, noHtmlSpans: true, tasklists: false, tables: true })
  if (tables !== 0) throw new Error("Проверь разметку таблиц и отдели их пустыми строками")

  // Check visible labels, including names split across inline formatting.
  const visible = body.replace(/<\/?(?:strong|em|del|code)>/g, "").replace(/<[^>]+>/g, "\n").trim()
  const labels = /(?<![\p{L}\d])(?:CL|ЕКОМ|ECOM)(?![\p{L}\d])/giu
  if (!visible.includes("\n") || !visible.split("\n", 1)[0].match(labels)?.includes(channel) ||
      visible.match(labels).some(label => label.toUpperCase() !== channel))
    throw new Error("Передай один канал с его названием в теме и текстом ниже")
  // The same initials can mean plan attainment. Never guess or rewrite the author's figures or IDs.
  if (/(?<![\p{L}\d_])Δ?ВП(?![\p{L}\d_])/iu.test(visible))
    throw new Error("Напиши показатель полностью: «валовая прибыль», «изменение валовой прибыли» или «выполнение плана».")
  return body
}

function page(channel, body) {
  const nonce = crypto.randomUUID()
  return `<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-${nonce}'; base-uri 'none'; form-action 'none'">
<title>${channel} · Управленческий отчёт</title>
<style>
body { max-width: 960px; margin: auto; padding: 1.5rem; color: #172f43; font: 16px/1.5 Arial,sans-serif }
header { display: flex; align-items: center; flex-wrap: wrap; gap: 1rem; color: #486070; user-select: none }
button { background: #12645c; color: white; border: 0; border-radius: 6px; padding: .6rem 1rem; font: inherit; cursor: pointer }
h1,h2,h3 { line-height: 1.25; color: #134a64 }
h1 { font-size: 1.6rem } h2 { font-size: 1.25rem }
article { overflow-x: auto } pre { white-space: pre-wrap }
table { width: 100% } tr:nth-child(even) { background: #f6f9fa }
@media print { header { display: none } article { overflow: visible } tr { break-inside: avoid } }
</style></head>
<body>
<header><button type="button" id="copy">Скопировать отчёт</button><span role="status" id="status"></span></header>
<article>${body}</article>
<script nonce="${nonce}">
document.getElementById("copy").onclick = async () => {
  const report = document.querySelector("article")
  const status = document.getElementById("status")
  try {
    await navigator.clipboard.write([new ClipboardItem({
      "text/html": new Blob([report.innerHTML], {type: "text/html"}),
      "text/plain": new Blob([report.innerText], {type: "text/plain"})
    })])
    status.textContent = "Отчёт скопирован"
  } catch {
    const selection = window.getSelection()
    selection.selectAllChildren(report)
    status.textContent = "Отчёт выделен. Нажмите Ctrl+C или ⌘C"
    if (document.execCommand("copy")) {
      selection.removeAllRanges()
      status.textContent = "Отчёт скопирован"
    }
  }
}
</script>
</body></html>
`
}

export async function saveReport(root, { channel, markdown }, authorize) {
  if (typeof authorize !== "function")
    throw new Error("Для записи нужна проверка разрешения инструмента save_report")
  const html = page(channel, render(channel, markdown))
  const stamp = new Date().toISOString().slice(0, 19).replaceAll(":", "-")
  const name = `${stamp}Z-${channel}-${crypto.randomUUID().slice(0, 8)}.html`
  const path = `reports/${name}`
  await authorize(path)
  const directory = join(root, "reports")
  await mkdir(directory, { recursive: true, mode: 0o700 })
  if (!(await lstat(directory)).isDirectory()) throw new Error("reports/ должен быть каталогом проекта")
  const file = join(directory, name)
  const handle = await open(file, "wx", 0o600)
  try {
    await handle.writeFile(html, "utf8").finally(() => handle.close())
  } catch (error) {
    await unlink(file)
    throw error
  }
  const query = new URLSearchParams({ "location[directory]": root })
  return { path, download: `/api/fs/read/reports/${encodeURIComponent(name)}?${query}` }
}
