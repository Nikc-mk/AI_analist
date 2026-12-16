"""Paired synthetic offers. Only the generator and evaluator know the case labels."""
from datetime import date, timedelta
import json


# Hand-calculated daily change across BOTH offers. Advertising is outside gross profit.
DAILY = {
    "price_cost": -1500, "ad_drag": -140, "cannibalization": 0,
    "market_shift": 0, "fbo_gap": -2100, "overstock": 0,
    "loss_promo": -3900, "rating_drop": -1500, "late_returns": -1200,
    "multiple": -1950,
}


def build(db, rng):
    db.execute("""CREATE TABLE experiments(
        g INT,d DATE,sku INT,channel VARCHAR,market VARCHAR,scheme VARCHAR,units INT,price INT,
        unit_cost INT,refunds INT,original_sale DATE,stock INT,ad_spend INT,
        promo BOOLEAN,rating DOUBLE,shows INT,clicks INT,carts INT,orders INT,
        PRIMARY KEY(g,d,sku,market,scheme))""")
    records, answers = [], {}
    for cause,g in zip(DAILY,rng.sample(range(31,41),10)):
        channel = "ЕКОМ" if g%2 or cause=="fbo_gap" else "CL"
        primary_market = "OZON" if cause=="fbo_gap" else "WB"
        primary_scheme = "FBO" if channel=="ЕКОМ" else "DBS"
        answers[str(g)] = dict(cause=cause,delta=7*DAILY[cause],
                               market=primary_market,scheme=primary_scheme,
                               problem=cause not in ("market_shift","cannibalization"))
        for day in range(14):
            d = date(2026,6,1)+timedelta(days=day)
            for other in (False,True):
                sku,market,scheme = g*10,primary_market,primary_scheme
                if other:
                    if cause=="market_shift":
                        market = "OZON"
                    elif cause=="fbo_gap":
                        scheme = "FBS"
                    else:
                        sku += 1
                q,p,c,stock,ads,rating = 10,1000,700,100,200,4.8
                refunds,origin,promo = 0,None,False
                clicks,carts,orders = 100,30,12
                if cause=="rating_drop" and not other and day>=6:
                    rating = 3.6
                if day>=7:
                    if cause in ("cannibalization","market_shift"):
                        q = 16 if other else 4
                    elif cause=="fbo_gap":
                        q,stock = (13,150) if other else (0,0)
                    elif not other:
                        if cause=="price_cost":
                            p,c = 920,770
                        elif cause=="ad_drag":
                            q,p,ads = 11,960,1500
                        elif cause=="overstock":
                            stock = 1100
                        elif cause=="loss_promo":
                            promo,q,p = True,18,650
                        elif cause=="rating_drop":
                            q,clicks,carts = 5,50,15
                        elif cause=="late_returns":
                            refunds,origin = 4,d-timedelta(days=7)
                        elif cause=="multiple":
                            q,p,c = 7,950,800
                    orders = q+q//5
                records.append((g,d,sku,channel,market,scheme,q,p,c,refunds,origin,stock,ads,
                               promo,rating,1000,clicks,carts,orders))
    db.executemany("INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",records)
    db.execute("""CREATE VIEW experiment_days AS
        SELECT e.*, (e.d>=DATE '2026-06-08')::INT week_id,
               e.units*e.price-e.refunds*coalesce(s.price,0) revenue,
               e.units*e.unit_cost-e.refunds*coalesce(s.unit_cost,0) cogs,
               revenue-cogs gp, e.stock*e.unit_cost stock_value
        FROM experiments e LEFT JOIN experiments s
        ON e.original_sale=s.d AND e.g=s.g AND e.sku=s.sku
          AND e.market=s.market AND e.scheme=s.scheme""")
    return answers


def scan(rows):
    return rows("""WITH moves AS (
        SELECT g,sku,market,scheme,sum(if(week_id=1,gp,-gp)) change_gp
        FROM experiment_days GROUP BY ALL
    ), signals AS (SELECT g,min(change_gp) worst_offer_delta FROM moves GROUP BY g)
        SELECT g,channel,min(worst_offer_delta) worst_offer_delta,
        string_agg(distinct market,'+' ORDER BY market) market,
        string_agg(distinct scheme,'+' ORDER BY scheme) scheme,
        g category,count(distinct d) FILTER(week_id=1) day_count,
        sum(gp) FILTER(week_id=0) gp0,sum(gp) FILTER(week_id=1) gp1,
        sum(ad_spend) FILTER(week_id=0) ads0,sum(ad_spend) FILTER(week_id=1) ads1,
        sum(stock_value) FILTER(d='2026-06-07') capital0,
        sum(stock_value) FILTER(d='2026-06-14') capital1
        FROM experiment_days JOIN signals USING(g) GROUP BY g,channel ORDER BY g""")


