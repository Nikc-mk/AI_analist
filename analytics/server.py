"""One read-only MCP contract. The process, never the caller, selects the adapter."""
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
    from .scope import Channel, Market, Scheme, allowed_schemes
else:
    import p1
    from scope import Channel, Market, Scheme, allowed_schemes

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
    schemes = allowed_schemes(filters.get("channel"),filters.get("market"),filters.get("scheme",""))
    for k,v in filters.items():
        if k not in DIMS:
            raise ValueError("Некорректный фильтр")
        if not v:
            continue
        if plan and k not in PLAN_KEYS:
            raise ValueError("Отдельного плана для кабинета, бренда или товара нет. "
                             "План задан на день по каналу, маркетплейсу, схеме работы и ПЛАН коду.")
        if not v.strip() or len(v)>150 or any(ord(ch)<32 for ch in v):
            raise ValueError("Некорректный фильтр")
    return schemes


DETAIL_KEYS = (*PLAN_KEYS,"item","cabinet")
SIGNALS = {"shows":"Воронка показы","clicks":"Переходы в карточку","carts":"Добавили в корзину",
           "orders":"Оборот созданный API, шт","stock":"ТМЗ свободный на конец периода, шт",
           "transit":"ТМЗ транзит на конец периода, шт","ads":"Расходы по РК"}


def dax(start, end, filters, plan, split=False, signals=False):
    """All identifiers are fixed; only typed dates and escaped string literals vary."""
    schemes = validate_filters(filters,plan)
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
    fields = FIELDS | (PLAN if plan else {})
    if split and signals:
        fields.update(SIGNALS)
    args.extend(f'"{alias}", [{measure}]' for alias,measure in fields.items())
    return "EVALUATE SUMMARIZECOLUMNS(\n"+",\n".join(args)+f"\n) ORDER BY {DAY}"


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


def daily_rows(payload, start, end, filters, plan=False):
    schemes = validate_filters(filters,plan)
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
    frame = pl.DataFrame(clean)
    error = (frame["rev"]-frame["cost"]-frame["gp"]).abs().max()
    if error>0.010001:
        raise ValueError(f"ВП не сходится с оборотом минус себестоимость. Макс. невязка {error:.2f} ₽")
    return frame


def rollup(frame):
    return frame.drop("scheme").group_by("day").sum().sort("day")


def table(payload, start, end, filters, plan=False):
    return rollup(daily_rows(payload,start,end,filters,plan))


def by_scheme(frame, plan=False):
    """Keep local gaps visible even if a different scheme beats its target."""
    return {s:summary(rollup(frame.filter(pl.col("scheme")==s)),plan)
            for s in sorted(set(frame["scheme"]))}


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
    before, after = total(frame[-14:-7]),total(frame[-7:])
    return {"previous":before,"current":after,
            "delta":{k:round(after[k]-before[k],2) for k in FIELDS}}


def factors(totals):
    """Single comparable item only, after validating how returns are recognised."""
    a,b = [{k:Decimal(str(v)) for k,v in totals[key].items()} for key in ("previous","current")]
    q0,q1 = a["qty"],b["qty"]
    if min(q0,q1)<=0:
        return {"status":"Нет положительных количеств в обоих периодах"}
    volume = (q1-q0)*(a["rev"]-a["cost"])/q0
    price = b["rev"]-q1*a["rev"]/q0
    cost = q1*a["cost"]/q0-b["cost"]
    out = {k:round(v,2) for k,v in dict(volume=volume,price=price,cost=cost).items()}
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
    changes = frame.select("gp","qty","rev","cost").to_numpy()
    diff = changes[7:]-changes[:-7]
    anomalies = []
    if np.any(np.ptp(diff,axis=0)>1e-6):
        scores = IForest(n_estimators=64,random_state=42,n_jobs=1).fit(diff).decision_scores_
        anomalies = [str(frame["day"][int(i)+7]) for i in np.argsort(-scores)[:3]
                     if scores[i]>np.median(scores)]
    return {"trend_gp_rub_per_day":round(float(model.params[1]),2),
            "level_shift_candidates":[str(frame["day"][int(i)]) for i in cuts[-5:]],
            "unusual_weekly_changes":anomalies,"note":"Сигналы для проверки, не доказательство причин."}


