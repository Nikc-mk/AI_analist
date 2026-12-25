import { afterEach, beforeEach, expect, spyOn, test } from "bun:test"
import { mkdtemp, open, readFile, readdir, rm, stat, symlink } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { saveReport } from "../.opencode/plugins/financial-report/report.js"

let root
beforeEach(async () => { root = await mkdtemp(join(tmpdir(), "отчёт МП ")) })
afterEach(async () => { await rm(root, { recursive: true, force: true }) })

const saveInFixture = input => saveReport(root, input, path => {
  expect(path).toMatch(/^reports\/[^/]+\.html$/)
})

const report = {
  channel: "ЕКОМ",
  markdown: `# ЕКОМ / WB · 14–20 декабря

**Валовая прибыль** ниже на 1 200,50 ₽.
[Оборот факт API, руб]: 7200

| МАКРО | Изменение |
|---|---:|
| А & Б | −1 200,50 ₽ |
| В \\| Г | +3,5% |

- Проверить цену при марже < 5%.`,
}

test("calling the writer without the OpenCode permission check creates nothing", async () => {
  await expect(saveReport(root, report)).rejects.toThrow("save_report")
  expect(await readdir(root)).toEqual([])
})

test("the browser download points to the exact private, self-contained report", async () => {
  const { path, download } = await saveInFixture(report)
  const file = join(root, path)
  const url = new URL(download, "https://opencode.example")
  expect(url.searchParams.get("location[directory]")).toBe(root)
  expect(decodeURIComponent(url.pathname)).toBe(`/api/fs/read/${path}`)
  expect((await stat(file)).mode & 0o777).toBe(0o600)
  const html = await readFile(file, "utf8")
  expect(html).toContain('<meta charset="utf-8">')
  const body = html.match(/<article>(.*?)<\/article>/s)[1]
  for (const token of ["<h1>ЕКОМ", "<strong>Валовая прибыль</strong>", "[Оборот факт API, руб]: 7200",
    "<table", "<thead>", "<tbody>", "А &amp; Б", "−1 200,50 ₽", "В | Г", "+3,5%", "<li>", "&lt; 5%"])
    expect(body).toContain(token)
  expect(body).not.toContain("Скопировать")
})

test("repeated exports are separate and only contain the requested channel", async () => {
  const cl = { channel: "CL", markdown: "# CL / YD\n\nТМЗ: нет данных." }
  const files = await Promise.all([report, report, cl].map(saveInFixture))
  expect(new Set(files.map(item => item.path)).size).toBe(3)
  const html = await readFile(join(root, files[2].path), "utf8")
  expect(html).toContain("ТМЗ: нет данных.")
  expect(html).not.toContain("ЕКОМ")
})

test("ambiguous profit shorthand cannot reach the report or its clipboard copy", async () => {
  for (const markdown of [
    "# ЕКОМ · ВП\n\nИтог", "# ЕКОМ\n\n**ВП** выросла", "# ЕКОМ\n\nСнижение **В**П",
    "# ЕКОМ\n\nВаловая прибыль (ВП)", "# ЕКОМ\n\n| Категория | ΔВП |\n|---|---:|\n| А | −5% |",
  ]) {
    await expect(saveInFixture({ ...report, markdown })).rejects.toThrow("валовая прибыль")
  }
  expect(await readdir(root)).toEqual([])
  const markdown = "# CL · Выполнение плана по валовой прибыли\n\nВклад ВП123 в изменение валовой прибыли: +1 п.п."
  const { path } = await saveInFixture({ channel: "CL", markdown })
  expect(await readFile(join(root, path), "utf8")).toContain("Вклад ВП123 в изменение валовой прибыли")
})

test("invalid scopes, empty reports and inconsistent rows are not saved", async () => {
  for (const markdown of ["", "ЕКОМ", "# CL / WB\nЕКОМ", "# ЕКОМ\nОстаток CL", "# ЕКОМ\nECOM",
    "# [WB](ЕКОМ)\n\nВаловая прибыль: −100 ₽", "# ЕКОМ / WB\n\n**C**L: −100 ₽",
    "# ЕКОМ / WB\n\n> | МАКРО | Валовая прибыль |\n> |---|---:|\n> | А | Б | −1 200,50 ₽ |",
    "# ЕКОМ\n\n| Площадка | Валовая прибыль |\n|---|---|\n| А | Б | −900 ₽ |"]) {
    await expect(saveInFixture({ ...report, markdown })).rejects.toThrow()
  }
  await expect(saveInFixture({ ...report, channel: "../ЕКОМ" })).rejects.toThrow()
  expect(await readdir(root)).toEqual([])
})

test("the permission check sees the actual channel and file before writing", async () => {
  const check = async path => {
    if (path.includes("-ЕКОМ-")) throw new Error("Запрещено")
    expect(path).toMatch(/^reports\/[^/]+-CL-[a-f0-9]+\.html$/)
  }
  await expect(saveReport(root, report, check)).rejects.toThrow("Запрещено")
  expect(await readdir(root)).toEqual([])
  await saveReport(root, { channel: "CL", markdown: "# CL / YD\n\nВаловая прибыль: −100 ₽" }, check)
})

test("failed close leaves no copy and a retry succeeds", async () => {
  const handle = await open(join(root, "fixture"), "w")
  const proto = Object.getPrototypeOf(handle)
  await handle.close()
  const close = proto.close
  const spy = spyOn(proto, "close").mockImplementationOnce(async function () {
    await close.call(this)
    throw new Error("Ошибка закрытия")
  })
  try {
    await expect(saveInFixture(report)).rejects.toThrow("Ошибка закрытия")
  } finally {
    spy.mockRestore()
  }
  expect(await readdir(join(root, "reports"))).toEqual([])
  await saveInFixture(report)
  expect(await readdir(join(root, "reports"))).toHaveLength(1)
})

test("untrusted names, links, code and HTML cannot add active content", async () => {
  const markdown = `# CL / WB

</article><script>bad()</script>

![бренд](https://example.org/pixel) [план](javascript:bad)

\`<img src=x>\` &#60;iframe&#62;

> [Валовая прибыль]: 123`
  const { path } = await saveInFixture({ channel: "CL", markdown })
  const html = await readFile(join(root, path), "utf8")
  expect(html).not.toMatch(/<img|<iframe|<script>|https:|javascript:/)
  expect(html).toContain("&lt;script&gt;bad()")
  expect(html).toContain("[Валовая прибыль]: 123")
})

test("a reports symlink cannot redirect a write", async () => {
  await symlink(root, join(root, "reports"))
  await expect(saveInFixture(report)).rejects.toThrow()
  expect(await readdir(root)).toEqual(["reports"])
})