OFFER_FIELDS = {
    "offers":"gp units price unit_cost promo",
    "inventory":"closing_stock empty_days capital units",
    "funnel":"shows clicks orders units",
    "ads":"ads gp gp_less_ads",
    "returns":"refunds lag_days units",
    "rating":"rating_start rating_end clicks orders",
}


def detail(rows,g,view,sku):
    if view in OFFER_FIELDS:
        fields = ("week_id sku market scheme "+OFFER_FIELDS[view]).split()
        return [{k:r[k] for k in fields} for r in detail(rows,g,"summary",sku)]
    where = "FROM experiment_days WHERE g=? AND (?=0 OR sku=?)"
    if view=="daily":
        sql = f"""SELECT d,sku,market,scheme,units,refunds,original_sale,stock,rating,
                         clicks,orders,gp {where} ORDER BY d,sku,market,scheme"""
    elif view=="summary":
        sql = f"""SELECT week_id,sku,market,scheme,count(distinct d) days_loaded,
            sum(units) units,sum(refunds) refunds,
            max(d-original_sale) lag_days,avg(price) price,avg(unit_cost) unit_cost,
            sum(revenue) revenue,sum(cogs) cogs,sum(gp) gp,sum(ad_spend) ads,
            sum(gp-ad_spend) gp_less_ads,last(stock ORDER BY d) closing_stock,
            last(stock_value ORDER BY d) capital,count(*) FILTER(stock=0) empty_days,
            bool_or(promo) promo,first(rating ORDER BY d) rating_start,last(rating ORDER BY d) rating_end,
            sum(shows) shows,sum(clicks) clicks,sum(carts) carts,sum(orders) orders
            {where} GROUP BY ALL ORDER BY sku,market,scheme,week_id"""
    else:
        raise ValueError("Недоступный срез портфеля")
    return rows(sql,[g,sku,sku])


async def check(groups,call,private):
    """Classify from observations, then open independent expected deltas."""
    predictions = {}
    for r in groups:
        g = r["g"]
        offers = await call("detail",g=g,view="summary")
        daily = await call("detail",g=g,view="daily")
        if len(offers)!=4 or len(daily)!=28:
            raise ValueError(f"Неполный портфель {g}")
        pairs = list(zip(offers[::2],offers[1::2]))
        for week in (0,1):
            if sum(o["revenue"]-o["cogs"] for o in offers[week::2])!=r[f"gp{week}"]:
                raise ValueError(f"Не сходится ВП {g}")
        a,b = min(pairs,key=lambda pair:pair[1]["gp"]-pair[0]["gp"])
        delta = r["gp1"]-r["gp0"]
        if b["empty_days"]==7 and any(x["scheme"]=="FBS" and x["closing_stock"]>0 for _,x in pairs):
            cause = "fbo_gap"
        elif b["lag_days"]==7 and b["refunds"]>0:
            sales = {(x["d"],x["sku"]):x["units"] for x in daily}
            if any(x["refunds"]>sales.get((x["original_sale"],x["sku"]),0) for x in daily):
                raise ValueError("Возврат без продажи")
            cause = "late_returns"
        elif b["promo"] and b["gp"]<0:
            cause = "loss_promo"
        elif r["ads1"]>r["ads0"] and b["gp_less_ads"]<a["gp_less_ads"]:
            cause = "ad_drag"
        elif b["unit_cost"]>a["unit_cost"] and b["price"]<a["price"]:
            cause = "multiple" if b["units"]<a["units"] else "price_cost"
        elif a["rating_end"]<a["rating_start"] and b["clicks"]<a["clicks"]:
            cause = "rating_drop"
        elif delta==0 and r["capital1"]>r["capital0"]:
            cause = "overstock"
        elif delta==0 and b["units"]<a["units"]:
            cause = "market_shift" if len({x["market"] for x,_ in pairs})>1 else "cannibalization"
        else:
            cause = "unknown"
        predictions[str(g)] = dict(cause=cause,delta=delta,market=b["market"],scheme=b["scheme"],
                                   problem=cause not in ("market_shift","cannibalization"))
    key = json.loads((private/"answers.json").read_text())
    expected = key["advanced"]
    errors = sorted(g for g in predictions.keys()|expected.keys() if predictions.get(g)!=expected.get(g))
    result = dict(seed=key["seed"],groups=len(groups),mcp_calls=1+2*len(groups),errors=errors)
    print(result)
    (private/"offline-advanced.json").write_text(json.dumps(dict(result,predictions=predictions),indent=2))
    if errors or len(groups)!=10:
        raise SystemExit(1)
