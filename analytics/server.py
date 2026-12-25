"""Read-only Analytics MCP for corporate SSAS."""
import argparse
import asyncio
from datetime import date, timedelta
import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Literal

import polars as pl
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP

if __package__:
    from . import p1
    from .scope import (RETAIL_FILTER, UNAVAILABLE_FUNNEL, Channel, Market, Scheme, allowed_schemes,
                        blank_cabinet, check_version, retail_cabinet)
else:
    import p1
    from scope import (RETAIL_FILTER, UNAVAILABLE_FUNNEL, Channel, Market, Scheme, allowed_schemes,
                       blank_cabinet, check_version, retail_cabinet)

HERE = Path(__file__).resolve().parent
FIELDS = {"rev":"Оборот факт API, руб", "cost":"Себестоимость факт API, руб",
          "gp":"Прибыль валовая факт API, руб", "qty":"Оборот факт API, шт"}
PLAN = {"plan_gp":"Прибыль валовая план, руб", "plan_rev":"Оборот план, руб"}
DIMS = {"channel":"'Справочник кабинеты'[Канал]",
        "market":"'Справочник кабинеты'[Маркетплейс]", "scheme":"'Справочник кабинеты'[Схема работы]",
        "category":"'Справочник товар'[ПЛАН код]",
        "brand":"'Справочник товар'[Бренд]", "item":"'Справочник товар'[Товар_Но]",
        "cabinet":"'Справочник кабинеты'[Кабинет]"}
PLAN_KEYS = ("channel","market","scheme","category")
DAY = "'Календарь'[Дата]"


def daily_keys(filters, plan):
    # Keep schemes and individual plan codes visible until coverage has been checked.
    return PLAN_KEYS if plan or filters.get("category") else ("channel","market","scheme")


def validate_filters(filters, plan):
    schemes = allowed_schemes(filters.get("channel"),filters.get("market"),filters.get("scheme",""),plan=plan)
    for k,v in filters.items():
        if k not in DIMS:
            raise ValueError("Некорректный фильтр")
        if not v:
            continue
        if plan and k not in PLAN_KEYS:
            raise ValueError("Отдельного плана для кабинета, бренда или товара нет. "
                             "План задан на день по каналу, маркетплейсу, схеме работы и ПЛАН коду.")
        if k=="cabinet" and not retail_cabinet(v):
            raise ValueError("Проверьте название кабинета. Кабинеты B2B исключены.")
        if not v.strip() or len(v)>150 or any(ord(ch)<32 for ch in v):
            raise ValueError("Некорректный фильтр")
    return schemes


DETAIL_KEYS = (*PLAN_KEYS,"item","cabinet")
SIGNALS = {"shows":"Воронка показы","clicks":"Переходы в карточку","carts":"Добавили в корзину",
           "orders":"Оборот созданный API, шт","ads":"Расходы по РК"}
INVENTORY = {"stock":"ТМЗ свободный на конец периода, шт","transit":"ТМЗ транзит на конец периода, шт"}


def detail_signals(filters):
    unavailable = UNAVAILABLE_FUNNEL[filters["market"]]
    fields = {k:v for k,v in SIGNALS.items() if k not in unavailable}
    # TMZ-01: a mixed sales slice must not acquire zero-stock days for other schemes.
    if filters["channel"]=="ЕКОМ" and filters.get("scheme")=="FBO":
        fields.update(INVENTORY)
    return fields


