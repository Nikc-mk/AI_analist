"""Read-only hybrid lab: detect, reconcile, then dispatch bounded agent requests."""
from contextlib import asynccontextmanager
from pathlib import Path
import random
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import blind_data
import bim_names
import run


@asynccontextmanager
async def dataset(seed,events):
    with tempfile.TemporaryDirectory(prefix="hybrid-") as directory:
        root = Path(directory)
        keys,scales = blind_data.build(root,seed)
        params = StdioServerParameters(command=sys.executable,args=[str(root/"server.py")])
        failure = None
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            async def call(tool,**args):
                result = await client.call_tool(tool,args)
                if result.isError:
                    raise ValueError(f"{tool} {args}: MCP error")
                data = result.structuredContent["result"]
                events.append(dict(tool=tool,args=args,rows=data))
                return data
            # Keep validation errors out of the nested MCP task groups' ExceptionGroups.
            try:
                yield call,keys,scales
            except (ValueError,RuntimeError) as error:
                failure = error
        if failure is not None:
            raise failure


def bridge(cohorts):
    amounts = dict(volume=0,price=0,cost=0,returns=0)
    for r in cohorts:
        amounts["volume"] += (r["units1"]-r["units0"])*r["margin0"]
        amounts["price"] += r["units1"]*r["dp"]
        amounts["cost"] -= r["units1"]*r["dc"]
        amounts["returns"] -= r["refunds"]*r["margin0"]
    return amounts


def calculate(gp,days,cohorts=None):
    if days!=[7,7]:
        return dict(days=days,delta=None,factors=None)
    delta = gp[1]-gp[0]
    factors = bridge(cohorts) if cohorts is not None else None
    if factors is not None and sum(factors.values())!=delta:
        raise ValueError("Вклады не сходятся с ВП")
    return dict(days=days,gp=gp,delta=delta,factors=factors)


async def initial(call,r,events):
    g = r["g"]
    if g<=30 and (r.get("channel"),r.get("market"),r.get("scheme")) not in bim_names.COMBINATIONS:
        raise ValueError("Срез не соответствует матрице канала, площадки и схемы работы")
    summary = await call("detail",g=g,view="summary")
    refs = [len(events)-1]
    gp = [r["gp0"],r["gp1"]]
    if g<=30:
        s = summary[0]
        days = [s["days0"],s["days1"]]
        actual = [s["revenue"+k]-s["cogs"+k] for k in "01"]
        # Both full weeks together cover 1–14 June, the entire MTD window.
        if days==[7,7] and s["plan_gp_mtd"]-sum(gp)!=r["gap_mtd"]:
            raise ValueError("Разрыв плана ВП не совпадает с итогом с начала месяца")
        cohorts = await call("detail",g=g,view="drivers") if days==[7,7] else []
        if days==[7,7]:
            refs.append(len(events)-1)
        sku = cohorts[0]["worst_sku"] if cohorts else 0
        choices = ["year","cab","finance","sku","daily"]
        if sku:
            choices += ["inventory","funnel","terms"]
        hints = {k:r[k] for k in ("worst_offer_delta","worst_offer_gp","gap_mtd","revenue_change")}
        label = bim_names.label(r["market"],r["category"],channel=r["channel"],scheme=r["scheme"])
    else:
        pairs = list(zip(summary[::2],summary[1::2],strict=True))
        if any((r.get("channel"),o["market"],o["scheme"]) not in bim_names.COMBINATIONS for o in summary):
            raise ValueError("Предложение вне матрицы канала, площадки и схемы работы")
        if any(r[k]!="+".join(sorted({o[k] for o in summary})) for k in ("market","scheme")):
            raise ValueError("Площадки или схемы работы не совпадают с контрольным срезом")
        if not pairs or any((a["week_id"],b["week_id"])!=(0,1) or
                any(a[k]!=b[k] for k in ("sku","market","scheme")) for a,b in pairs):
            raise ValueError("Несопоставимые предложения")
        days = [min(p[i]["days_loaded"] for p in pairs) for i in (0,1)]
        actual = [sum(p[i]["revenue"]-p[i]["cogs"] for p in pairs) for i in (0,1)]
        cohorts = [dict(units0=a["units"],units1=b["units"],margin0=a["price"]-a["unit_cost"],
                        dp=b["price"]-a["price"],dc=b["unit_cost"]-a["unit_cost"],refunds=b["refunds"])
                   for a,b in pairs]
        sku = 0
        choices = ["offers","inventory","funnel","ads","returns","rating"]
        hints = {k:r[k] for k in ("worst_offer_delta","capital0","capital1","ads0","ads1")}
        label = bim_names.label(r["market"],g,True,r["channel"],r["scheme"])
    if actual!=gp:
        raise ValueError("Оборот минус себестоимость не совпадает с итогом")
    valid = days==[7,7]
    return dict(g=g,channel=r.get("channel"),label=label,sku=sku,finance=calculate(gp,days,cohorts),
                hints=hints if valid else {},choices=choices if valid else [],refs=refs)


