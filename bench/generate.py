"""Rebuild the synthetic warehouse. No production connections or inputs."""
import json
import os
from pathlib import Path
import random
import sys

import duckdb
import advanced
from bim_names import MATRIX

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "private"
DB = DATA / "shop.duckdb"
KEY = DATA / "answers.json"
CASES = ["negative", "cost", "stockout", "conversion", "mix", "transfer",
         "returns", "plan", "seasonal", "incomplete", "normal"]


def segments():
    # Each scheme has its own cabinets. The 30 exam IDs retain their category and market.
    groups = []
    for index,market in enumerate(("WB","OZON","YD")):
        for category in range(1,11):
            channel = "ЕКОМ" if category%2 else "CL"
            choices = MATRIX[channel,market]
            i = ((category-1)//2)%len(choices)
            first = 1+20*index+10*(category%2)+3*i
            groups.append((10*index+category,category,channel,market,choices[i],first,3,1))
    # WB/P4 controls: same code on two schemes, plus a channel outside the analysis.
    groups.extend([(41,4,"ЕКОМ","WB","FBO",11,3,2),
                   (42,4,"OTHER","WB","DBS",71,3,3),
                   (43,4,"ЕКОМ","WB","FBP",14,3,1)])
    return groups


def build(seed):
    DATA.mkdir(exist_ok=True)
    tmp = DB.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    rng = random.Random(seed)
    targets = dict(zip(CASES, rng.sample(range(1, 31), len(CASES))))
    with duckdb.connect(str(tmp)) as c:
        c.execute("SET threads=4")
        c.execute("SET memory_limit='900MB'")
        c.execute("""
        CREATE TABLE catalog AS
        SELECT i::INT sku, (1+(i-1)//100)::INT category,
               (1+(i-1)%30)::INT brand, (1+(i-1)%5)::INT manager,
               (1+(i-1)%100)::INT pos
        FROM range(1,1001) t(i);
        -- g represents one plan scope, shared by every cabinet in it.
        CREATE TABLE segments(
            g INT PRIMARY KEY, category INT NOT NULL, channel VARCHAR NOT NULL, market VARCHAR NOT NULL,
            scheme VARCHAR NOT NULL, first_cab INT, cab_count INT, scale INT, UNIQUE(channel,market,scheme,category));
        CREATE TABLE calendar AS
        SELECT d::DATE d, (DATE '2026-06-14'-d::DATE)::INT age
        FROM generate_series(DATE '2024-06-15',DATE '2026-06-14',INTERVAL 1 DAY) t(d)
        """)
        c.executemany("INSERT INTO segments VALUES (?,?,?,?,?,?,?,?)",segments())
        # Per SKU, two offers for the first item of each category; separate stock pools.
        n, cost, oos, conv, mix, move, ret, plan, season, late, normal = targets.values()
        c.execute(f"""
        CREATE TABLE sales AS
        WITH grid AS (
          SELECT d,age,g,sku,pos,extra,scheme,
            (first_cab+(pos-1+extra)%cab_count)::INT cab,
            (pos=1 AND extra=0) focal,
            (age<7) cur,
            (scale*(3+sku%5+dayofweek(d)%3+
              IF(age>=14 AND age NOT BETWEEN 364 AND 377,
                 (hash(sku,d,g)%3)::INT-1,0)))::INT base,
            (700+sku%20*20)::INT price0
          FROM segments JOIN catalog USING(category)
          CROSS JOIN calendar CROSS JOIN range(2) e(extra)
          WHERE (extra=0 OR pos=1) AND NOT (g={late} AND age<2)
        ), offers AS (
          SELECT *,
            CASE WHEN g={season} AND (cur OR age BETWEEN 364 AND 370) THEN base//2
                 WHEN cur AND g={move} AND pos=1 THEN IF(extra=0,0,base*2)
                 WHEN cur AND g={oos} AND pos=1 THEN 0
                 WHEN cur AND g={conv} AND pos<=15 THEN base//3
                 WHEN cur AND g={mix} AND pos<=20 THEN base*2
                 ELSE base END::INT units,
            IF(cur AND g={ret} AND pos<=10,base-1,0)::INT refunds,
            CASE WHEN cur AND g={n} AND focal THEN price0-600
                 WHEN cur AND g={mix} AND pos<=20 THEN price0-200
                 ELSE price0 END::INT price,
            (price0-250+IF(cur AND g={cost} AND pos<=20,190,0)
              +IF(cur AND g=41 AND focal,10,0))::INT unit_cost
          FROM grid
        )
        SELECT d,g,sku,cab,scheme fulfillment,
          (cab*10+sku%3)::INT warehouse,units,refunds,price,unit_cost,
          ((units-refunds)*price)::INT revenue, ((units-refunds)*unit_cost)::INT cogs,
          IF(cur AND g={oos} AND pos=1,0,base*10)::INT stock,
          IF(g={conv} OR (cur AND g={oos}),base*20,units*20)::INT AS impressions
        FROM offers ORDER BY g,d,sku,cab;
        CREATE TABLE plans(
            d DATE, g INT REFERENCES segments(g), plan_revenue BIGINT NOT NULL, plan_gp BIGINT NOT NULL,
            PRIMARY KEY(d,g));
        INSERT INTO plans
          SELECT d,g, sum(base*price)::BIGINT plan_revenue,
                 (sum(base*250)*IF(g={plan} AND age<14,2,1))::BIGINT plan_gp
          FROM (SELECT d,age,g, (scale*(3+sku%5+dayofweek(d)%3))::INT base,
                       (700+sku%20*20)::INT price
                FROM segments JOIN catalog USING(category) CROSS JOIN calendar
                CROSS JOIN range(2) e(extra) WHERE extra=0 OR pos=1)
          GROUP BY d,g,age;
        CREATE VIEW facts AS
          SELECT s.*,brand,manager, revenue-cogs gp,units-refunds qty,
                 (DATE '2026-06-14'-d) age FROM sales s JOIN catalog USING(sku);
        """)
        c.execute((ROOT/"cube.sql").read_text(encoding="utf-8"))
        extra_answers = advanced.build(c,rng)
        # Gold uses independent analytic expectations, not the MCP aggregation queries.
        answers = {}
        for cause, g in targets.items():
            end = {"cost":20, "mix":20, "conversion":15, "returns":10,
                   "seasonal":100, "plan":100}.get(cause,1)
            base = [3+(((g-1)%10)*100+i)%5+w%3
                    for i in range(1,end+1) for w in range(7)]
            if cause != "negative":
                base += base[:7]
            q = sum(base)
            delta = {"cost":-190*q, "mix":-150*q, "negative":-600*q,
                     "stockout":-250*q, "returns":-250*(q-len(base)),
                     "conversion":250*(sum(v//3 for v in base)-q),
                     "seasonal":250*(sum(v//2 for v in base)-q),
                     "incomplete":None}.get(cause,0)
            answers[str(g)] = dict(cause=cause, delta=delta,
                problem=cause not in ("normal","transfer","seasonal","incomplete"))
        print(c.execute("SELECT count(*),min(d),max(d),count(distinct cab) FROM sales").fetchone())
    os.replace(tmp, DB)
    KEY.write_text(json.dumps({"seed":seed,"answers":answers,"advanced":extra_answers},indent=2))
    config = {"$schema":"https://opencode.ai/config.json","mcp":{"servers":{"lab":{
        "type":"local","codemode":False,"command":[sys.executable,str(ROOT/"server.py")]
    }}}}
    path = ROOT/"opencode.json"
    if path.exists():
        existing = json.loads(path.read_text())
        existing.setdefault("mcp",{}).setdefault("servers",{})["lab"] = config["mcp"]["servers"]["lab"]
        config = existing
    path.write_text(json.dumps(config,indent=2))


if __name__ == "__main__":
    build(int(sys.argv[1]) if len(sys.argv)>1 else 42)
