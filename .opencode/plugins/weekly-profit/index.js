import { Plugin } from "@opencode/plugin"
import { resolve } from "node:path"
import { weeklyProfit } from "./bridge.js"

export default Plugin.define({
  id: "weekly-profit",
  async setup(ctx) {
    const root = resolve(import.meta.dir, "../../..")
    if (ctx.location.directory !== root) return

    await ctx.tool.transform(editor => {
      const source = editor.get("ssas_execute_query")
      editor.add({
        name: "weekly_profit",
        description: "Build: предварительная сверка ВП одного кабинета CL / YD / DBS через SSAS и Python P1. Вклады в рост ВП и изменение маржи: группы товаров offers.presence и профили macro.profiles. end_date — последний день второй из двух соседних недель. inspect_macros — до трёх кодов для раскрытия внутри полного расчёта. При BLOCKED остановись.",
        options: { codemode: false },
        input: {
          type: "object",
          required: ["channel", "market", "scheme", "cabinet", "end_date"],
          // OpenCode 2.5 strips unknown filters before execute when this is
          // boolean false. Reject them instead of silently widening the scope.
          additionalProperties: { not: {} },
          properties: {
            channel: { type: "string", enum: ["CL"] },
            market: { type: "string", enum: ["YD"] },
            scheme: { type: "string", enum: ["DBS"] },
            cabinet: { type: "string", minLength: 1, maxLength: 150 },
            end_date: { type: "string", pattern: "^[0-9]{4}-[0-9]{2}-[0-9]{2}$" },
            inspect_macros: {
              type: "array", maxItems: 3, uniqueItems: true,
              items: { type: "string", minLength: 1, maxLength: 150 },
            },
          },
        },
        async execute(input, context) {
          const authorize = (action, resources = ["*"]) => ctx.permission.assert({
            sessionID: context.sessionID, agent: context.agent,
            source: { type: "tool", messageID: context.messageID, id: context.id },
            action, resources,
          })
          const result = await weeklyProfit(root, input, context, source, authorize)
          return { content: JSON.stringify(result) }
        },
      })
    })
  },
})
