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

HERE = Path(__file__).resolve().parent
FIELDS = {"rev":"Оборот факт API, руб", "cost":"Себестоимость факт API, руб",
          "gp":"Прибыль валовая факт API, руб", "qty":"Оборот факт API, шт"}
PLAN = {"plan_gp":"Прибыль валовая план, руб", "plan_rev":"Оборот план, руб"}
Channel = Literal["CL","ECOM"]
DIMS = {"channel":"'Справочник кабинеты'[Канал]",
        "market":"'Справочник кабинеты'[Маркетплейс]", "category":"'Справочник товар'[ПЛАН код]",
        "brand":"'Справочник товар'[Бренд]", "item":"'Справочник товар'[Товар_Но]",
        "cabinet":"'Справочник кабинеты'[Кабинет]"}
PLAN_KEYS = ("channel","market","category")
DAY = "'Календарь'[Дата]"


def daily_keys(filters, plan):
    # With no category filter MTD is a roll-up of all plan codes on this marketplace.
    return [k for k in PLAN_KEYS if filters.get(k)] if plan else ["channel"]


def validate_filters(filters, plan):
    if filters.get("channel") not in ("CL","ECOM"):
        raise ValueError("Укажите один канал: CL или ECOM")
    if not filters.get("market","").strip():
        raise ValueError("Укажите площадку")
    for k,v in filters.items():
        if not v:
            continue
        if plan and k not in PLAN_KEYS:
            raise ValueError("Отдельного плана для кабинета, схемы работы, бренда или товара нет. "
                             "План задан на день по каналу, маркетплейсу и ПЛАН коду.")
        if not v.strip() or len(v)>150 or any(ord(ch)<32 for ch in v):
            raise ValueError("Некорректный фильтр")


def dax(start, end, filters, plan):
    """All identifiers are fixed; only typed dates and escaped string literals vary."""
    validate_filters(filters,plan)
    def day(d):
        return f"DATE({d.year},{d.month},{d.day})"
    args = [DAY,*(DIMS[k] for k in daily_keys(filters,plan)),
            f"DATESBETWEEN({DAY},{day(start)},{day(end)})"]
    for k,v in filters.items():
        if v:
            args.append('TREATAS({"'+v.replace('"','""')+'"},'+DIMS[k]+')')
    fields = FIELDS | (PLAN if plan else {})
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


def table(payload, start, end, filters, plan=False):
    if payload.get("truncated") is not False:
        raise ValueError("Ответ MCP усечён или полнота неизвестна")
    def name(col):
        return col.split("[")[-1].rstrip("]")
    names = [name(col) for col in payload["columns"]]
    expected = {name(DIMS[k]):filters[k] for k in daily_keys(filters,plan)}
    required = ["Дата",*expected,*FIELDS,*(PLAN if plan else {})]
    if len(set(names))!=len(names) or set(names)!=set(required):
        raise ValueError("Схема MCP не совпадает с шаблоном")
    rows = payload["rows"]
    if len(rows)!=payload["row_count"] or len(rows)!=(end-start).days+1:
        raise ValueError("Неполный ряд. Не заменять отсутствующие дни нулями")
    clean = []
    for row in rows:
        values = dict(zip(names,row,strict=True))
        for key,value in expected.items():
            if values.pop(key)!=value:
                raise ValueError(f"{key} в ответе не соответствует запросу")
        d = date.fromisoformat(values.pop("Дата").split("T")[0])
        if any(type(x) not in (int,float) or not math.isfinite(x) for x in values.values()):
            raise ValueError("BLANK или нечисловая мера: проверьте фильтр и дату")
        clean.append({"day":d,**{k:float(v) for k,v in values.items()}})
    frame = pl.DataFrame(clean).sort("day")
    if frame["day"].to_list()!=[start+timedelta(days=i) for i in range(len(rows))]:
        raise ValueError("Дубликат или смещение дат")
    error = (frame["rev"]-frame["cost"]-frame["gp"]).abs().max()
    if error>0.010001:
        raise ValueError(f"ВП не сходится с оборотом минус себестоимость. Макс. невязка {error:.2f} ₽")
    return frame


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
    frame = table(data,start,end,filters,plan)
    result = {"from":str(start),"to":str(end),"rows":frame.height,
              "gp_check":"ok","totals":summary(frame,plan)}
    if plan:
        result["plan_grain"] = [*(DIMS[k] for k in PLAN_KEYS),DAY]
    if stats:
        result["signals"] = diagnostics(frame)
    return result