def dax(start, end, filters, plan, split=False, signals=False, *, plan_scope=False):
    """All identifiers are fixed; only typed dates and escaped string literals vary."""
    schemes = validate_filters(filters,plan or plan_scope)
    def day(d):
        return f"DATE({d.year},{d.month},{d.day})"
    if split and (plan or not filters.get("category")):
        raise ValueError("Для детализации нужен факт одной категории")
    keys = DETAIL_KEYS if split else daily_keys(filters,plan)
    args = [DAY,*(DIMS[k] for k in keys),
            f"DATESBETWEEN({DAY},{day(start)},{day(end)})"]
    args.append("TREATAS({"+",".join(f'"{s}"' for s in schemes)+"},"+DIMS["scheme"]+")")
    for k,v in filters.items():
        if v and k!="scheme":
            args.append('TREATAS({"'+v.replace('"','""')+'"},'+DIMS[k]+')')
    # A cabinet filter on the entire query hides plan measures. Apply it only
    # to the sales expressions in MTD. An explicit cabinet is already vetted.
    preamble = ""
    if plan:
        preamble = f"VAR __CabinetFilter = {RETAIL_FILTER}\nRETURN\n"
    elif not filters.get("cabinet"):
        args.append(RETAIL_FILTER)
    fields = FIELDS.copy()
    # CL P1 covers plan schemes only; offer-level signals are not enabled here.
    if split and signals and not (plan_scope and filters["channel"]=="CL"):
        fields.update(detail_signals(filters))
    for alias,measure in fields.items():
        value = f"[{measure}]"
        if plan:
            value = f"CALCULATE({value}, KEEPFILTERS(__CabinetFilter))"
        args.append(f'"{alias}", {value}')
    if plan:
        args.extend(f'"{alias}", [{measure}]' for alias,measure in PLAN.items())
    table = "SUMMARIZECOLUMNS(\n"+",\n".join(args)+"\n)"
    if split:
        # Compute the source flag outside SUMMARIZECOLUMNS so it cannot make
        # otherwise empty day × item × cabinet combinations appear.
        table = f'''ADDCOLUMNS({table}, "CabinetBlank", IF(ISBLANK({DIMS["cabinet"]}), 1, 0))'''
    return f"EVALUATE {preamble}{table} ORDER BY {DAY}"


async def fetch(params, query, limit):
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        response = await client.call_tool("execute_query", {"query":query,"max_rows":limit})
        if response.isError:
            raise ValueError("SSAS отклонил запрос. Проверьте AD, каталог и карту мер.")
        data = response.structuredContent
        if not data:
            data = response.content[0].text
        if isinstance(data,dict) and "result" in data:
            data = data["result"]
        return json.loads(data) if isinstance(data,str) else data


def daily_rows(payload, start, end, filters, plan=False, *, plan_scope=False):
    schemes = validate_filters(filters,plan or plan_scope)
    if payload.get("truncated") is not False:
        raise ValueError("Ответ MCP усечён или полнота неизвестна")
    def name(col):
        return col.split("[")[-1].rstrip("]")
    names = [name(col) for col in payload["columns"]]
    expected = {name(DIMS[k]):k for k in daily_keys(filters,plan)}
    required = ["Дата",*expected,*FIELDS,*(PLAN if plan else {})]
    if len(set(names))!=len(names) or set(names)!=set(required):
        raise ValueError("Схема MCP не совпадает с шаблоном")
    rows = payload["rows"]
    if not rows or len(rows)!=payload["row_count"]:
        raise ValueError("Неполный ряд. Не заменять отсутствующие дни нулями")
    clean = []
    seen = set()
    members = set()
    for row in rows:
        values = dict(zip(names,row,strict=True))
        dims = {}
        for key,k in expected.items():
            value = values.pop(key)
            if not isinstance(value,str) or not value.strip() or (filters.get(k) and value!=filters[k]):
                raise ValueError(f"{key} в ответе не соответствует запросу")
            dims[k] = value
        if dims["scheme"] not in schemes:
            raise ValueError("Схема работы вне разрешённой матрицы")
        d = date.fromisoformat(values.pop("Дата").split("T")[0])
        member = (dims["scheme"],dims.get("category"))
        if not start<=d<=end or (d,member) in seen:
            raise ValueError("Дубликат или смещение дат в срезе")
        seen.add((d,member))
        members.add(member)
        if any(type(x) not in (int,float) or not math.isfinite(x) for x in values.values()):
            raise ValueError("BLANK или нечисловая мера: проверьте фильтр и дату")
        clean.append({"day":d,"scheme":dims["scheme"],**{k:float(v) for k,v in values.items()}})
    if len(seen)!=len(members)*((end-start).days+1):
        raise ValueError("Неполный ряд по схеме работы или ПЛАН коду. Пропуск не равен нулю")
    # A missing scheme for the entire period cannot be detected by checking dates alone.
    # A particular code, brand or cabinet need not be present on every scheme.
    if not any(filters.get(k) for k in ("category","item","brand","cabinet")):
        missing = set(schemes)-{s for s,_ in members}
        if missing:
            raise ValueError("Неполный ряд: отсутствуют схемы работы "+", ".join(sorted(missing)))
    return pl.DataFrame(clean)


def rollup(frame):
    return frame.drop("scheme").group_by("day").sum().sort("day")


def table(payload, start, end, filters, plan=False):
    return rollup(daily_rows(payload,start,end,filters,plan))


