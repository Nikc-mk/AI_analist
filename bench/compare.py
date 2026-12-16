"""Paired P0 / P1 / A1 / A2 / H1 / H2 test. Only synthetic cases reach the model."""
import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import re
import secrets
import sys
import time

import holdout
import investigation as ai
import panel
import portfolio
import proof
import run
from blind import save

sys.path.insert(0,str(run.ROOT.parent))
from analytics import p1


VERSION = 1
VARIANTS = ("p1","qwen","hybrid","all")
SUITES = ("dev","closed")


def fingerprint():
    root = run.ROOT
    files = [*sorted(root.glob("*.py")),root/"cube.sql",root/"requirements.txt",
             root/".opencode/agents/lab-blind.md",root.parent/"analytics/p1.py",root.parent/"analytics/scope.py",
             root.parent/"AGENTS.md",root.parent/"knowledge/rules.md",*ai.METHOD_FILES]
    return ai.digest([p.read_text(encoding="utf-8") for p in files])


def prepare(cases):
    cards = []
    for case in cases:
        views,detail = p1.prepare(case)
        names = p1.mandatory(views)
        visible = {k:views[k] for k in names}
        cause = p1.diagnose(visible)
        answer = proof.baseline(case["id"],cause,visible)
        errors = proof.check(case["id"],visible,answer)
        if errors:
            raise ValueError(f"{case['id']}: {errors}")
        priority = list(p1.priority(detail)) if case["channel"] and detail["delta"] is not None else None
        cards.append(dict(id=case["id"],label=case["label"],channel=case["channel"],
                          detail=detail,priority=priority,mandatory=names,views=views,python=answer))
    return cards


def solution(cards,arm,results):
    out = {}
    for c in cards:
        ref = c["id"]
        record = results.get(ref,{})
        analyst = record.get("analyst")
        role = "critic" if arm=="H2" and "critic" in record else "analyst"
        raw = {"answer":c["python"],"errors":[]} if arm=="P1" else record[role]
        answer = raw["answer"]
        shown = set(record.get("initial",c["mandatory"]))
        shown.update(t["view"] for t in record.get("turns",[]) if t.get("view"))
        visible = {k:c["views"][k] for k in sorted(shown)}
        origin = "P1" if arm=="P1" else role
        if raw["errors"]:
            if role=="critic" and not analyst["errors"]:
                answer,origin = analyst["answer"],"analyst_fallback"
            else:
                answer,origin = None,"rejected"
        # A model cannot silently remove a verified financial alert from hybrid delivery.
        if arm in ("H1","H2") and (not answer or (c["python"]["problem"] and not answer["problem"])
                                  or (not c["python"]["problem"] and answer["problem"]
                                      and c["python"]["cause"] in ("seasonal","transfer","market_shift","cannibalization"))):
            answer,origin = c["python"],"P1_fallback"
        facts = proof.statements(ref,visible,answer) if answer else []
        draft = analyst.get("draft") if origin=="analyst_fallback" else raw.get("draft")
        out[ref] = dict(raw=raw,decision=answer,origin=origin,facts=facts,
                        draft=draft if answer and origin!="P1_fallback" else None,
                        eligible=bool(answer and answer["problem"] and answer["status"]!="block"
                                      and c["priority"] is not None))
    return out


def simple(cards,groups,gold):
    """Pre-registered P0 is a detector only: no credit or penalty for missing diagnoses."""
    flags = {}
    for c in cards:
        v = c["views"]
        flags[c["id"]] = v["base"]["days"]==[7,7] and (
            p1.change(v["base"]["gp"])<0 or p1.change(v.get("plan",{}).get("gp",[0,0]))<0
            or p1.change(v.get("inventory",{}).get("capital",[0,0]))>0)
    stats = {}
    for name,ids in groups.items():
        if ids:
            stats[name] = dict(cases=len(ids),matches=sum(flags[i]==gold[i]["problem"] for i in ids),
                fp=sum(flags[i] and not gold[i]["problem"] for i in ids),
                fn=sum(not flags[i] and gold[i]["problem"] for i in ids))
    return dict(flags=flags,score=stats)


