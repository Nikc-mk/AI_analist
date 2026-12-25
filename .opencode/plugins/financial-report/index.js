import { Plugin } from "@opencode/plugin"
import { resolve } from "node:path"
import { saveReport } from "./report.js"

export default Plugin.define({
  id: "financial-report",
  async setup(ctx) {
    const root = resolve(import.meta.dir, "../../..")
    if (ctx.location.directory !== root) return

    await ctx.tool.transform(editor => {
      editor.add({
        name: "save_report",
        description: "Сохранить итоговый управленческий отчёт одного канала в HTML. Передай Markdown из ответа, в первой строке — тема с каналом. Пиши «валовая прибыль» и «выполнение плана» полностью, включая таблицы. Верни ссылку пользователю.",
        options: { codemode: false },
        input: {
          type: "object",
          properties: {
            channel: { type: "string", enum: ["CL", "ЕКОМ"] },
            markdown: { type: "string", minLength: 1, maxLength: 100000 },
          },
          required: ["channel", "markdown"],
          additionalProperties: false,
        },
        async execute(input, context) {
          if (!["build", "manager"].includes(context.agent)) throw new Error("Экспорт доступен в Build и manager")
          const authorize = path => ctx.permission.assert({
            sessionID: context.sessionID,
            agent: context.agent,
            source: { type: "tool", messageID: context.messageID, id: context.id },
            action: "save_report",
            resources: [path],
          })
          const { path, download } = await saveReport(root, input, authorize)
          return { content: `[Открыть HTML](${path})\nДля скачивания в браузере OpenCode замени путь после адреса сервера на:\n${download}` }
        },
      })
    })
  },
})