def by_scheme(frame, plan=False):
    """Keep local gaps visible even if a different scheme beats its target."""
    return {s:summary(rollup(frame.filter(pl.col("scheme")==s)),plan)
            for s in sorted(set(frame["scheme"]))}


def weekly_totals(frame):
    """Keep source precision for the factor bridge and round only for display."""
    return {period:{k:math.fsum(week[k]) for k in FIELDS}
            for period,week in (("previous",frame[-14:-7]),("current",frame[-7:]))}


def summary(frame, plan=False):
    def total(f):
        return {k:round(f[k].sum(),2) for k in FIELDS}
    if plan:
        facts = total(frame)
        for k in ("gp","rev"):
            target = round(frame["plan_"+k].sum(),2)
            facts["plan_"+k] = target
            facts["gap_"+k] = round(target-facts[k],2)
            facts["completion_pct_"+k] = round(100*facts[k]/target,2) if target>0 else None
        return facts
    weeks = weekly_totals(frame)
    result = {period:{k:round(v,2) for k,v in values.items()} for period,values in weeks.items()}
    result["delta"] = {k:p1.change([weeks["previous"][k],weeks["current"][k]]) for k in FIELDS}
    return result


def factors(totals):
    """Quantity and reported GP per unit for one comparable item. No cost attribution."""
    a,b = [{k:Decimal(str(totals[key][k])) for k in ("qty","gp")} for key in ("previous","current")]
    q0,q1 = a["qty"],b["qty"]
    if min(q0,q1)<=0:
        return {"status":"Нет положительных количеств в обоих периодах"}
    volume = (q1-q0)*a["gp"]/q0
    unit_gp = b["gp"]-q1*a["gp"]/q0
    out = dict(volume=round(volume,2),unit_gp=round(unit_gp,2))
    out["residual"] = b["gp"]-a["gp"]-sum(out.values())
    return {k:float(v) for k,v in out.items()}


def diagnostics(frame):
    """Exploratory indicators only. Remove weekday effects before segmentation."""
    import numpy as np
    import ruptures as rpt
    import statsmodels.api as sm
    from pyod.models.iforest import IForest

    y = frame["gp"].to_numpy()
    t = np.arange(len(y))
    weekdays = (t[:,None]%7==np.arange(1,7)).astype(float)
    design = np.column_stack([np.ones(len(t)),t,weekdays])
    model = sm.OLS(y, design).fit()
    adjusted = y-weekdays@model.params[2:]
    spread = adjusted.std()
    cuts = []
    if spread>1e-6:
        z = (adjusted-adjusted.mean())/spread
        cuts = rpt.Pelt(model="l2",min_size=7,jump=1).fit(z).predict(pen=3*math.log(len(y)))[:-1]
    changes = frame.select("gp","qty","rev").to_numpy()
    diff = changes[7:]-changes[:-7]
    anomalies = []
    if np.any(np.ptp(diff,axis=0)>1e-6):
        scores = IForest(n_estimators=64,random_state=42,n_jobs=1).fit(diff).decision_scores_
        anomalies = [str(frame["day"][int(i)+7]) for i in np.argsort(-scores)[:3]
                     if scores[i]>np.median(scores)]
    return {"trend_gp_rub_per_day":round(float(model.params[1]),2),
            "level_shift_candidates":[str(frame["day"][int(i)]) for i in cuts[-5:]],
            "unusual_weekly_changes":anomalies,"note":"Сигналы для проверки, не доказательство причин."}


def report(data,start,end,filters,plan,stats,include_factors=False):
    checked = daily_rows(data,start,end,filters,plan)
    frame = rollup(checked)
    result = {"from":str(start),"to":str(end),"rows":frame.height,
              "gp_check":"api_measure","cost_note":p1.API_COST_NOTE,
              "totals":summary(frame,plan),"by_scheme":by_scheme(checked,plan)}
    if plan:
        result["plan_grain"] = [*(DIMS[k] for k in PLAN_KEYS),DAY]
    if stats:
        result["signals"] = diagnostics(frame)
    if include_factors and not plan:
        result["factors_rub"] = factors(weekly_totals(frame))
    return result


