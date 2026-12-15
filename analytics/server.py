"""Stateless, read-only MCP for aggregate sales analysis. No raw tables in tool output."""
from datetime import date, timedelta
import json
import math
import sys
from decimal import Decimal
from pathlib import Path
from typing import Literal

import polars as pl
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP

HERE = Path(__file__).resolve().parent
if __name__=="__main__":
    sys.path.insert(0,str(HERE.parent))
mcp = FastMCP("analytics", log_level="WARNING")
FIELDS = {"rev":"Оборот факт API, руб", "cost":"Себестоимость факт API, руб",
          "gp":"Прибыль валовая факт API, руб", "qty":"Оборот факт API, шт"}
PLAN = {"plan_gp":"Прибыль валовая план, руб", "plan_rev":"Оборот план, руб"}
DIMS = {"market":"'Справочник кабинеты'[Маркетплейс]", "category":"'Справочник товар'[ПЛАН код]",
        "brand":"'Справочник товар'[Бренд]", "item":"'Справочник товар'[Товар_Но]",
        "cabinet":"'Справочник кабинеты'[Кабинет]"}


def dax(start, end, filters, plan):
    """All identifiers are fixed; only typed dates and escaped string literals vary."""
    def day(d):
        return f"DATE({d.year},{d.month},{d.day})"
    args = ["'Календарь'[Дата]", f"DATESBETWEEN('Календарь'[Дата],{day(start)},{day(end)})"]
    for k,v in filters.items():
        if not v:
            continue
        if plan and k not in ("market","category"):
            raise ValueError("План недоступен на этом уровне")
        if len(v)>150 or any(ord(ch)<32 for ch in v):
            raise ValueError("Некорректный фильтр")
        args.append('TREATAS({"'+v.replace('"','""')+'"},'+DIMS[k]+')')
    fields = FIELDS | (PLAN if plan else {})
    args.extend(f'"{alias}", [{measure}]' for alias,measure in fields.items())
    return "EVALUATE SUMMARIZECOLUMNS(\n"+",\n".join(args)+"\n) ORDER BY 'Календарь'[Дата]"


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


def table(payload, start, end, plan=False):
    if payload.get("truncated") is not False:
        raise ValueError("Ответ MCP усечён или полнота неизвестна")
    names = [col.split("[")[-1].rstrip("]") for col in payload["columns"]]
    required = ["Дата",*FIELDS,*(PLAN if plan else {})]
    if len(set(names))!=len(names) or set(names)!=set(required):
        raise ValueError("Схема MCP не совпадает с шаблоном")
    rows = payload["rows"]
    if len(rows)!=payload["row_count"] or len(rows)!=(end-start).days+1:
        raise ValueError("Неполный ряд. Не заменять отсутствующие дни нулями")
    clean = []
    for row in rows:
        values = dict(zip(names,row,strict=True))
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


def report(data,start,end,plan,stats):
    frame = table(data,start,end,plan)
    result = {"from":str(start),"to":str(end),"rows":frame.height,
              "gp_check":"ok","totals":summary(frame,plan)}
    if stats:
        result["signals"] = diagnostics(frame)
    return result


