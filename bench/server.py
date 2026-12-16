"""Restricted analytical MCP: no arbitrary SQL, files, answer key or network."""
from pathlib import Path
from typing import Literal

import duckdb
if __package__:
    from . import advanced
    from .bim_names import Channel, DIMENSIONS, MEASURES, PLAN_SCOPE, named_row, query
    from .measures import weekly
else:
    import advanced
    from bim_names import Channel, DIMENSIONS, MEASURES, PLAN_SCOPE, named_row, query
    from measures import weekly
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("lab", log_level="WARNING")
DB = Path(__file__).parent/"private/shop.duckdb"


def rows(sql, args=()):
    with duckdb.connect(str(DB), read_only=True, config={"threads":3,"enable_external_access":False}) as db:
        cursor = db.execute(sql, args)
        names = [col[0] for col in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


@mcp.tool()
def scan(complex_cases:bool=False) -> list[dict]:
    """Compact exam protocol. g = Канал × Маркетплейс × Схема работы × ПЛАН код. Use bim_scan for original names."""
    if complex_cases:
        return advanced.scan(rows)
    result = rows("""
    WITH weekly AS (
      SELECT g,cab,sku,sum(gp) FILTER(age>=7) a,sum(gp) FILTER(age<7) b,
             count(DISTINCT d) FILTER(age<7) AS day_count,
             sum(revenue) FILTER(age<7) - sum(revenue) FILTER(age>=7) dr
        FROM facts WHERE age<14 AND g BETWEEN 1 AND 30 GROUP BY g,cab,sku
    ), p AS (SELECT g,sum(plan_gp) plan FROM plans
        WHERE d BETWEEN DATE '2026-06-01' AND DATE '2026-06-14' GROUP BY g
        HAVING count(*)=14 AND count(plan_gp)=14 AND count(plan_revenue)=14)
    SELECT g,market,channel,scheme,category,min(day_count) AS day_count,sum(a) gp0,sum(b) gp1,
           sum(b-a) delta,sum(dr) revenue_change,plan-sum(a+b) gap_mtd,
           min(b) worst_offer_gp,min(b-a) worst_offer_delta
    FROM weekly JOIN segments USING(g) LEFT JOIN p USING(g)
    GROUP BY g,market,channel,scheme,category,plan ORDER BY g
    """)
    if any(r["gap_mtd"] is None for r in result):
        raise ValueError("Нет полного дневного плана для всех групп")
    return result


View = Literal["summary","sku","cab","brand","manager","warehouse","daily","year","inventory","funnel",
               "finance","traffic","ads","balance","drivers","terms","offers","returns","rating"]


def diagnostics(g, sku, view):
    # Separate pools in the simulator. Check every offer before combining snapshots.
    days = rows("""
        WITH offers AS (
          SELECT *, count(*) OVER (PARTITION BY sku,cab,warehouse) n,
                    count(DISTINCT d) OVER (PARTITION BY sku,cab,warehouse) nd
          FROM offer_day WHERE g=? AND sku=? AND age BETWEEN 0 AND 13
        )
        SELECT d, min(n) n_min,max(n) n_max,min(nd) dates,
               sum(stock) stock, sum(impressions) impressions, sum(units) units,
               sum(refunds) refunds, sum(qty) qty, sum(gp) gp,
               sum(visits) clicks,sum(baskets) carts,sum(created) orders,
               sum(created_amount) ordered_rub,sum(revenue) revenue,
               sum(physical) physical,sum(transit) transit
        FROM offers GROUP BY d ORDER BY d
    """,[g,sku])
    if len(days)!=14 or any(d["n_min"]!=14 or d["n_max"]!=14 or d["dates"]!=14 for d in days):
        raise ValueError("Нужны один SKU и 14 дней по каждому предложению")
    result = []
    for week in (0,1):
        part = days[week*7:week*7+7]
        totals = {k:sum(d[k] for d in part) for k in ("impressions","units","refunds","qty","gp")}
        zero = [str(d["d"]) for d in part if d["stock"]==0]
        item = dict(week=week,zero_stock_days=len(zero),units=totals["units"])
        if view=="inventory":
            item.update(closing_stock=part[-1]["stock"],zero_dates=zero,
                        physical=part[-1]["physical"],transit=part[-1]["transit"])
            if week and not result[0]["zero_stock_days"] and base_qty>0 and base_gp>0:
                # Matched weekdays; scenario only, not a measured loss.
                unmet = sum(max(0,days[i]["qty"]-d["qty"]) for i,d in enumerate(part)
                            if d["stock"]==0 and d["units"]==0)
                item["potential_gp_rub"] = round(unmet*base_gp/base_qty,2)
            base_qty,base_gp = totals["qty"],totals["gp"]
        else:
            totals.update({k:sum(d[k] for d in part) for k in ("clicks","carts","orders","ordered_rub","revenue")})
            def pct(a,b):
                return round(100*totals[a]/totals[b],4) if totals[b] else None
            item.update(totals,sales_per_impression_pct=pct("units","impressions"),
                        click_ctr_pct=pct("clicks","impressions"),cube_ctr_pct=pct("carts","impressions"),
                        cart_per_click_pct=pct("carts","clicks"),order_per_cart_pct=pct("orders","carts"),
                        order_per_impression_pct=pct("orders","impressions"),buyout_rub_pct=pct("revenue","ordered_rub"))
        result.append(item)
    return result


@mcp.tool()
def detail(g: int, view: View = "summary", sku: int = 0, cab: int = 0, brand: int = 0) -> list[dict]:
    """Compare weeks (0=01–07, 1=08–14 June 2026). Groups 31..40: summary, daily,
    offers, inventory, funnel, ads, returns or rating.
    Groups 1..30: year: same weekdays 364 days earlier. drivers: cohorts of changed offers
    grouped by prior gross margin/unit, price and cost change; only complete weeks.
    daily: last 14 days, including daily plans only without SKU filter. Other views: top 6 by absolute change, not total.
    inventory and funnel require a single sku. inventory: zero days across pools, potential GP
    scenario using prior weekdays. funnel: clicks, carts, orders, sales, returns; _pct is 0–100.
    finance, traffic, ads, balance: weekly BIM labels, ratios as fractions. Only these support
    optional cab and brand filters. Plan is null below group. Cube CTR = carts/shows.
    stock is closing balance. Optional sku=0 means all. summary includes category plans only without SKU filter."""
    if not 1 <= g <= 40 or not 0 <= sku <= 1000:
        raise ValueError("g=1..40, sku=0..1000")
    if g>30:
        if cab or brand:
            raise ValueError("Группы 31–40: только фильтр sku")
        return advanced.detail(rows,g,view,sku)
    if view in ("finance","traffic","ads","balance"):
        return weekly(rows,g,sku,view,cab,brand)
    if cab or brand:
        raise ValueError("cab и brand только для finance, traffic, ads, balance")
    if view=="terms":
        if not sku:
            raise ValueError("Укажи sku")
        # End-week terms for the most adversely affected offer; no averaging between cabinets.
        return rows("""WITH chosen AS (
            SELECT cab,sum(if(age<7,gp,-gp)) dg FROM facts
            WHERE g=? AND sku=? AND age<14 GROUP BY cab ORDER BY dg,cab LIMIT 1)
            SELECT age,sku,cab,price,unit_cost FROM facts JOIN chosen USING(cab)
            WHERE g=? AND sku=? AND age IN (0,7) ORDER BY age DESC""",[g,sku,g,sku])
    if view=="drivers":
        return rows("""WITH offers AS (
            SELECT sku,cab,sum(units) FILTER(age>=7) q0,sum(units) FILTER(age<7) q1,
                sum(refunds) FILTER(age<7) returned, max(price-unit_cost) FILTER(age>=7) margin0,
                max(price) FILTER(age<7)-max(price) FILTER(age>=7) dp,
                max(unit_cost) FILTER(age<7)-max(unit_cost) FILTER(age>=7) dc,
                sum(if(age<7,gp,-gp)) change_gp
            FROM facts WHERE g=? AND age<14 AND (?=0 OR sku=?) GROUP BY sku,cab
            HAVING count(distinct d)=14
        )
        SELECT margin0,dp,dc,sum(q0) units0,sum(q1) units1,sum(returned) refunds,
               arg_min(sku,struct_pack(change_gp,sku)) worst_sku
        FROM offers WHERE q0!=q1 OR returned>0 OR dp!=0 OR dc!=0
        GROUP BY margin0,dp,dc ORDER BY margin0,dp,dc""",[g,sku,sku])
    if view in ("inventory","funnel"):
        return diagnostics(g,sku,view)
    dims = {"summary":"", "year":"", "sku":"sku,", "cab":"cab,fulfillment,",
            "brand":"brand,", "manager":"manager,", "warehouse":"warehouse,fulfillment,"}
    offset = 364 if view=="year" else 0
    where = "g=? AND age BETWEEN ? AND ? AND (?=0 OR sku=?)"
    args = [g,offset,offset+13,sku,sku]
    if view=="daily":
        actual = f"""SELECT d,sum(gp) gp,sum(revenue) revenue,
            sum(qty) qty,sum(refunds) refunds,sum(stock) stock,sum(impressions) AS impressions
            FROM facts WHERE {where} GROUP BY d"""
        if sku:
            return rows(f"SELECT d::VARCHAR day_id,* EXCLUDE(d) FROM ({actual}) ORDER BY d",args)
        # Compare whole-scope daily totals only. Keep the plan visible even on missing sales days.
        return rows(f"""WITH actual AS ({actual})
            SELECT d::VARCHAR day_id,channel,market,scheme,category,gp,revenue,qty,refunds,stock,
                   impressions,plan_gp,plan_revenue
            FROM calendar CROSS JOIN (SELECT * FROM segments WHERE g=?) s
            LEFT JOIN actual USING(d) LEFT JOIN plans USING(d,g)
            WHERE age BETWEEN 0 AND 13 ORDER BY d""",[*args,g])
    fields = []
    for k, op in enumerate([">=","<"]):
        condition = f"age{op}{offset+7}"
        for field in ("gp","revenue","cogs","units","refunds","qty","impressions"):
            fields.append(f"sum({field}) FILTER({condition}) {field}{k}")
        fields.append(f"sum(stock) FILTER(age={offset+7*(1-k)}) stock{k}")
        fields.append(f"count(distinct d) FILTER({condition}) days{k}")
    result = rows(f"""WITH t AS (SELECT {dims[view]} {','.join(fields)}
        FROM facts WHERE {where} GROUP BY ALL)
        SELECT *,gp1-gp0 delta FROM t ORDER BY abs(gp1-gp0) DESC,1 LIMIT 6""",args)
    if view=="summary" and not sku and result:
        target = rows("""SELECT sum(plan_gp) plan_gp_mtd,sum(plan_revenue) plan_revenue_mtd
             FROM plans WHERE g=? AND d BETWEEN DATE '2026-06-01' AND DATE '2026-06-14'
             HAVING count(*)=14 AND count(plan_gp)=14 AND count(plan_revenue)=14""",[g])
        if not target:
            raise ValueError("Нет полного дневного плана группы")
        result[0].update(target[0])
    return result


@mcp.tool()
def offer_weeks(g:int, channel:Channel) -> list[dict]:
    """Full weekly offer ledger for synthetic P1. No top-N, plan or answer labels."""
    if not 1 <= g <= 30:
        raise ValueError("Ожидалась базовая группа")
    return rows("""SELECT channel,market,sku,cab,fulfillment AS scheme,(age<7)::INT AS week_id,
        count(*) AS records,count(DISTINCT d) AS days_loaded,sum(revenue) AS rev,sum(cogs) AS cost,
        sum(gp) AS gp,sum(units) AS units,sum(refunds) AS refunds,avg(price) AS price,sum(ad_cost) AS ads,
        avg(unit_cost) AS unit_cost, sum(impressions) AS shows,sum(visits) AS clicks,
        sum(baskets) AS carts,sum(created) AS orders,last(stock ORDER BY d) AS stock,
        last(transit ORDER BY d) AS transit,count(*) FILTER(stock=0) AS empty
        FROM offer_day JOIN segments USING(g)
        WHERE g=? AND channel=? AND age BETWEEN 0 AND 13
        GROUP BY ALL ORDER BY sku,cab,week_id""",[g,channel])


@mcp.tool()
def bim_catalog() -> dict[str,list[str]]:
    """Допустимые имена полей и мер для bim_query."""
    return dict(dimensions=sorted(DIMENSIONS),measures=sorted(MEASURES),plan_scope=sorted(PLAN_SCOPE))


@mcp.tool()
def bim_query(dimensions:list[str], measures:list[str], filters:dict[str,str]|None=None) -> list[dict]:
    """Срез за недели 01–07 и 08–14 июня 2026. Только имена из bim_catalog.
    Например, dimensions=["'Справочник товар'[ПЛАН код]"], measures=["Прибыль валовая факт API, руб"],
    filters={"'Справочник кабинеты'[Маркетплейс]":"WB"}. Канал: CL и ЕКОМ всегда раздельно.
    Дневные планы по схемам работы и ПЛАН кодам. Для разбивки добавь срез «Схема работы». Нет плана кабинета.
    Проценты — доли. Лимит 500 строк."""
    return query(rows,dimensions,measures,filters)


@mcp.tool()
def bim_scan(complex_cases:bool=False) -> list[dict]:
    """Сигналы по Канал × Маркетплейс × Схема работы × ПЛАН код. Периоды 0/1: 01–07 и 08–14 июня 2026."""
    return [named_row(r,complex_cases) for r in scan(complex_cases)]


@mcp.tool()
def bim_detail(g:int, view:View="summary", sku:int=0, cab:int=0, brand:int=0) -> list[dict]:
    """Имена BIM. g = ID сценария; sku = Товар_Но, cab = номер Кабинета, brand = номер Бренда.
    Периоды 0/1: 01–07 и 08–14 июня 2026. Меры % — доли. «стенд:» — вне BIM.
    Базовые срезы: sku, cab, brand, warehouse, daily, year, finance, traffic, ads, balance.
    Сценарии 31–40: summary, daily, offers, inventory, funnel, ads, returns, rating."""
    return [named_row(r,g>30) for r in detail(g,view,sku,cab,brand)]


if __name__=="__main__":
    mcp.run(transport="stdio")