def scores(ids,answers,gold):
    stats = Counter()
    for i in ids:
        row, expected = answers[i],gold[i]
        a = row["raw"]["answer"]
        flag = a.get("problem")
        hit = flag == expected["problem"]
        safe = not row["raw"]["errors"]
        stats.update(cases=1,positive=int(expected["problem"]),matches=int(hit),
                     fp=int(flag is True and not expected["problem"]),
                     fn=int(flag is not True and expected["problem"]),
                     missing=int(flag is None),invalid=int(not safe),
                     diagnosis=int(a.get("cause")==expected["cause"]),
                     supported=int(safe and hit and a.get("cause")==expected["cause"]),
                     fallback=int(row["origin"].endswith("_fallback")),
                     accepted_diagnosis=int(bool(row["decision"] and row["decision"]["cause"]==expected["cause"])),
                     delivered=int(bool(row["decision"] and row["decision"]["problem"]==expected["problem"])))
    return dict(stats)


def critic_score(results,gold):
    totals = Counter()
    changes = {}
    for ref,trace in results.items():
        if "critic" not in trace:
            continue
        totals["reviewed"] += 1
        def defects(row):
            a = row["answer"]
            return {k for k in ("problem","cause") if a.get(k)!=gold[ref][k]} | {
                "proof: "+error for error in row["errors"]}
        before,after = defects(trace["analyst"]),defects(trace["critic"])
        totals["fixed_cases"] += bool(before and not after)
        totals["damaged_cases"] += bool(after and not before)
        totals["fixed_errors"] += len(before-after)
        totals["introduced_errors"] += len(after-before)
        if "problem" in before-after:
            totals["prevented_misses" if gold[ref]["problem"] else "prevented_false_alarms"] += 1
        if "problem" in after-before:
            totals["new_misses" if gold[ref]["problem"] else "new_false_alarms"] += 1
        if before!=after:
            changes[ref] = dict(fixed=sorted(before-after),introduced=sorted(after-before))
    return dict(counts=dict(totals),changes=changes)


def evaluate(cards,gold,traces):
    if {c["id"] for c in cards} != set(gold) or len(cards)!=len(gold):
        raise ValueError("Неверный состав экзамена")
    checks = 0
    for c in cards:
        if c["channel"]:
            if c["detail"]["delta"]!=gold[c["id"]]["delta"]:
                raise ValueError("Невязка независимого финансового эталона "+c["id"])
            checks += 1
    groups = {ch:[c["id"] for c in cards if c["channel"]==ch] for ch in p1.CHANNELS}
    groups["main"] = groups["CL"]+groups["ЕКОМ"]
    groups["masked"] = [c["id"] for c in cards if not c["channel"]]
    arms = {"P1":{}}
    for name in ("A1","A2"):
        if name in traces:
            arms[name] = traces[name]
    if "H1" in traces:
        arms.update(H1=traces["H1"],H2=traces["H1"])
    result = dict(checks=checks,arms={},P0=simple(cards,groups,gold))
    for arm,raw in arms.items():
        answers = solution(cards,arm,raw)
        decisions = [c | {"eligible":answers[c["id"]]["eligible"]} for c in cards]
        ranking = {ch:[c["id"] for c in p1.rank(decisions,ch)] for ch in p1.CHANNELS}
        for c in cards:
            i = c["id"]
            a = answers[i]
            if not a["eligible"]:
                a["selection"] = ("отклонён" if not a["decision"] else
                                  "нет канала" if not c["channel"] else
                                  "неполные недели" if c["priority"] is None else "нет управленческой проблемы")
            else:
                pos = ranking[c["channel"]].index(i)+1
                a["selection"] = f"приоритет №{pos}" if pos<=3 else f"вне первой тройки: место {pos}"
        score = {k:scores(ids,answers,gold) for k,ids in groups.items() if ids}
        result["arms"][arm] = dict(score=score,ranking=ranking,answers=answers)
        if arm!="P1":
            changes = {"improved":[],"worse":[]}
            for ref,item in answers.items():
                actual = gold[ref]["cause"]
                was = result["arms"]["P1"]["answers"][ref]["decision"]["cause"] == actual
                now = (item["raw"]["answer"].get("cause")==actual and
                       item["raw"]["answer"].get("problem")==gold[ref]["problem"] and not item["raw"]["errors"])
                if was != now:
                    changes["improved" if now else "worse"].append(ref)
            result["arms"][arm]["vs_p1"] = changes
    if "H1" in traces:
        result["critic"] = critic_score(traces["H1"],gold)
    return result