class SSASAdapter:
    source = "SSAS"

    async def daily(self, start, end, filters, plan, split=False, *, plan_scope=False):
        path = HERE/"ssas.local.json"
        if not path.is_file():
            raise ValueError("Нет данных: SSAS не настроен")
        cfg = json.loads(path.read_text())
        if cfg.get("validated") is not True:
            raise ValueError("Нет данных: сначала подтвердите сверки SSAS")
        allowed_plans = cfg.get("validated_plan_channels",[])
        if plan and (not isinstance(allowed_plans,list) or filters["channel"] not in allowed_plans):
            raise ValueError("Нет данных: план по выбранному каналу не подтверждён")
        query = dax(start,end,filters,plan,split,cfg.get("signals_validated") is True,plan_scope=plan_scope)
        limit = 20000 if split or plan else 4*((end-start).days+1)
        env = {"SSAS_SERVER":cfg["server"],"SSAS_CATALOG":cfg["catalog"],
               "SSAS_ROW_LIMIT":str(limit),"SSAS_QUERY_TIMEOUT":"60","PYTHONUTF8":"1"}
        env["WSLENV"] = ":".join(k+"/w" for k in env)
        params = StdioServerParameters(command=cfg["python"],args=["-m","ssas_mcp.server"],env=env)
        try:
            data = await asyncio.wait_for(fetch(params,query,limit),timeout=90)
        except Exception:
            raise ValueError("Нет данных: запрос SSAS не выполнен. Проверьте подключение и карту мер.") from None
        return data, cfg.get("returns_validated") is True


def reconcile_sales(gaps, start, label):
    """Check the same dates by scheme and in total, before rounding to cents."""
    daily, weekly, overlap = {}, {}, {}
    for (day,scheme),row in gaps.items():
        week = (day-start).days//7
        for bucket,period in ((daily,day),(weekly,week),(overlap,None)):
            for scope in (scheme,None):
                part = bucket.setdefault((period,scope),dict.fromkeys(FIELDS,0))
                for k,v in row.items():
                    part[k] += v
    for bucket,control in ((daily,"дневным контролем"),(weekly,"итогом недели"),(overlap,"итогом за общие даты")):
        if any(abs(v) > (0 if k=="qty" else Decimal("0.01")) for row in bucket.values() for k,v in row.items()):
            raise ValueError(f"{label} не совпадает с {control}")