class DuckDBAdapter:
    source = "DuckDB"

    async def daily(self, start, end, filters, plan):
        import duckdb

        validate_filters(filters,plan)
        path = HERE.parent/"bench/private/shop.duckdb"
        if not path.is_file():
            raise ValueError("Нет данных: учебная база не подготовлена")
        # Match the public dimension values from bench/cube.sql, never numeric lab IDs.
        dimensions = {"brand":"'Бренд '||brand", "item":"sku::VARCHAR", "cabinet":"'Кабинет '||cab"}
        detail = [k for k in dimensions if filters[k]]
        predicates = "".join(f" AND {dimensions[k]}=?" for k in detail)
        # Derive the expected segments independently of the requested dates: one missing
        # group can otherwise disappear into a seemingly complete marketplace sum.
        scope = """SELECT g,channel,market,'P'||category AS category FROM segments
                   WHERE market=? AND channel=? AND (?='' OR 'P'||category=?)"""
        args = [filters["market"],filters["channel"],filters["category"],filters["category"]]
        if detail:
            scope += " AND g IN (SELECT DISTINCT g FROM facts WHERE true"+predicates+")"
            args.extend(filters[k] for k in detail)
        keys = daily_keys(filters,plan)
        group = ",".join(keys)
        sql = f"""
            WITH scope AS ({scope}), actual AS (
              SELECT d,{group},sum(revenue) AS rev,sum(cogs) AS cost,sum(gp) AS gp,sum(qty) AS qty
              FROM facts JOIN scope USING(g)
              WHERE d BETWEEN ? AND ? {predicates}
              GROUP BY d,{group} HAVING count(DISTINCT g)=(SELECT count(*) FROM scope)
            )
            SELECT d::VARCHAR,{group},rev,cost,gp,qty"""
        args.extend([start,end,*(filters[k] for k in detail)])
        if plan:
            # Aggregate the category plans separately, before joining to daily facts.
            sql += f""",plan_gp,plan_rev FROM actual LEFT JOIN (
                SELECT d,{group},sum(plan_gp) plan_gp,sum(plan_revenue) plan_rev
                FROM plans JOIN scope USING(g) WHERE d BETWEEN ? AND ? GROUP BY d,{group}
                HAVING count(*)=(SELECT count(*) FROM scope) AND count(DISTINCT g)=count(*)
                   AND count(plan_gp)=count(*) AND count(plan_revenue)=count(*)
            ) USING(d,{group})"""
            args.extend([start,end])
        else:
            sql += " FROM actual"
        with duckdb.connect(str(path),read_only=True,config={"threads":3,"enable_external_access":False}) as db:
            rows = db.execute(sql+" ORDER BY d",args).fetchall()
        fields = FIELDS | (PLAN if plan else {})
        return {"columns":[DAY,*(DIMS[k] for k in keys),*(f"[{k}]" for k in fields)],
                "rows":rows,"row_count":len(rows),"truncated":False}, True


class SSASAdapter:
    source = "SSAS"

    async def daily(self, start, end, filters, plan):
        path = HERE/"ssas.local.json"
        if not path.is_file():
            raise ValueError("Нет данных: SSAS не настроен")
        cfg = json.loads(path.read_text())
        if cfg.get("validated") is not True:
            raise ValueError("Нет данных: сначала подтвердите сверки SSAS")
        allowed_plans = cfg.get("validated_plan_channels",[])
        if plan and (not isinstance(allowed_plans,list) or filters["channel"] not in allowed_plans):
            raise ValueError("Нет данных: план по выбранному каналу не подтверждён")
        query = dax(start,end,filters,plan)
        env = {"SSAS_SERVER":cfg["server"],"SSAS_CATALOG":cfg["catalog"],
               "SSAS_ROW_LIMIT":"100","SSAS_QUERY_TIMEOUT":"60","PYTHONUTF8":"1"}
        env["WSLENV"] = ":".join(k+"/w" for k in env)
        params = StdioServerParameters(command=cfg["python"],args=["-m","ssas_mcp.server"],env=env)
        try:
            data = await asyncio.wait_for(fetch(params,query,100),timeout=90)
        except Exception:
            raise ValueError("Нет данных: запрос SSAS не выполнен. Проверьте подключение и карту мер.") from None
        return data, cfg.get("returns_validated") is True


ADAPTERS = {"TEST":DuckDBAdapter, "PROD":SSASAdapter}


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

    async def investigate(self, end_date:str, market:str, channel:Channel, category:str="", brand:str="", item:str="",
                          cabinet:str="", mode:Literal["weekly","trend","mtd"]="weekly") -> dict:
        """One channel per call: CL or ECOM. Never combine channels.
        Confirmed closed date YYYY-MM-DD. category=ПЛАН код, item=Товар_Но.
        weekly: two weeks; trend: 84 days. mtd sums daily plans by channel × market × ПЛАН код
        through end_date. Omit category for all codes on that market. No separate plan or
        completion rate exists for a cabinet, fulfillment scheme, brand or item.
        Always retain environment and source in the report."""
        filters = dict(market=market,channel=channel,category=category,brand=brand,item=item,cabinet=cabinet)
        plan = mode=="mtd"
        validate_filters(filters,plan)
        end = date.fromisoformat(end_date)
        start = end.replace(day=1) if plan else end-timedelta(days=83 if mode=="trend" else 13)
        data, returns_validated = await self.adapter.daily(start,end,filters,plan)
        # Never relabel a response that already carries conflicting provenance.
        source = ADAPTERS[self.environment].source
        if (self.adapter.source!=source or data.get("source",source)!=source or
                data.get("environment",self.environment)!=self.environment):
            raise ValueError("Нет данных: источник не соответствует окружению")
        answer = report(data,start,end,filters,plan,mode=="trend")
        if not plan and item and cabinet and returns_validated:
            answer["factors_rub"] = factors(answer["totals"])
        return {"environment":self.environment,"source":source,
                "mode":mode,"filters":filters,**answer}


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment",required=True,choices=ADAPTERS)
    Analytics(parser.parse_args().environment).run()