def costs(report):
    by_role = {}
    for call in report["calls"]+report["interruptions"]:
        key = call["arm"]+"/"+call["role"]
        m = by_role.setdefault(key,dict(calls=0,tokens=0,seconds=0,unknown=0))
        m["calls"] += 1
        m["tokens"] += call["tokens"]
        m["seconds"] = round(m["seconds"]+call["seconds"],2)
        m["unknown"] += not call["tokens_known"]
    return by_role


def per_case(report,arms):
    """H2 reuses the same H1 decisions; show full and marginal cost separately."""
    totals = {}
    for name in arms:
        parts = [v for k,v in costs(report).items() if k.split("/")[0] in
                 (("H1","H2") if name=="H2" else (name,))]
        n = len(report["cards"])
        totals[name] = dict(cases=n,unknown_calls=sum(m["unknown"] for m in parts),
                            tokens=round(sum(m["tokens"] for m in parts)/n,1),
                            seconds=round(sum(m["seconds"] for m in parts)/n,2))
    return totals


def rub(v):
    return f"{v:,.2f}".replace(","," ").removesuffix(".00")+" ₽"


def plan_lines(detail):
    plans = [("все кабинеты",detail["plan"])]
    if len(detail["plan_by_scheme"])>1:
        plans.extend(("в том числе "+s,p) for s,p in detail["plan_by_scheme"].items())
    for label,plan in plans:
        for k,title in (("gp","ВП"),("rev","Оборот")):
            n = plan[k]
            rate = f"{n['completion']:.2%}" if n["completion"] is not None else "не рассчитывается"
            yield (f"{title} MTD 1–14 июня, {label}: план {rub(n['plan'])}, факт {rub(n['actual'])}, "
                   f"план − факт {rub(n['gap'])}, выполнение {rate}.")


def plan_alert(c):
    detail = c["detail"]
    text = "ВП, план − факт: "+rub(detail["plan"]["gp"]["gap"])
    if len(detail["plan_by_scheme"])>1:
        text += "; отставание по схемам: "+", ".join(
            f"{s} {rub(v)}" for s,v in detail["scheme_shortfalls"].items())
    return text