def report(data,start,end,filters,plan,stats):
    checked = daily_rows(data,start,end,filters,plan)
    frame = rollup(checked)
    result = {"from":str(start),"to":str(end),"rows":frame.height,
              "gp_check":"ok","totals":summary(frame,plan),"by_scheme":by_scheme(checked,plan)}
    if plan:
        result["plan_grain"] = [*(DIMS[k] for k in PLAN_KEYS),DAY]
    if stats:
        result["signals"] = diagnostics(frame)
    return result


class DuckDBAdapter:
    source = "DuckDB"

    async def daily(self, start, end, filters, plan, split=False):
        import duckdb

        schemes = validate_filters(filters,plan)
        path = HERE.parent/"bench/private/shop.duckdb"
        if not path.is_file():
            raise ValueError("Нет данных: учебная база не подготовлена")
        # Match the public dimension values from bench/cube.sql, never numeric lab IDs.
        dimensions = {"brand":"'Бренд '||brand", "item":"sku::VARCHAR", "cabinet":"'Кабинет '||cab"}
        detail = [k for k in dimensions if filters[k]]
        predicates = "".join(f" AND {dimensions[k]}=?" for k in detail)
        # Derive the expected segments independently of the requested dates: one missing
        # group can otherwise disappear into a seemingly complete marketplace sum.
        scope = """SELECT g,channel,market,scheme,'P'||category AS category FROM segments
                   WHERE market=? AND channel=? AND scheme IN ? AND (?='' OR 'P'||category=?)"""
        args = [filters["market"],filters["channel"],list(schemes),filters["category"],filters["category"]]
        if detail:
            scope += " AND g IN (SELECT DISTINCT g FROM facts WHERE true"+predicates+")"
            args.extend(filters[k] for k in detail)
        keys = DETAIL_KEYS if split else daily_keys(filters,plan)
        group = ",".join(keys)
        dimensions_sql = group
        fields = FIELDS | (PLAN if plan else {})
        extra = ""
        if split:
            if plan or not filters["category"]:
                raise ValueError("Детализация только по факту категории")
            dimensions_sql = "channel,market,scheme,category,sku::VARCHAR AS item,'Кабинет '||cab AS cabinet"
            fields.update(SIGNALS,refunds="стенд: возвраты")
            extra = """,sum(impressions) AS shows,sum(visits) AS clicks,sum(baskets) AS carts,
                        sum(created) AS orders,sum(stock) AS stock,sum(transit) AS transit,
                        sum(ad_cost) AS ads,sum(refunds) AS refunds"""
        coverage = "" if split else """
              QUALIFY sum(count(DISTINCT g)) OVER (PARTITION BY d)=(SELECT count(*) FROM scope)"""
        sql = f"""
            WITH scope AS ({scope}), actual AS (
              SELECT d,{dimensions_sql},sum(revenue) AS rev,sum(cogs) AS cost,sum(gp) AS gp,sum(qty) AS qty
                     {extra}
              FROM {"offer_day" if split else "facts"} JOIN scope USING(g)
              WHERE d BETWEEN ? AND ? AND fulfillment=scheme {predicates}
              GROUP BY {"ALL" if split else "d,"+group} {coverage}
            )
            SELECT d::VARCHAR,{group},rev,cost,gp,qty"""
        args.extend([start,end,*(filters[k] for k in detail)])
        if plan:
            # One daily plan per segment, joined only after aggregating the cabinets.
            sql += f""",plan_gp,plan_rev FROM actual LEFT JOIN (
                SELECT d,{group},plan_gp,plan_revenue AS plan_rev
                FROM plans JOIN scope USING(g) WHERE d BETWEEN ? AND ?
            ) USING(d,{group})"""
            args.extend([start,end])
        else:
            sql += "".join(","+k for k in fields if k not in FIELDS)+" FROM actual"
        with duckdb.connect(str(path),read_only=True,config={"threads":3,"enable_external_access":False}) as db:
            rows = db.execute(sql+" ORDER BY d",args).fetchall()
        return {"columns":[DAY,*(DIMS[k] for k in keys),*(f"[{k}]" for k in fields)],
                "rows":rows,"row_count":len(rows),"truncated":False}, True


