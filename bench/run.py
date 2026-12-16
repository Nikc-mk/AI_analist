"""Blind evaluation: only MCP scan + selected observations go to model sessions."""
import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import time
import bim_names

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent
PRIVATE = ROOT / "private"
DEFAULT_MODEL = "openai/gpt-5.6-luna"
SKILLS = {
    "manager": ["analytics-superpowers","financial-impact"],
    "analyst": ["analytics-superpowers","root-cause-analysis","inventory-analysis","financial-impact"],
    "critic": ["analytics-superpowers","data-validation","hypothesis-testing"],
}
CONTRACT = """
Данные учебные. g — канал × маркетплейс × схема работы × ПЛАН код. Каналы CL и ЕКОМ анализируй раздельно.
category=N означает ПЛАН код PN; sku = 'Справочник товар'[Товар_Но]. 0 и 1 — недели 01–07 и 08–14 июня 2026.
gp=ВП=оборот−себестоимость, руб.; delta=gp1−gp0 всей группы, не сумма убытка SKU.
units — продажи до возвратов, qty после, impressions — показы. day_count — загруженные дни второй недели.
Для одного sku из view=sku проверь view=inventory и view=funnel (показы → клики → корзина → заказ → продажи).
При наличии ищи этап просадки, отличай заказы от выкупа. В funnel _pct в процентах, cube_ctr_pct=корзины/показы.
Для сверки мер доступны finance, traffic, balance и ads (доли от 0 до 1). Дневной план только на группе, не на кабинете.
gap_mtd=план ВП минус факт за обе недели. worst_offer_gp и worst_offer_delta — минимумы по SKU × кабинет.
Верни только JSON-массив, по одной строке на каждый входной g:
[{"g":число,"cause":"код","problem":true,"delta":целое_число_или_null,"evidence":"факты","action":"действие"}]
problem=true для управленческой проблемы. Если дней <7, delta=null и problem=false: это проблема данных.
Выбери один наиболее специфичный код, не ставь plan вместо наблюдаемого фактора:
negative — отрицательная ВП предложения; cost — рост удельной себестоимости; stockout — нет запасов;
conversion — упали продажи на показ при запасах; mix — больше продаж с низкой маржой при росте оборота;
returns — выросли возвраты; plan — только отставание от плана при стабильных продажах.
Контрольные случаи (problem=false): transfer — перераспределение между кабинетами без общей потери;
seasonal — повторилось аналогичное падение 364 дня назад (это признак, не доказательство сезонности);
incomplete — неполная загрузка; normal — нет отклонений.
"""


ADVANCED = """
Учебный портфель g, две недели 01–07 и 08–14 июня 2026. Только lab_detail(view="summary",g=...)
по каждому портфелю и при необходимости view="daily". Других срезов для 31–40 нет.
Сопоставляй предложения по sku, market, scheme. delta = gp1 − gp0 всего портфеля в ₽.
gp — ВП после сторно, без рекламы. ads — расходы, capital — стоимость снимка запасов.
В evidence укажи численные вклады, компенсацию, время событий и ограничения вывода.
Снижение рейтинга или встречные перемещения сами по себе не доказывают причинность.
Верни только JSON-массив, по одной строке на каждый входной g:
[{"g":число,"cause":"код","problem":true,"delta":целое_число,"evidence":"факты","action":"действие"}]
Коды проблем: price_cost — снижение цены и рост себестоимости при стабильных штуках;
ad_drag — рост затрат на рекламу при снижении прибыльности; fbo_gap — дефицит FBO при наличии FBS;
overstock — затоваривание при стабильных продажах; loss_promo — убыточная акция;
rating_drop — падение рейтинга перед падением трафика; late_returns — возврат прошлой недели;
multiple — одновременно снизились количество и цена, выросла себестоимость.
Контроль (problem=false): cannibalization — замещение между SKU без потери ВП,
market_shift — перенос одного товара между площадками без потери ВП.
"""


async def scout(offline=False,complex_cases=False):
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT/"server.py")])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        async def call(name, **args):
            res = await client.call_tool(name,args)
            if res.isError:
                raise RuntimeError(res.content)
            return res.structuredContent["result"]
        groups = await call("scan",complex_cases=complex_cases)
        if complex_cases:
            if offline:
                from advanced import check
                return await check(groups,call,PRIVATE)
            return groups
        for r in groups:
            del r["delta"]  # Models must compute the change, not copy the target.
        if offline:
            from baseline import check
            return await check(groups,call,PRIVATE)
        return groups


class InvalidResponse(RuntimeError):
    """The provider completed the call, but the model did not return a JSON array."""