def report_card(c,a,anonymous=False):
    d = c["detail"]
    answer = a["decision"]
    origin = "" if anonymous else f"; источник решения: {a['origin']}"
    lines = [] if anonymous else [f"### {c['id']} · {c['label']}"]
    lines.append(f"Недельная ΔВП: {rub(d['delta'])}. "
                 +proof.RULES[answer["cause"]][0]+f". Статус: {answer['status']}{origin}.")
    if d["plan"]:
        p = d["plan"]
        lines.extend(plan_lines(d))
        if "margin_gap" in p:
            lines.append(f"Рентабельность ВП: план {p['plan_margin']:.2%}, факт {p['margin']:.2%}. "
                         f"Вклады в разрыв: оборот {rub(p['turnover_gap'])}, маржа {rub(p['margin_gap'])}.")
    if d["min_offer_gp"] < 0:
        lines.append(f"ВП убыточных предложений ({len(d['losses'])}): "
                     f"{rub(sum(r['gp'] for r in d['losses']))}. Минимум: {rub(d['min_offer_gp'])}.")
    if d.get("ads") and p1.change(d["ads"]["spend"]):
        lines.append(f"Изменение ВП за вычетом рекламы (отдельно): {rub(p1.change(d['ads']['after']))}.")
    if "stock_value" in d and p1.change(d["stock_value"]):
        lines.append("Изменение стоимости свободного запаса: "+rub(p1.change(d["stock_value"]))+".")
    cov = d["coverage"]
    if cov["declines"]:
        lines.append(f"Отрицательные вклады {rub(cov['declines'])}, встречный рост {rub(cov['offsets'])}. "
                     f"Предложений в отборе: {len(cov['positions'])}, покрытие {cov['share']:.1%}, "
                     f"вне отбора {rub(cov['remaining'])}.")
    names = dict(volume="объём",price="цена",cost="себестоимость",returns="возвраты",other="несопоставимые позиции")
    parts = [f"{names[k]} {rub(v)}" for k,v in d["factors"].items() if v]
    if parts:
        lines.append("Разложение недельной ΔВП: "+"; ".join(parts)+".")
    stages = {"empty":"нет запаса","shows":"показы","clicks":"переходы","carts":"корзина",
              "orders":"заказы","units":"продажи","other":"прочее"}
    if d["stages"].keys()-{"other"}:
        lines.append("Первый этап снижения по SKU (наблюдение): "+"; ".join(
            f"{stages[k]} — {len(v['items'])} SKU, ΔВП {rub(v['delta'])}" for k,v in d["stages"].items())+".")
    if d.get("scenario"):
        s = d["scenario"]
        count = s["required_units"] if s["required_units"] is not None else "не достижимо при неположительной марже"
        lines.append(f"Сценарии восстановления прежней ВП сопоставимых предложений со сниженной ценой: "
                     f"при текущей удельной ВП требуется единиц: {count} (сейчас {s['units']}); "
                     f"при фиксированных объёме и себестоимости нужно {rub(s['required_unit_gp'])} ВП на шт., "
                     f"средняя цена {rub(s['required_price'])} вместо {rub(s['current_price'])}. "
                     "ВП при этой цене и разном спросе (фиксированный состав, не прогноз): "+
                     "; ".join(f"{r['demand_pct']}% → {rub(r['gp'])}" for r in s["sensitivity"])+".")
    owner,action = proof.ACTIONS[a.get("management_action",answer["action"])]
    if "A05" in d["flags"]:
        lines.append("Для оценки упущенной ВП не хватает проверки складов, переноса и сопоставимого спроса.")
    lines.append(f"Роль (адресат не определён): {owner}. До следующей закрытой недели: {action}")
    return "\n\n".join(lines)