class SSASAdapter:
    source = "SSAS"

    async def daily(self, start, end, filters, plan, split=False):
        path = HERE/"ssas.local.json"
        if not path.is_file():
            raise ValueError("Нет данных: SSAS не настроен")
        cfg = json.loads(path.read_text())
        if cfg.get("validated") is not True:
            raise ValueError("Нет данных: сначала подтвердите сверки SSAS")
        allowed_plans = cfg.get("validated_plan_channels",[])
        if plan and (not isinstance(allowed_plans,list) or filters["channel"] not in allowed_plans):
            raise ValueError("Нет данных: план по выбранному каналу не подтверждён")
        query = dax(start,end,filters,plan,split,cfg.get("signals_validated") is True)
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


ADAPTERS = {"TEST":DuckDBAdapter, "PROD":SSASAdapter}


def matched_offers(payload, filters, controls):
    """Reject partial/duplicate offers. Compare each day's four measures to control totals."""
    names = [c.split("[")[-1].rstrip("]") for c in payload["columns"]]
    dim = {k:DIMS[k].split("[")[-1].rstrip("]") for k in DETAIL_KEYS}
    fixed = {"Дата",*dim.values(),*FIELDS}
    extra = set(names)-fixed
    if (payload.get("truncated") is not False or len(payload["rows"]) != payload.get("row_count")
            or len(set(names)) != len(names) or not fixed.issubset(names)
            or extra not in (set(),set(SIGNALS),set(SIGNALS)|{"refunds"})):
        raise ValueError("Неполная или неожиданная детализация")
    days = {d:i for i,d in enumerate(sorted(set(controls["day"])))}
    checks = {(r["day"],r["scheme"]):{k:r[k] for k in FIELDS} for r in controls.to_dicts()}
    offers = {}
    seen = set()
    for raw in payload["rows"]:
        r = dict(zip(names,raw,strict=True))
        if any(filters.get(k) and r[dim[k]] != filters[k] for k in PLAN_KEYS):
            raise ValueError("Смена границ детализации")
        d = date.fromisoformat(r["Дата"].split("T")[0])
        scheme = r[dim["scheme"]]
        if (d,scheme) not in checks:
            raise ValueError("Схема работы или дата вне контрольного среза")
        day = days[d]
        item,cab = r[dim["item"]],r[dim["cabinet"]]
        if not item or not cab or (day,scheme,item,cab) in seen:
            raise ValueError("Дубликат или пропуск в детализации")
        seen.add((day,scheme,item,cab))
        if any(type(r[k]) not in (int,float) or not math.isfinite(r[k]) for k in (*FIELDS,*extra)):
            raise ValueError("BLANK в детализации")
        if abs(r["rev"]-r["cost"]-r["gp"]) > .010001:
            raise ValueError("ВП позиции не сходится")
        entry = offers.setdefault((scheme,item,cab),dict(key=f"{scheme} / {item} / {cab}",sku=item,cab=cab,
            channel=filters["channel"],market=filters["market"],scheme=scheme,**{k:[0,0] for k in FIELDS}))
        for k in FIELDS:
            entry[k][day//7] += r[k]
            checks[d,scheme][k] -= r[k]
        for k in extra:
            pair = entry.setdefault(k,[0,0])
            if k in ("stock","transit"):
                if day%7==6:
                    pair[day//7] = r[k]
            else:
                pair[day//7] += r[k]
        if "stock" in extra:
            entry.setdefault("empty",[0,0])[day//7] += r["stock"]==0
    if not offers or len(seen) != len(days)*len(offers):
        raise ValueError("Нет ежедневных значений для части позиций; отсутствие строки не ноль")
    if any(abs(v) > .010001 for row in checks.values() for v in row.values()):
        raise ValueError("Детализация не совпадает с дневным контролем")
    return [offers[key] for key in sorted(offers)]


class Analytics(FastMCP):
    def __init__(self, environment):
        if environment not in ADAPTERS:
            raise ValueError("Укажите окружение TEST или PROD")
        super().__init__("analytics", log_level="WARNING")
        self.environment = environment
        self.adapter = ADAPTERS[environment]()
        self.add_tool(self.investigate)

    async def call_tool(self, name, arguments):
        # FastMCP otherwise silently ignores unknown fields (including old demo selectors).
        if arguments.keys() - (DIMS.keys() | {"mode","end_date"}):
            raise ValueError("Неизвестный параметр analytics_investigate")
        return await super().call_tool(name, arguments)

    async def read_checked(self, *args):
        data, confirmed = await self.adapter.daily(*args)
        source = ADAPTERS[self.environment].source
        if (self.adapter.source!=source or data.get("source",source)!=source or
                data.get("environment",self.environment)!=self.environment):
            raise ValueError("Нет данных: источник не соответствует окружению")
        return data,confirmed

    async def portfolio(self, end, filters):
        if not filters["category"]:
            raise ValueError("Для P1 укажите один ПЛАН код")
        start = end-timedelta(days=13)
        first = end.replace(day=1)
        offset = timedelta(days=364)
        plan,_ = await self.read_checked(first,end,filters,True)
        data,confirmed = await self.read_checked(start,end,filters,False)
        history,_ = await self.read_checked(start-offset,end-offset,filters,False)
        split,validated = await self.read_checked(start,end,filters,False,True)
        controls = daily_rows(data,start,end,filters)
        current = rollup(controls)
        weekly = summary(current)
        prior = daily_rows(history,start-offset,end-offset,filters)
        if set(prior["scheme"])!=set(controls["scheme"]):
            raise ValueError("Разный охват схем работы в текущем и прошлом году")
        year = summary(rollup(prior))
        planned = daily_rows(plan,first,end,filters,True)
        month = rollup(planned)
        overlap = max(first,start)
        def comparable(frame):
            return {(r["day"],r["scheme"]):r for r in frame.to_dicts() if r["day"]>=overlap}
        a,b = comparable(planned),comparable(controls)
        if a.keys()!=b.keys() or any(abs(a[key][k]-b[key][k]) > .010001 for key in a for k in FIELDS):
            raise ValueError("Факт MTD и недель не совпадает")
        totals = summary(month,True)
        def bridge(t):
            return p1.plan_bridge(t["gp"],t["rev"],t["plan_gp"],t["plan_rev"])
        mtd = bridge(totals)
        scheme_plans = {s:bridge(t) for s,t in by_scheme(planned,True).items()}
        offers = matched_offers(split,filters,controls)
        result = p1.financial(filters["channel"],[weekly[k]["gp"] for k in ("previous","current")],
                              offers,mtd,[year[k]["gp"] for k in ("previous","current")],scheme_plans)
        result["priority"] = p1.priority(result)
        result["limits"] = ["Недоступные признаки: "+", ".join(result["unavailable"])]
        if confirmed and validated:
            by_key = {r["key"]:r for r in offers}
            for entry in result["coverage"]["positions"]:
                r = by_key[entry["key"]]
                parts = factors({label:{k:r[k][i] for k in FIELDS}
                                 for i,label in enumerate(("previous","current"))})
                entry["factors"] = parts
                if parts.get("price",0) < 0 or parts.get("cost",0) < 0:
                    entry["scenario"] = p1.scenario(*r["qty"],*r["gp"],r["cost"][1])
        else:
            result["limits"].append("Не подтверждена датировка возвратов: только денежные вклады")
        return dict(totals=weekly,by_scheme=by_scheme(controls),rows=14,gp_check="ok",p1=result,mtd_from=str(first),
                    plan_grain=[*(DIMS[k] for k in PLAN_KEYS),DAY],
                    **{"from":str(start),"to":str(end)})

    async def investigate(self, end_date:str, market:Market, channel:Channel, category:str="", brand:str="", item:str="",
                          cabinet:str="", mode:Literal["weekly","trend","mtd","p1"]="weekly", scheme:Scheme="") -> dict:
        """One channel per call: CL or ЕКОМ (Cyrillic). Never combine channels.
        CL: OZON/WB DBS; YD DBS,FBS. ЕКОМ: OZON FBO,FBP,FBS; WB FBO,FBP; YD DBS,FBO,FBP,FBS.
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
        source = ADAPTERS[self.environment].source
        if mode=="p1":
            return dict(environment=self.environment,source=source,mode=mode,filters=filters,
                        **await self.portfolio(end,filters))
        start = end.replace(day=1) if plan else end-timedelta(days=83 if mode=="trend" else 13)
        data, returns_validated = await self.read_checked(start,end,filters,plan)
        answer = report(data,start,end,filters,plan,mode=="trend")
        if not plan and item and cabinet and returns_validated:
            answer["factors_rub"] = factors(answer["totals"])
        return {"environment":self.environment,"source":source,
                "mode":mode,"filters":filters,**answer}


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment",required=True,choices=ADAPTERS)
    Analytics(parser.parse_args().environment).run()