@mcp.tool()
def demo(group:int, stats:bool=True,
         view:Literal["trend","summary","sku","cab","warehouse","daily","year","finance","traffic","ads","balance","inventory","funnel","bim","catalog"]="trend",
         sku:int=0,cab:int=0,brand:int=0,dimensions:list[str]|None=None,measures:list[str]|None=None) -> dict:
    """Synthetic DuckDB only. Groups 31..40: summary (default) or daily only. Groups 1..30:
    catalog: exact BIM identifiers. bim: use dimensions and measures from catalog within group.
    trend: 84 days for group; sku: Товар_Но; inventory/funnel: one Товар_Но.
    finance/traffic/ads/balance: weekly BIM measures, fractions; optional sku/cab/brand filters.
    Week 0: 1–7 June 2026, 1: 8–14 June 2026. year: 364 days earlier."""
    import duckdb
    if not 1<=group<=40:
        raise ValueError("group=1..40")
    if view!="bim" and (dimensions or measures):
        raise ValueError("Именованные запросы требуют view=bim")
    if view=="catalog":
        from bench.server import bim_catalog
        return {"source":"DEMO",**bim_catalog()}
    if view=="bim":
        if group>30:
            raise ValueError("Для отдельных портфелей 31–40 используй summary или daily")
        from bench.server import bim_query, rows as query_rows
        from bench.bim_names import named_row
        scope, = query_rows("SELECT market,category FROM segments WHERE g=?",[group])
        filters = named_row(scope|{k:v for k,v in dict(sku=sku,cab=cab,brand=brand).items() if v})
        return {"source":"DEMO","group":group,"filters":filters,
                "result":bim_query(dimensions or [],measures or [],filters)}
    if group>30 and view=="trend":
        view="summary"
    if view!="trend":
        from bench.server import bim_detail
        from bench.bim_names import named_row
        filters = named_row({k:v for k,v in dict(sku=sku,cab=cab,brand=brand).items() if v})
        return {"source":"DEMO","group":group,"view":view,"filters":filters,
                "result":bim_detail(group,view,sku,cab,brand)}
    if sku or cab or brand:
        raise ValueError("trend доступен только на уровне группы")
    end = date(2026,6,14)
    start = end-timedelta(days=83)
    with duckdb.connect(str(HERE.parent/"bench/private/shop.duckdb"),read_only=True) as db:
        rows = db.execute("""SELECT strftime(d,'%Y-%m-%d'),SUM(revenue),SUM(cogs),SUM(gp),SUM(qty)
                             FROM facts WHERE g=? AND d BETWEEN ? AND ? GROUP BY d""",
                          [group,start,end]).fetchall()
    data = {"columns":["Календарь[Дата]",*[f"[{k}]" for k in FIELDS]],
            "rows":rows,"row_count":len(rows),"truncated":False}
    return {"source":"DEMO","group":group,"measures":FIELDS,**report(data,start,end,False,stats)}


@mcp.tool()
async def investigate(end_date:str,market:str,category:str="",brand:str="",item:str="",cabinet:str="",
                      mode:Literal["weekly","trend","mtd"]="weekly") -> dict:
    """SSAS only. Confirmed closed date YYYY-MM-DD. category=ПЛАН код, item=Товар_Но.
    weekly: two weeks; trend: 84 days; mtd: daily plans, no item/brand/cabinet filters."""
    import asyncio
    path = HERE/"ssas.local.json"
    if not path.exists():
        raise ValueError("SSAS не настроен. Подмена демонстрационными данными запрещена.")
    cfg = json.loads(path.read_text())
    if cfg.get("validated") is not True or not market.strip():
        raise ValueError("Сначала подтвердите сверки и укажите площадку")
    end = date.fromisoformat(end_date)
    plan = mode=="mtd"
    start = end.replace(day=1) if plan else end-timedelta(days=83 if mode=="trend" else 13)
    filters = dict(market=market,category=category,brand=brand,item=item,cabinet=cabinet)
    query = dax(start,end,filters,plan)
    env = {"SSAS_SERVER":cfg["server"],"SSAS_CATALOG":cfg["catalog"],
           "SSAS_ROW_LIMIT":"100","SSAS_QUERY_TIMEOUT":"60","PYTHONUTF8":"1"}
    # WSLENV forwards only these variables to the Windows MCP process.
    env["WSLENV"] = ":".join(k+"/w" for k in env)
    params = StdioServerParameters(command=cfg["python"],args=["-m","ssas_mcp.server"],env=env)
    data = await asyncio.wait_for(fetch(params,query,100),timeout=90)
    answer = report(data,start,end,plan,mode=="trend")
    if not plan and item and cabinet and cfg.get("returns_validated") is True:
        answer["factors_rub"] = factors(answer["totals"])
    return {"source":"SSAS","mode":mode,"filters":filters,**answer}


if __name__=="__main__":
    mcp.run()