def documents(report):
    result = report["result"]
    cards = {c["id"]:c for c in report["cards"]}
    review = ["# Парный экзамен · TEST",f"Набор {report['suite']}, seed {report['seed']}, "
              f"режим {report['observations']}, модель {report['model'] or 'не вызывалась'}. "
              "Метрики по исходному ответу до подстраховки. Каналы ранжируются отдельно.","",
              "|Вариант|Группа|N|Флаг|FP|FN|Механизм|С доказательствами|Ошибки доказательств/ответа|Подстраховка|",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    letters = []
    for group,m in result["P0"]["score"].items():
        review.append(f"|P0|{group}|{m['cases']}|{m['matches']}|{m['fp']}|{m['fn']}|—|—|—|—|")
    for arm,data in result["arms"].items():
        for group,m in data["score"].items():
            review.append(f"|{arm}|{group}|{m['cases']}|{m['matches']}|{m['fp']}|{m['fn']}|"
                          f"{m['diagnosis']}|{m['supported']}|{m['invalid']}|{m['fallback']}|")
        for ch,ranking in data["ranking"].items():
            blocks = [report_card(cards[i],data["answers"][i]) for i in ranking[:3]]
            deferred = [f"- {i} · {c['label']}: {plan_alert(c)}; {data['answers'][i]['selection']}."
                        for i,c in cards.items() if c["channel"]==ch and "A04" in c["detail"]["flags"]
                        and i not in ranking[:3]]
            if deferred:
                blocks.append("### Дополнительный контроль A04 · 1–14 июня\n\n"+"\n".join(deferred))
            letters.append(f"## {ch} · {arm} · TEST · 8–14 июня 2026 против 1–7 июня\n\n"+
                           ("\n\n".join(blocks) or "Нет допущенных приоритетов."))
    review += ["",f"Критик: {result.get('critic','не запускался')}",f"Расход по этапам: {costs(report)}",
               f"Вызовы модели на кейс (H2 включает H1): {result['per_case']}",
               f"Расчёт карточек P1 на весь набор: {report['python_s']} с; "
               f"подготовка вместе с получением данных: {report['preparation_s']} с."]
    for arm,data in result["arms"].items():
        if "vs_p1" in data:
            review.append(f"- {arm} относительно P1, подтверждённый диагноз: {data['vs_p1']}")
    for i,c in cards.items():
        review += ["",f"## {i} · {c['label']}","Обязательные срезы: "+", ".join(c["mandatory"])]
        if c["detail"].get("focus"):
            review.append("Проверенное предложение: "+c["detail"]["focus"])
        if "A04" in c["detail"]["flags"]:
            review.append("A04: "+plan_alert(c))
            review.extend(plan_lines(c["detail"]))
        for arm,data in result["arms"].items():
            a = data["answers"][i]
            review += [f"- {arm}: {a['origin']}, {a['selection']}, {a['raw']['answer'].get('cause','нет ответа')}; "
                       f"замечания: {a['raw']['errors']}; "+"; ".join(a["facts"])]
        for arm,trace in report["traces"].items():
            review.append(f"- {arm}: срезы {trace[i]['turns']}; проверка {trace[i].get('review_reasons',[])}")
    return {".review.md":"\n".join(review)+"\n",".md":"\n\n---\n\n".join(letters)+"\n"}


def history(path,cards,gold):
    """Unpaired historical baseline. Never map old unsegmented letters to current channels."""
    blocks = re.split(r"^## ",Path(path).read_text(encoding="utf-8-sig"),flags=re.M)[1:]
    current = {c["id"].split("-")[-1]:c for c in cards}
    if [b[:3] for b in blocks]!=[f"H{n:02}" for n in range(1,26)]:
        raise ValueError("Нужен полный исторический review H01–H25")
    counts = Counter()
    for block in blocks:
        c = current[block[:3]]
        head = block.splitlines()[0]
        d = c["detail"]["delta"]
        amount = "недели несопоставимы" if d is None else f"{d:+,.0f} ₽".replace(","," ")
        if amount not in head or c["label"].split(" · ",1)[-1] not in head:
            raise ValueError("Другая выборка "+block[:3])
        if not c["channel"]:
            continue
        flags = re.findall(r"\*\*(?:Аналитик|Критик)\*\* \(\w+, проблема: (True|False)\)",block)
        if len(flags)!=2:
            raise ValueError("Нет двух ответов "+block[:3])
        expected = gold[c["id"]]["problem"]
        counts.update(main=1,p1=int(c["python"]["problem"]==expected),
                      old_analyst=int((flags[0]=="True")==expected),
                      old_critic=int((flags[1]=="True")==expected),
                      old_after_filter=int((not head.endswith("исключён"))==expected))
    return dict(counts)


async def execute(args):
    verify = bool(args.verify)
    if (args.blind or args.grades or args.render) and not verify:
        raise ValueError("--blind, --grades и --render требуют --verify")
    existing = args.verify or args.resume
    if existing:
        path = Path(existing).resolve()
        if path.parent!=run.PRIVATE or not path.name.startswith("compare-") or path.suffix!=".json":
            raise ValueError("Нужен compare-*.json из bench/private")
        report = json.loads(path.read_text(encoding="utf-8"))
        if (report.get("version")!=VERSION or report.get("complete") is not verify
                or report["code"]!=fingerprint() or report["suite"] not in SUITES
                or report["variant"] not in VARIANTS or report["observations"] not in ("common","adaptive")
                or report["policy"] not in ("selective","always","off")):
            raise ValueError("Несовместимая версия, режим или состояние отчёта")
    else:
        report = dict(version=VERSION,code=fingerprint(),suite=args.suite,seed=args.seed,
                      variant=args.variant,observations=args.observations,policy=args.critic,
                      complete=False,calls=[],interruptions=[],blind_salt=secrets.token_hex(16),
                      model=ai.MODEL if args.variant!="p1" else None)
        run.PRIVATE.mkdir(exist_ok=True)
        path = run.PRIVATE/f"compare-{args.suite}-{args.seed}-{time.time_ns()}.json"
    if report["variant"]!="p1" and (report["model"]!=ai.MODEL or (not verify and args.model!=ai.MODEL)):
        raise ValueError("Укажи --model "+ai.MODEL)
    print(path,flush=True)
    started = time.monotonic()
    cases,gold = (holdout.generate(report["seed"]) if report["suite"]=="closed"
                  else await portfolio.development(report["seed"]))
    preparing = time.monotonic()
    cards = prepare(cases)
    if existing:
        if cards!=report["cards"] or report["exam"]!=ai.digest([cases,gold]):
            raise ValueError("Изменены данные, доказательства или эталон экзамена")
    else:
        report.update(cards=cards,exam=ai.digest([cases,gold]),preparation_s=round(time.monotonic()-started,3),
                      python_s=round(time.monotonic()-preparing,4))
        save(path,report)
    sessions = ai.Sessions(report,path,verify,args.max_calls,args.max_tokens)
    traces = {}
    common = report["observations"]=="common"
    if report["variant"] in ("qwen","all"):
        for name in ("A1","A2"):
            traces[name] = ai.investigate(cards,name,sessions,"off",common)
    if report["variant"] in ("hybrid","all"):
        traces["H1"] = ai.investigate(cards,"H1",sessions,report["policy"],common)
    result = evaluate(cards,gold,traces)
    if "H2" in result["arms"]:
        ai.manage(cards,result["arms"]["H2"],sessions)
    if sessions.index!=len(report["calls"]):
        raise ValueError("Лишние вызовы")
    result["costs"] = costs(report)
    result["per_case"] = per_case(report,result["arms"])
    if verify:
        if report["traces"]!=traces or report["result"]!=result:
            raise ValueError("Изменены доказательства, отбор или метрики")
    else:
        report.update(traces=traces,result=result,complete=True)
        save(path,report)
    for suffix,text in documents(report).items():
        target = path.with_suffix(suffix)
        if not verify or args.render:
            target.write_text(text,encoding="utf-8")
        elif target.exists() and target.read_text(encoding="utf-8")!=text:
            raise ValueError(f"{target.name}: текст отличается от проверенных решений и чисел")
    print("Сверки:",result["checks"],"SHA-256 набора:",report["exam"])
    print("P0 (только обнаружение)",result["P0"]["score"]["main"])
    for arm,data in result["arms"].items():
        print(arm,data["score"]["main"],"маски:",data["score"].get("masked"),"топ:",
              {ch:ids[:3] for ch,ids in data["ranking"].items()})
    if traces:
        print("Критик:",result.get("critic"),"Затраты:",costs(report))
    if args.blind:
        target = path.with_suffix(".blind.json")
        panel.export(report,target,report_card)
        print("Для независимой оценки:",target)
    if args.grades:
        scores = panel.evaluate(report,args.grades,report_card,gold)
        print("Оценка доставленных решений по шкале 100:",scores)
    if args.history:
        if report["suite"]!="dev":
            raise ValueError("Исторический review применим только к dev")
        print("Исторические ответы до разделения каналов, не новый экзамен:",history(args.history,cards,gold))


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--suite",choices=SUITES,default="dev")
    cli.add_argument("--seed",type=int,default=42)
    cli.add_argument("--variant",choices=VARIANTS,default="p1")
    cli.add_argument("--model",choices=[ai.MODEL])
    cli.add_argument("--critic",choices=["selective","always","off"],default="selective")
    cli.add_argument("--observations",choices=["common","adaptive"],default="adaptive")
    cli.add_argument("--max-calls",type=int,help="Лимит вызовов на весь отчёт, включая предыдущие попытки")
    cli.add_argument("--max-tokens",type=int,help="Остановиться перед следующим запросом по факту расхода")
    cli.add_argument("--history",type=Path)
    cli.add_argument("--render",action="store_true")
    cli.add_argument("--blind",action="store_true",help="Выгрузить обезличенные рекомендации")
    cli.add_argument("--grades",type=Path,help="Заполненный экспертами .blind.json")
    modes = cli.add_mutually_exclusive_group()
    modes.add_argument("--resume",type=Path)
    modes.add_argument("--verify",type=Path)
    args = cli.parse_args(argv)
    try:
        asyncio.run(execute(args))
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,AttributeError,IndexError) as err:
        cli.error(str(err))


if __name__=="__main__":
    main()