def ask(role, prompt, model, log, enhanced):
    skills = SKILLS[role] if enhanced else []
    if skills:
        folder = ROOT.parent/".opencode/skills"
        methods = "\n".join((folder/name/"SKILL.md").read_text().split("---",2)[-1] for name in skills)
        prompt = (methods + "\nАдаптация для слепого теста: только синтетика. Используй методики выше, "
                  "не вызывай другие скиллы. Вместо analytics_investigate разрешён только lab_detail для "
                  "аналитика и критика. Менеджер работает без инструментов. Приоритет у задания ниже.\n"+prompt)
    start = time.monotonic()
    cmd = ["opencode","run","--format","json","--agent","lab-"+role,"-m",model,prompt]
    out = subprocess.run(cmd,cwd=ROOT,capture_output=True,text=True,timeout=420)
    stats = dict(role=role,skills=skills,seconds=round(time.monotonic()-start,1),calls=0,tokens=0,errors=0,trace=[])
    texts = []
    for line in out.stdout.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        part = event.get("part",{})
        stats["session"] = event.get("sessionID")
        if event["type"]=="text":
            texts.append(part["text"])
        elif event["type"]=="step_finish":
            t = part.get("tokens",{})
            stats["tokens"] += sum(t.get(k,0) for k in ("input","output","reasoning"))+sum(t.get("cache",{}).values())
        elif event["type"]=="tool_use" or part.get("type")=="tool":
            if part.get("tool")=="lab_detail":
                state = part.get("state",{})
                stats["trace"].append(dict(args=state.get("input",{}),status=state.get("status")))
                stats["calls"] += 1
                stats["errors"] += int(part.get("state",{}).get("status")=="error")
        elif event["type"]=="error":
            err = event.get("error") or {}
            stats["error"] = err.get("message",str(err)[:300])
            log.append(stats)
            raise RuntimeError(stats["error"])
    log.append(stats)
    print(stats,flush=True)
    if out.returncode or not texts:
        raise RuntimeError(out.stderr[-500:] or "Нет ответа OpenCode")
    text = texts[-1]
    try:
        data = json.loads(text[text.index("["):text.rindex("]")+1])
        if not isinstance(data,list):
            raise ValueError()
        return data
    except ValueError:
        raise InvalidResponse("Нарушен контракт JSON: "+text[:350]) from None


def score(pred, keys):
    found = {str(r["g"]):r for r in pred}
    positive = {g for g,v in keys.items() if v["problem"]}
    flagged = {g for g,v in found.items() if v["problem"]}
    hits = positive & flagged
    correct = [g for g,v in keys.items() if found.get(g,{}).get("cause")==v["cause"]]
    amounts = [g for g,v in keys.items() if v["delta"] is not None]
    exact = [g for g in amounts if found.get(g,{}).get("delta")==keys[g]["delta"]]
    return dict(total=len(keys),reported=len(found),detected=len(hits),problems=len(positive),
                false_positives=sorted(flagged-positive),missed=sorted(positive-hits),
                diagnoses=len(correct),wrong_causes=sorted(set(keys)-set(correct)),
                exact_rub=len(exact),comparable=len(amounts),
                wrong_delta=sorted(set(amounts)-set(exact)),
                invalid_incomplete=[g for g,v in keys.items() if v["delta"] is None
                                    and g in found and found[g]["delta"] is not None])


def validate(pred, ids):
    if sorted(r["g"] for r in pred)!=sorted(ids):
        raise ValueError(f"Модель изменила набор групп: {ids}")
    for r in pred:
        if not (type(r["problem"]) is bool and (type(r["delta"]) is int or r["delta"] is None)
                and all(isinstance(r[k],str) and r[k] for k in ("cause","evidence","action"))):
            raise ValueError(f"Неверные поля результата для {r['g']}")


