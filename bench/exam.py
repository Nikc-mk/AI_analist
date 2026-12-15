"""Blind, per-portfolio Analyst/Critic exam. Run from the project root."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import time

import rubric
import run


FORM = """
Экзамен: ровно один объект в JSON-массиве. Дополнительно к полям задания обязательны:
sku — номер товара предложения с минимальной ΔВП (при равенстве меньший SKU;
для затоваривания — товар с ростом запаса; для планового, сезонного, нормального и неполного случая null).
factors — объект с целыми рублями volume, price, cost, returns. Сначала по предложениям,
в JSON помести только плоскую сумму без вложенных объектов. В proof и test второй элемент
строго равен фильтру sku запроса (ноль при отсутствии фильтра), не номеру товара из ответа.
затем сумма. volume=(units1-units0)*маржа0, price=units1*Δцены, cost=-units1*Δсебестоимости,
returns=-возвраты*маржа0. При неполной неделе delta и factors строго null.
Для групп 1–30 доступен lab_detail(view="drivers"): изменившиеся предложения по одинаковой марже0,
dp=Δцены и dc=Δсебестоимости, worst_sku — товар с минимальной ΔВП предложения.
alternative — код проверенной альтернативы: cost, price, traffic, stock, net_loss, demand,
full_period, plan_gap, all_empty, returns. В evidence объясни результат проверки и ограничения.
proof и test — по одной числовой ссылке из СОБСТВЕННЫХ вызовов lab_detail для подтверждения
диагноза и проверки альтернативы соответственно: [view,фильтр_sku_или_0,индекс_строки_с_0,"поле",значение].
Используй итог без фильтров, кроме inventory/funnel по выбранному sku. При ссылке на период
выбери текущую неделю и проблемное предложение. Одним запросом можно подтвердить оба факта.
action_code — price_audit, cost_audit, replenish, card_audit, margin_audit, monitor,
returns_audit, plan_audit, reload, ads_audit, reduce_supply, promo_audit или reviews_audit.
Добавь owner (роль) и follow_up (срок и показатель повторной проверки).
Все числа только в структурированных полях, текст evidence, action, owner и follow_up без цифр.
Не копируй ссылки без самостоятельной проверки. Бюджет до пяти разных запросов на роль.
"""


def dump(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")


def keys():
    data = json.loads((run.PRIVATE/"answers.json").read_text())
    return data["seed"],data["answers"]|data["advanced"]


def gold_for(g,answers):
    return rubric.reference(g,answers.get(str(g),dict(cause="normal",problem=False,delta=0)))


async def scout():
    basic = run.basic_signals(await run.scout(),False)
    advanced = await run.scout(complex_cases=True)
    return basic+[r for r in advanced if r["gp1"]<r["gp0"] or r["worst_offer_delta"]<0
                  or r["capital1"]>r["capital0"] or r["ads1"]>r["ads0"]]


def offline(signals):
    seed,answers = keys()
    cases = {}
    for r in signals:
        g = r["g"]
        gold = gold_for(g,answers)
        delta = r["gp1"]-r["gp0"] if r["day_count"]==7 else None
        if delta!=gold["delta"] or rubric.bridge(g)!=gold["factors"]:
            raise ValueError(f"Мост ВП расходится с эталоном: {g}")
        for field in ("primary","counter"):
            view,col = gold[field].split(".")
            sku = gold["sku"] if view in ("inventory","funnel") else 0
            data = rubric.observations(g,view,sku)
            if not any(rubric.numeric(row.get(col)) and
                       rubric.verify([view,sku,i,col,row[col]],gold[field],gold,[(view,sku)])=="ok"
                       for i,row in enumerate(data)):
                raise ValueError(f"Нет доступного доказательства: {g} {field}")
        cases[g] = gold
    if len(cases)!=21 or {v["cause"] for v in cases.values()}!=set(rubric.RULES):
        raise ValueError("Scout не нашёл все контрольные ситуации")
    dump(run.PRIVATE/"exam-keys.json",dict(seed=seed,cases=cases))
    print(f"Проверка эталонов: seed={seed}, {len(cases)} ситуаций, 42 ссылки. Без LLM.")


def digest(answer):
    return hashlib.sha256(json.dumps(answer,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def preview(report):
    lines = ["# Учебные ответы для рецензирования", "08–14 июня против 01–07 июня 2026. Суммы в ₽."]
    for case in report["cases"]:
        for role in ("analyst","critic"):
            result = case[role]
            a = result["answer"]
            lines.extend([f"## {case['g']}:{role} — {a['cause']}",
                          f"'Справочник товар'[Товар_Но]: {a.get('sku')} · Δ [Прибыль валовая факт API, руб]: {a['delta']} · Проблема: {a['problem']}",
                          f"Вклады: `{a.get('factors')}`",a["evidence"],
                          f"Альтернатива: {a.get('alternative')}. Ссылки: `{a.get('proof')}`, `{a.get('test')}`.",
                          f"Действие: {a['action']}. Ответственный: {a.get('owner')}.",
                          f"Контроль: {a.get('follow_up')}"])
    return "\n\n".join(lines)


def review(path):
    report = json.loads(path.read_text())
    form = json.loads(path.with_suffix(".review.json").read_text())
    for case in report["cases"]:
        for role in ("analyst","critic"):
            result = case[role]
            row = form[f"{case['g']}:{role}"]
            if row["hash"]!=digest(result["answer"]):
                raise ValueError("Ответ изменился после формирования листа проверки")
            marks = [row["recommendation"],row["report"]]
            if not all(type(x) is int and 0<=x<=5 for x in marks):
                raise ValueError("Заполни обе оценки 0–5 для каждой роли")
            if (type(row["unsupported_claim"]) is not bool or not isinstance(row["comment"],str)
                    or not row["comment"].strip()):
                raise ValueError("Укажи заключение о недостоверных фактах и комментарий")
            grade = result["grade"]
            if row["unsupported_claim"]:
                grade["critical"].append("reviewer:unsupported_claim")
            grade.update(review_required=False,total=grade["auto"]+sum(marks),review=row)
            grade["eligible_for_release"] = (grade["complete"] and not grade["critical"]
                                              and grade["total"]>=85 and min(marks)>=3)
    summarize(report,True)
    dump(path.with_suffix(".graded.json"),report)


def summarize(report,reviewed=False):
    metric = "total" if reviewed else "auto"
    report["summary"] = {}
    for role in ("analyst","critic"):
        grades = [case[role]["grade"] for case in report["cases"]]
        result = dict(mean=round(sum(x[metric] for x in grades)/len(grades),2),
                      maximum=100 if reviewed else 90,
                      critical_cases=[x["g"] for x in grades if x["critical"]],
                      accepted=sum(x["eligible_for_release"] for x in grades))
        report["summary"][role] = result
        print(role,result)
    report["resources"] = {k:round(sum(s[k] for s in report["metrics"]),2)
                           for k in ("calls","tokens","seconds","errors")}


def examine(signals,args,variant):
    path = run.PRIVATE/f"exam-{variant}-{time.time_ns()}.json"
    report = dict(variant=variant,model=args.model,metrics=[],cases=[],complete=False)
    log = report["metrics"]
    form = {}
    try:
        priority = run.ask("manager","Расставь все портфели g по приоритету. Верни только массив номеров g. "
                           "ads — расходы, capital — стоимость запасов. "+json.dumps(signals,ensure_ascii=False),
                           args.model,log,variant!="baseline")
        indexed = {r["g"]:r for r in signals}
        if sorted(priority)!=sorted(indexed):
            raise ValueError("Неполная очередь")
        for g in priority:
            signal = indexed[g]
            prompt = (run.ADVANCED if g>30 else run.CONTRACT)+FORM+json.dumps(signal,ensure_ascii=False)
            case = dict(g=g,signal=signal)
            report["cases"].append(case)
            if variant=="python":
                case["helper"] = rubric.bridge(g)
                prompt += "\nРасчёт Python по предложениям: "+json.dumps(case["helper"])
            for role in ("analyst","critic"):
                try:
                    result = run.ask(role,prompt,args.model,log,variant!="baseline")
                    run.validate(result,[g])
                    case[role] = dict(answer=result[0],trace=log[-1]["trace"])
                except (ValueError,TypeError,KeyError,RuntimeError) as error:
                    if isinstance(error,RuntimeError) and not str(error).startswith("Нарушен контракт JSON"):
                        raise
                    case[role] = dict(answer=dict(g=g,cause="invalid",problem=None,delta=None,
                                      evidence="Нарушен формат ответа",action="Нет рекомендации"),
                                      trace=log[-1]["trace"],format_error=str(error)[:400])
                    result = [case[role]["answer"]]
                prompt += "\nОтвет аналитика: "+json.dumps(result,ensure_ascii=False)
                dump(path,report)
        # No expected answers in prompts, MCP or helper.
        report["seed"],answers = keys()
        for case in report["cases"]:
            g = case["g"]
            case["reference"] = gold_for(g,answers)
            for role in ("analyst","critic"):
                result = case[role]
                result["grade"] = rubric.grade(result["answer"],case["reference"],result["trace"])
                if "format_error" in result:
                    result["grade"].update(auto=0,points=dict.fromkeys(result["grade"]["points"],0),
                                           critical=["invalid_format"],complete=False)
                form[f"{g}:{role}"] = dict(hash=digest(result["answer"]),recommendation=None,
                                          report=None,unsupported_claim=None,comment="")
        summarize(report)
        dump(path.with_suffix(".review.json"),form)
        path.with_suffix(".md").write_text(preview(report),encoding="utf-8")
        report["complete"] = True
    except Exception as exc:
        report["error"] = str(exc)[:500]
        raise
    finally:
        dump(path,report)
        print(path)


def main():
    cli = argparse.ArgumentParser()
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline",action="store_true")
    mode.add_argument("--review",type=Path)
    mode.add_argument("--variant",choices=["baseline","skills","python","all"])
    cli.add_argument("--model",default=run.DEFAULT_MODEL)
    cli.add_argument("--group",type=int)
    args = cli.parse_args()
    if args.review:
        return review(args.review)
    signals = asyncio.run(scout())
    if args.offline:
        return offline(signals)
    if args.group is not None:
        signals = [s for s in signals if s["g"]==args.group]
        if not signals:
            cli.error("Группа не входит в текущую выборку Scout")
    elif len(signals)!=21:
        cli.error("Не все 21 ситуации попали в выборку. Проверь --offline")
    for v in (("baseline","skills","python") if args.variant=="all" else [args.variant]):
        try:
            examine(signals,args,v)
        except RuntimeError as exc:
            raise SystemExit(f"Экзамен прерван: {exc}") from None


if __name__=="__main__":
    main()
