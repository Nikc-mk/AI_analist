import { Plugin } from "@opencode/plugin"
import { resolve } from "node:path"
import { weeklyMarket, weeklyMarketItems, weeklyProfit } from "./bridge.js"

export default Plugin.define({
  id: "weekly-profit",
  async setup(ctx) {
    const root = resolve(import.meta.dir, "../../..")
    if (ctx.location.directory !== root) return

    await ctx.tool.transform(editor => {
      const source = editor.get("ssas_execute_query")
      const execute = run => async (input, context) => {
        const authorize = (action, resources = ["*"]) => ctx.permission.assert({
          sessionID: context.sessionID, agent: context.agent,
          source: { type: "tool", messageID: context.messageID, id: context.id },
          action, resources,
        })
        const result = await run(root, input, context, source, authorize)
        return { content: JSON.stringify(result) }
      }
      const marketFields = {
        channel: { type: "string", enum: ["CL", "ЕКОМ"] },
        market: { type: "string", enum: ["OZON", "WB", "YD"] },
        end_date: { type: "string", pattern: "^[0-9]{4}-[0-9]{2}-[0-9]{2}$" },
        output_mode: {
          type: "string", enum: ["percent_only", "full"],
          description: "По умолчанию full: суммы и МАКРО в формате «Название (код)». Для внешней сверки явно укажи percent_only без сумм и названий. Товары — только Товар_Но.",
        },
      }
      const itemOffset = {
        type: "integer", minimum: 0, maximum: 9999,
        description: "Для отдельной сверки следующей страницы — item_profiles.next_offset. Каждый запуск получает факт заново.",
      }
      editor.add({
        name: "weekly_market",
        description: "Build: начни недельный обзор одной пары канал × маркетплейс здесь. Все допустимые схемы факта. Кабинеты без названия и B2B исключены. end_date — последний день второй недели. Шесть показателей площадки и все МАКРО по обороту и валовой прибыли факт API в одном запросе SSAS. Перед выбором направлений проверь seasonality: переход год назад, год к году и высоту базы. Пиши «валовая прибыль» полностью. Выкупаемость по неделям не оценивай: доставка может перейти на следующую неделю. PRELIMINARY — сверка, при BLOCKED остановись. Не снимай заданные фильтры ради вызова.",
        options: { codemode: false },
        input: {
          type: "object",
          required: ["channel", "market", "end_date"],
          additionalProperties: { not: {} },
          properties: marketFields,
        },
        execute: execute(weeklyMarket),
      })
      editor.add({
        name: "weekly_market_items",
        description: "Build: после weekly_market сам выбери от одного до трёх МАКРО для проверки по Товар_Но. Сохрани канал, площадку, дату и режим. Один новый запрос SSAS заново сверяет площадку и все МАКРО с историей, товары выбранных категорий за две недели по всем схемам факта. Используй только его цифры. Сопоставь потери валовой прибыли, компенсации и вклады в разрыв темпов площадки. При BLOCKED остановись.",
        options: { codemode: false },
        input: {
          type: "object",
          required: ["channel", "market", "end_date", "inspect_macros"],
          additionalProperties: { not: {} },
          properties: {
            ...marketFields,
            inspect_macros: {
              type: "array", minItems: 1, maxItems: 3, uniqueItems: true,
              items: { type: "string", minLength: 1, maxLength: 150 },
              description: "Точные непустые коды из macro.profiles для детализации, не фильтр площадки.",
            },
            inspect_items: {
              type: "array", minItems: 1, maxItems: 3, uniqueItems: true,
              items: { type: "string", minLength: 1, maxLength: 150 },
              description: "Для проверки гипотезы по схемам: точные key из профилей товаров выбранных МАКРО. Только при нулевом смещении. Продажи и воронка товара сверяются независимо, итог площадки не фильтруется.",
            },
            item_offset: itemOffset,
          },
        },
        execute: execute(weeklyMarketItems),
      })
      editor.add({
        name: "weekly_profit",
        description: "Build: сверка валовой прибыли одного кабинета CL / YD / DBS через SSAS и P1. Пиши «валовая прибыль» полностью. end_date — конец второй из двух соседних недель. Для приёмки без сумм обязательно output_mode=percent_only. inspect_macros и inspect_items раскрывают профили внутри полного расчёта. PRELIMINARY — предварительная сверка завершена, профили показаны постранично (item_profiles.page_note). Сам оцени достаточность фактов и обоснуй приоритеты. При BLOCKED остановись.",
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
            cabinet: { type: "string", minLength: 1, maxLength: 150, description: "Точное название. B2B в начале или конце исключены." },
            end_date: { type: "string", pattern: "^[0-9]{4}-[0-9]{2}-[0-9]{2}$" },
            output_mode: {
              type: "string", enum: ["full", "percent_only"],
              description: "percent_only исключает денежные суммы из ответа. Без параметра — full с суммами.",
            },
            inspect_macros: {
              type: "array", maxItems: 3, uniqueItems: true,
              items: { type: "string", minLength: 1, maxLength: 150 },
            },
            inspect_items: {
              type: "array", maxItems: 8, uniqueItems: true,
              description: "Точные Товар_Но для показа, не фильтр.",
              items: { type: "string", minLength: 1, maxLength: 150 },
            },
            item_offset: itemOffset,
          },
        },
        execute: execute(weeklyProfit),
      })
    })
  },
})