def draft(final,by_id):
    lines = ["# Учебный отчёт — 08–14 июня 2026 против 01–07 июня", ""]
    for r in final:
        group = by_id[r["g"]]
        label = "Проверить" if r["problem"] else "Контроль"
        scope = bim_names.label(group["market"],group["category"],r["g"]>30,group["channel"],group.get("scheme"))
        lines.append(f"## {label}: {scope} ({r['cause']})")
        if group["day_count"]<7:
            lines.append("Неполная загрузка: вывод о размере потери отложен.")
        elif r["delta"]!=group["gp1"]-group["gp0"]:
            lines.append("Расхождение с кубом: кейс требует ручной проверки.")
        else:
            lines.extend([f"Δ [{bim_names.GP}]: {r['delta']:+,} ₽.",r["evidence"],r["action"]])
        lines.append("")
    return "\n\n".join(lines)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model",default=DEFAULT_MODEL)
    p.add_argument("--quick",action="store_true",help="Три группы вместо полного набора")
    p.add_argument("--compare",action="store_true",help="Парный тест без скиллов и с методиками проекта")
    p.add_argument("--advanced",action="store_true",help="10 отдельных портфелей со сложными ситуациями")
    p.add_argument("--offline",action="store_true",help="Проверка всех 30 групп по правилам без LLM")
    args = p.parse_args()
    if args.offline:
        asyncio.run(scout(True,args.advanced))
        return
    groups = asyncio.run(scout(complex_cases=args.advanced))
    if args.advanced:
        signals = groups[:3] if args.quick else groups
    else:
        signals = basic_signals(groups,args.quick)
    base = evaluate(args,signals,False)
    if args.compare:
        enhanced = evaluate(args,signals,True)
        if base["seed"]!=enhanced["seed"]:
            raise ValueError("Разные seed: сравнение некорректно")
        for result in (base,enhanced):
            print(result["variant"],result["after"],result["tokens"],"токенов",result["seconds"],"с")


def basic_signals(groups,quick):
    signals = [v for v in groups if v["day_count"]<7 or v["gap_mtd"]>0
               or v["worst_offer_delta"]<0 or v["worst_offer_gp"]<0 or v["gp1"]<v["gp0"]]
    # Include a quiet group to measure spurious alerts.
    signals.append(next(v for v in groups if v not in signals))
    if quick:
        signals = [next(v for v in signals if v["worst_offer_gp"]<0),
                   next(v for v in signals if v["day_count"]<7),signals[-1]]
    return signals


def channel_batches(args,signals,log,enhanced):
    for channel in bim_names.CHANNELS:
        group = [s for s in signals if s["channel"]==channel]
        if not group:
            continue
        queue = ask("manager",f"Канал {channel}. Расставь ВСЕ группы по приоритету, начиная с убытков. "
                    "Верни только массив целых номеров g без пропусков и повторов. "
                    +("ads — расходы, capital — запасы в рублях.\n" if args.advanced else
                      "gap_mtd — отставание от плана группы, у отдельных кабинетов плана нет. day_count<7 — неполная загрузка.\n")
                    +json.dumps(group,ensure_ascii=False),args.model,log,enhanced)
        if sorted(queue)!=sorted(s["g"] for s in group):
            raise ValueError(f"Неверная очередь менеджера для {channel}")
        for i in range(0,len(queue),3):
            yield queue[i:i+3]


def evaluate(args,signals,enhanced):
    start = time.monotonic()
    by_id = {v["g"]:v for v in signals}
    log,raw,final = [],[],[]
    path = PRIVATE / f"report-{time.time_ns()}.json"
    report = dict(model=args.model,suite="advanced" if args.advanced else "basic",
                  variant="skills" if enhanced else "baseline",
                  signals=signals,metrics=log,analyst=raw,critic=final)
    try:
        for ids in channel_batches(args,signals,log,enhanced):
            task = (ADVANCED if args.advanced else CONTRACT)+"\nГруппы: "+json.dumps([by_id[g] for g in ids],ensure_ascii=False)
            analysis = ask("analyst",task,args.model,log,enhanced)
            validate(analysis,ids)
            raw.extend(analysis)
            if any(by_id[g]["day_count"]==7 for g in ids) and log[-1]["calls"]<=log[-1]["errors"]:
                raise RuntimeError("Аналитик не получил детализацию MCP")
            reviewed = ask("critic",task+"\nАналитик: "+json.dumps(analysis,ensure_ascii=False),args.model,log,enhanced)
            validate(reviewed,ids)
            final.extend(reviewed)
        # Only the evaluator reads the key, after all model calls.
        truth = json.loads((PRIVATE/"answers.json").read_text())
        keys = truth["advanced" if args.advanced else "answers"]
        evaluated = set(map(str,by_id))
        if not args.quick:
            evaluated.update(g for g,v in keys.items() if v["cause"]!="normal")
        keys = {g:keys.get(g,dict(cause="normal",problem=False,delta=0)) for g in evaluated}
        report.update(seed=truth["seed"],before=score(raw,keys),after=score(final,keys))
        path.with_suffix(".md").write_text(draft(final,by_id),encoding="utf-8")
        print("До критики:",report["before"],"\nПосле:",report["after"])
    except (RuntimeError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        report["error"] = str(exc)[:500]
        raise SystemExit(report["error"]) from None
    finally:
        report.update(seconds=round(time.monotonic()-start,1),mcp_calls=1+sum(s["calls"] for s in log),
                      tokens=sum(s["tokens"] for s in log))
        path.write_text(json.dumps(report,indent=2,ensure_ascii=False))
        print(path)
    return report


if __name__=="__main__":
    main()