async def scout(call,keys,seed,events):
    cases = []
    controls = []
    for advanced in (False,True):
        scanned = await call("scan",complex_cases=advanced)
        scan_id = len(events)-1
        signals = ([r for r in scanned if r["gp1"]<r["gp0"] or r["worst_offer_delta"]<0
                    or r["capital1"]>r["capital0"] or r["ads1"]>r["ads0"]]
                   if advanced else run.basic_signals(scanned,False))
        for r in signals:
            case = await initial(call,r,events)
            case["refs"].insert(0,scan_id)
            cases.append(case)
        # Generate the separate masked fixtures. Never expose the source portfolio to these IDs.
        for r in scanned:
            cause = keys.get(str(r["g"]),{}).get("cause")
            if cause in ("stockout","multiple","late_returns","ad_drag"):
                f = await blind_data.collect(call,r["g"],scanned)
                controls.append(dict(cause=cause,raw=f.raw,refs=f.refs))
    rng = random.Random(seed)
    blind_data.append_controls(controls,rng)
    for j,c in enumerate(controls[4:]):
        data = c["raw"]["extract"]
        events.append(data)
        a,b = data["rows"]
        cases.append(dict(g=None,channel=None,label=f"Выгрузка {j+1}",sku=0,choices=[],refs=[len(events)-1],
                          finance=calculate([a["gp"],b["gp"]],[a["days"],b["days"]]),
                          hints={k:[a[k],b[k]] for k in a if k not in ("gp","days")}))
    rng.shuffle(cases)
    for i,case in enumerate(cases,1):
        case["id"] = f"H{i:02}"
    return cases


async def dispatch(call,events,case,views):
    if not isinstance(views,list) or len(views)>3 or any(v not in case["choices"] for v in views):
        raise ValueError("Срез вне доступного списка")
    result = {}
    for view in dict.fromkeys(views):
        args = dict(g=case["g"],view=view)
        if case["g"]<=30 and view in ("inventory","funnel","terms","cab"):
            args["sku"] = case["sku"]
        data = await call("detail",**args)
        result[view] = dict(event=len(events)-1,rows=data)
    return result


async def replay(case,events):
    """Rebuild the fact sheet from logged MCP responses. Reject altered amounts and sources."""
    refs = case["refs"]
    if not refs or any(type(i) is not int or not 0<=i<len(events) for i in refs):
        raise ValueError("Нет первичных данных")
    first = events[refs[0]]
    g = case["g"]
    if g is None:
        if first["tool"]!="masked_extract" or len(refs)!=1 or case.get("channel")!=first.get("channel"):
            raise ValueError("Недопустимый источник выгрузки")
        a,b = first["rows"]
        expected = calculate([a["gp"],b["gp"]],[a["days"],b["days"]])
        hints = {k:[a[k],b[k]] for k in a if k not in ("gp","days")}
        if (case["choices"] or case.get("slices") or case.get("request",{}).get("views")
                or case["finance"]!=expected or case["hints"]!=hints):
            raise ValueError("Выгрузка не соответствует расчёту")
        return
    if first["tool"]!="scan" or first["args"]!={"complex_cases":g>30}:
        raise ValueError("Неверный источник сигнала")
    matches = [r for r in first["rows"] if r["g"]==g]
    if len(matches)!=1:
        raise ValueError("Неоднозначный сигнал")
    logged = []
    async def read(tool,**args):
        idx = len(logged)+1
        if idx>=len(refs):
            raise ValueError("Пропущен запрос")
        event = events[refs[idx]]
        if event["tool"]!=tool or event["args"]!=args:
            raise ValueError("Изменены фильтры запроса")
        logged.append(event)
        return event["rows"]
    original = await initial(read,matches[0],logged)
    # Historical JSON files keep their original labels. Only migrate a verified match.
    legacy = f"{matches[0]['market']} · "+(f"портфель {g}" if g>30 else f"категория {matches[0]['category']}")
    if case["label"]==legacy:
        case["label"] = original["label"]
    if len(logged)!=len(refs)-1 or any(case[k]!=original[k] for k in original if k!="refs"):
        raise ValueError("Карточка не соответствует первичным данным")
    if "slices" not in case:
        return
    fetched = []
    async def lookup(tool,**args):
        saved = case["slices"].get(args["view"])
        if not saved or type(saved["event"]) is not int or not 0<=saved["event"]<len(events):
            raise ValueError("Срез не найден")
        event = events[saved["event"]]
        if event!={"tool":tool,"args":args,"rows":saved["rows"]}:
            raise ValueError("Ссылка не совпадает с запросом MCP")
        fetched.append(event)
        return event["rows"]
    await dispatch(lookup,fetched,original,case["request"]["views"])
    if len(fetched)!=len(case["slices"]):
        raise ValueError("Лишний срез")
