"""Restricted analytical MCP: no arbitrary SQL, files, answer key or network."""
from pathlib import Path
from typing import Literal

import duckdb
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("lab", log_level="WARNING")
DB = Path(__file__).parent/"private/shop.duckdb"


def rows(sql, args=()):
    with duckdb.connect(str(DB), read_only=True, config={"threads":3,"enable_external_access":False}) as db:
        cursor = db.execute(sql, args)
        names = [col[0] for col in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]


@mcp.tool()
def scan() -> list[dict]:
    """All 30 groups. g=market/category key. GP in RUB, previous/current weeks, MTD plan gap. Check days first."""
    return rows("""
    WITH weekly AS (
      SELECT g,cab,sku,sum(gp) FILTER(age>=7) a,sum(gp) FILTER(age<7) b,
             count(DISTINCT d) FILTER(age<7) AS day_count,
             sum(revenue) FILTER(age<7) - sum(revenue) FILTER(age>=7) dr
      FROM facts WHERE age<14 GROUP BY g,cab,sku
    ), p AS (SELECT g,sum(plan_gp) plan FROM plans WHERE d>=DATE '2026-06-01' GROUP BY g)
    SELECT g,market,category,min(day_count) AS day_count,sum(a) gp0,sum(b) gp1,
           sum(b-a) delta,sum(dr) revenue_change,plan-sum(a+b) gap_mtd,
           min(b) worst_offer_gp,min(b-a) worst_offer_delta
    FROM weekly JOIN segments USING(g) JOIN p USING(g)
    GROUP BY g,market,category,plan ORDER BY g
    """)


View = Literal["summary","sku","cab","brand","manager","warehouse","daily","year"]


@mcp.tool()
def detail(g: int, view: View = "summary", sku: int = 0) -> list[dict]:
    """Compare weeks (0=01–07, 1=08–14 June 2026). year: same weekdays 364 days earlier.
    daily: last 14 days. Other views: top 6 by absolute change, not total.
    stock is closing balance. Optional sku=0 means all. summary includes category plans only without SKU filter."""
    if not 1 <= g <= 30 or not 0 <= sku <= 1000:
        raise ValueError("g=1..30, sku=0..1000")
    dims = {"summary":"", "year":"", "sku":"sku,", "cab":"cab,fulfillment,",
            "brand":"brand,", "manager":"manager,", "warehouse":"warehouse,fulfillment,"}
    offset = 364 if view=="year" else 0
    where = "g=? AND age BETWEEN ? AND ? AND (?=0 OR sku=?)"
    args = [g,offset,offset+13,sku,sku]
    if view=="daily":
        return rows(f"""SELECT strftime(d,'%Y-%m-%d') day_id,sum(gp) gp,sum(revenue) revenue,
            sum(qty) qty,sum(refunds) refunds,sum(stock) stock,sum(impressions) AS impressions
            FROM facts WHERE {where} GROUP BY d ORDER BY d""",args)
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
        result[0].update(rows("""SELECT sum(plan_gp) plan_gp_mtd,sum(plan_revenue) plan_revenue_mtd
             FROM plans WHERE g=? AND d>=DATE '2026-06-01'""",[g])[0])
    return result


if __name__=="__main__":
    mcp.run(transport="stdio")