def matched_offers(payload, filters, controls):
    """Reject partial/duplicate offers. Compare each day's four measures to control totals."""
    names = [c.split("[")[-1].rstrip("]") for c in payload["columns"]]
    dim = {k:DIMS[k].split("[")[-1].rstrip("]") for k in DETAIL_KEYS}
    fixed = {"Дата",*dim.values(),*FIELDS,"CabinetBlank"}
    extra = set(names)-fixed
    signals = set(detail_signals(filters))
    # Older adapters may still return the WB placeholder in a full signal set.
    legacy = signals | SIGNALS.keys()
    if (payload.get("truncated") is not False or len(payload["rows"]) != payload.get("row_count")
            or len(set(names)) != len(names) or not fixed.issubset(names)
            or extra not in (set(),signals,signals|{"refunds"},legacy,legacy|{"refunds"})):
        raise ValueError("Неполная или неожиданная детализация")
    # Even if the adapter returned centralized signals, do not attribute them
    # to the reporting cabinet or replace other cabinets' missing values by 0.
    ignored = extra.intersection(SIGNALS if filters["channel"]=="CL" else legacy-signals)
    extra -= ignored
    days = {d:i for i,d in enumerate(sorted(set(controls["day"])))}
    checks = {(r["day"],r["scheme"]):{k:Decimal(str(r[k])) for k in FIELDS} for r in controls.to_dicts()}
    offers = {}
    seen = set()
    for raw in payload["rows"]:
        r = dict(zip(names,raw,strict=True))
        if any(filters.get(k) and r[dim[k]] != filters[k] for k in PLAN_KEYS):
            raise ValueError("Смена границ детализации")
        item,cab = r[dim["item"]],r[dim["cabinet"]]
        flag = r["CabinetBlank"]
        if (type(flag) is not int or flag not in (0,1) or
                (flag and cab not in (None,"")) or (not flag and cab is None)):
            raise ValueError("Название кабинета не соответствует признаку пустоты")
        d = date.fromisoformat(r["Дата"].split("T")[0])
        scheme = r[dim["scheme"]]
        if (d,scheme) not in checks:
            raise ValueError("Схема работы или дата вне контрольного среза")
        if blank_cabinet(cab):
            continue
        day = days[d]
        if not retail_cabinet(cab):
            raise ValueError("Кабинет не определён или вне среза")
        if not item or (day,scheme,item,cab) in seen:
            raise ValueError("Дубликат или пропуск в детализации")
        seen.add((day,scheme,item,cab))
        if any(type(r[k]) not in (int,float) or not math.isfinite(r[k]) for k in (*FIELDS,*extra,*ignored)
               if k not in ignored or r[k] is not None):
            raise ValueError("BLANK в детализации")
        entry = offers.setdefault((scheme,item,cab),dict(key=f"{scheme} / {item} / {cab}",sku=item,cab=cab,
            channel=filters["channel"],market=filters["market"],scheme=scheme,**{k:[Decimal(0),Decimal(0)] for k in FIELDS}))
        for k in FIELDS:
            value = Decimal(str(r[k]))
            entry[k][day//7] += value
            checks[d,scheme][k] -= value
        for k in extra:
            pair = entry.setdefault(k,[0,0])
            if k in INVENTORY:
                if day%7==6:
                    pair[day//7] = r[k]
            else:
                pair[day//7] += r[k]
        if "stock" in extra:
            entry.setdefault("empty",[0,0])[day//7] += r["stock"]==0
    if not offers or len(seen) != len(days)*len(offers):
        raise ValueError("Нет ежедневных значений для части позиций; отсутствие строки не ноль")
    reconcile_sales(checks,min(days),"Детализация")
    for offer in offers.values():
        for k in FIELDS:
            offer[k] = list(map(float,offer[k]))
    return [offers[key] for key in sorted(offers)]


class Analytics(FastMCP):
    environment = "PROD"
    adapter_class = SSASAdapter

    def __init__(self, environment):
        if environment != self.environment:
            raise ValueError("Требуется окружение "+self.environment)
        super().__init__("analytics", log_level="WARNING")
        self.adapter = self.adapter_class()
        self.add_tool(self.investigate)

    async def call_tool(self, name, arguments):
        # FastMCP otherwise silently ignores unknown fields.
        if arguments.keys() - (DIMS.keys() | {"mode","end_date"}):
            raise ValueError("Неизвестный параметр analytics_investigate")
        return await super().call_tool(name, arguments)

    async def read_checked(self, *args, versions=None, plan_scope=False):
        data, confirmed = await self.adapter.daily(*args,plan_scope=plan_scope)
        source = self.adapter_class.source
        if (self.adapter.source!=source or data.get("source",source)!=source or
                data.get("environment",self.environment)!=self.environment):
            raise ValueError("Нет данных: источник не соответствует окружению")
        if versions is not None:
            check_version(versions,data.get("data_version"))
        return data,confirmed

    async def portfolio(self, end, filters):
        if not filters["category"]:
            raise ValueError("Для P1 укажите один ПЛАН код")
        start = end-timedelta(days=13)
        first = end.replace(day=1)
        offset = timedelta(days=364)
        versions = set()
        plan,_ = await self.read_checked(first,end,filters,True,versions=versions)
        data,confirmed = await self.read_checked(start,end,filters,False,versions=versions,plan_scope=True)
        history,_ = await self.read_checked(start-offset,end-offset,filters,False,versions=versions,plan_scope=True)
        split,validated = await self.read_checked(start,end,filters,False,True,versions=versions,plan_scope=True)
        controls = daily_rows(data,start,end,filters,plan_scope=True)
        current = rollup(controls)
        weekly = summary(current)
        prior = daily_rows(history,start-offset,end-offset,filters,plan_scope=True)
        if set(prior["scheme"])!=set(controls["scheme"]):
            raise ValueError("Разный охват схем работы в текущем и прошлом году")
        year = summary(rollup(prior))
        planned = daily_rows(plan,first,end,filters,True)
        month = rollup(planned)
        overlap = max(first,start)
        def comparable(frame):
            return {(r["day"],r["scheme"]):r for r in frame.to_dicts() if r["day"]>=overlap}
        a,b = comparable(planned),comparable(controls)
        if a.keys()!=b.keys():
            raise ValueError("Разный охват дат или схем в MTD и недельном факте")
        gaps = {key:{k:Decimal(str(a[key][k]))-Decimal(str(b[key][k])) for k in FIELDS} for key in a}
        reconcile_sales(gaps,start,"Факт MTD")
        totals = summary(month,True)
        def bridge(t):
            return p1.plan_bridge(t["gp"],t["rev"],t["plan_gp"],t["plan_rev"])
        mtd = bridge(totals)
        scheme_plans = {s:bridge(t) for s,t in by_scheme(planned,True).items()}
        offers = matched_offers(split,filters,controls)
        result = p1.financial(filters["channel"],[t["gp"] for t in weekly_totals(current).values()],
                              offers,mtd,[year[k]["gp"] for k in ("previous","current")],scheme_plans)
        if ("A03" in result["flags"]) != (weekly["delta"]["gp"] < 0 and weekly["delta"]["rev"] > 0):
            raise ValueError("Знак динамики P1 расходится с недельным контролем")
        result["priority"] = p1.priority(result)
        result["limits"] = ["Недоступные признаки: "+", ".join(result["unavailable"])]
        if filters["channel"]=="CL":
            result["limits"].append("Только схемы план-факта. Воронка и реклама в расчёт P1 по CL не входят.")
        if "shows" in UNAVAILABLE_FUNNEL[filters["market"]]:
            result["limits"].append("FUN-02: у WB нет общих показов. CTR и конверсии от показов не рассчитывать.")
        if None in versions:
            result["limits"].append("SALES-01: общая версия данных не подтверждена. История продаж API пересчитывается.")
        if "stock" not in detail_signals(filters):
            result["limits"].append("TMZ-01: остатки на складах маркетплейсов доступны только в срезе ЕКОМ / FBO.")
        if confirmed and validated:
            by_key = {r["key"]:r for r in offers}
            for entry in result["coverage"]["positions"]:
                r = by_key[entry["key"]]
                parts = factors({label:{k:r[k][i] for k in FIELDS}
                                 for i,label in enumerate(("previous","current"))})
                entry["factors"] = parts
                if parts.get("unit_gp",0) < 0:
                    entry["scenario"] = p1.scenario(*r["qty"],*r["gp"])
        else:
            result["limits"].append("Не подтверждена датировка возвратов: только денежные вклады")
        return dict(totals=weekly,by_scheme=by_scheme(controls),rows=14,gp_check="api_reconciled",
                    cost_note=p1.API_COST_NOTE,version_checked=None not in versions,p1=result,mtd_from=str(first),
                    plan_grain=[*(DIMS[k] for k in PLAN_KEYS),DAY],
                    **{"from":str(start),"to":str(end)})

    async def investigate(self, end_date:str, market:Market, channel:Channel, category:str="", brand:str="", item:str="",
                          cabinet:str="", mode:Literal["weekly","trend","mtd","p1"]="weekly", scheme:Scheme="") -> dict:
        """One channel per call: CL or ЕКОМ (Cyrillic). Never combine channels.
        Exclude unnamed cabinets and names starting or ending with B2B in both channels.
        CL sales: OZON/WB C&C,DBS; YD C&C,DBS,express,FBS. For mtd and p1 omit C&C and express.
        ЕКОМ: OZON FBO,FBP,FBS; WB FBO,FBP; YD DBS,FBO,FBP,FBS.
        scheme=Схема работы; omit for all allowed schemes in this channel and market.
        Confirmed closed date YYYY-MM-DD. category=ПЛАН код, item=Товар_Но.
        weekly: two weeks; trend: 84 days. mtd sums daily plans by channel × market × scheme × ПЛАН код
        through end_date. Omit category for all codes on that market. No separate plan or
        completion rate exists for a cabinet, brand or item.
        p1: one category, no detail filters; weekly, MTD, prior year and matched offer coverage.
        Always retain environment and source in the report."""
        filters = dict(market=market,channel=channel,scheme=scheme,category=category,brand=brand,item=item,cabinet=cabinet)
        plan = mode=="mtd"
        validate_filters(filters,plan or mode=="p1")
        end = date.fromisoformat(end_date)
        source = self.adapter_class.source
        if mode=="p1":
            return dict(environment=self.environment,source=source,mode=mode,filters=filters,
                        **await self.portfolio(end,filters))
        start = end.replace(day=1) if plan else end-timedelta(days=83 if mode=="trend" else 13)
        data, returns_validated = await self.read_checked(start,end,filters,plan)
        answer = report(data,start,end,filters,plan,mode=="trend",
                        include_factors=bool(item and cabinet and returns_validated))
        return {"environment":self.environment,"source":source,
                "mode":mode,"filters":filters,**answer}


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment",required=True,choices=(Analytics.environment,))
    Analytics(parser.parse_args().environment).run()
