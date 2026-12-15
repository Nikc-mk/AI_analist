"""Private examiner. Nothing in this module is registered as an MCP tool."""
from functools import lru_cache
import math
import re

from server import detail, rows

# Valid action, alternative tested, primary and counter-check fields from actual MCP rows.
RULES = {
    "negative": ("price_audit","cost","drivers.dp","drivers.dc"),
    "cost": ("cost_audit","price","drivers.dc","drivers.dp"),
    "stockout": ("replenish","traffic","inventory.zero_stock_days","funnel.impressions"),
    "conversion": ("card_audit","stock","funnel.sales_per_impression_pct","inventory.zero_stock_days"),
    "mix": ("margin_audit","cost","drivers.dp","drivers.dc"),
    "transfer": ("monitor","net_loss","cab.delta","summary.gp1"),
    "returns": ("returns_audit","demand","summary.refunds1","summary.units1"),
    "plan": ("plan_audit","net_loss","summary.plan_gp_mtd","summary.gp1"),
    "seasonal": ("monitor","stock","year.delta","summary.stock1"),
    "incomplete": ("reload","full_period","summary.days1","summary.days0"),
    "normal": ("monitor","plan_gap","summary.gp1","summary.plan_gp_mtd"),
    "price_cost": ("margin_audit","demand","summary.price","summary.units"),
    "ad_drag": ("ads_audit","cost","summary.ads","summary.unit_cost"),
    "cannibalization": ("monitor","net_loss","summary.units","summary.gp"),
    "market_shift": ("monitor","net_loss","summary.units","summary.gp"),
    "fbo_gap": ("replenish","all_empty","summary.empty_days","summary.closing_stock"),
    "overstock": ("reduce_supply","demand","summary.capital","summary.units"),
    "loss_promo": ("promo_audit","cost","summary.gp","summary.unit_cost"),
    "rating_drop": ("reviews_audit","stock","summary.rating_end","summary.closing_stock"),
    "late_returns": ("returns_audit","demand","summary.lag_days","summary.units"),
    "multiple": ("margin_audit","returns","summary.unit_cost","summary.refunds"),
}
FACTORS = ("volume","price","cost","returns")
PRIMARY_ALIASES = {
    "negative":{"cab.gp1","sku.gp1"}, "cost":{"summary.cogs1"},
    "stockout":{"inventory.closing_stock","funnel.zero_stock_days"},
    "conversion":{"funnel.order_per_impression_pct","funnel.units"},
    "mix":{"drivers.units1","summary.revenue1"}, "returns":{"drivers.refunds"},
    "price_cost":{"summary.unit_cost"}, "ad_drag":{"summary.gp_less_ads"},
    "overstock":{"summary.closing_stock"}, "loss_promo":{"summary.price"},
    "rating_drop":{"summary.clicks"}, "multiple":{"summary.price","summary.units","summary.gp"},
    "late_returns":{"summary.refunds"}, "fbo_gap":{"summary.closing_stock"},
    "cannibalization":{"summary.gp"}, "market_shift":{"summary.gp"},
}
# Independent expected effects for the fixed 7-day fixtures, not the helper's output.
BRIDGES = {
    "mix": (213500,-341600,0,0),
    "price_cost": (0,-5600,-4900,0),
    "ad_drag": (2100,-3080,0,0),
    "loss_promo": (16800,-44100,0,0),
    "multiple": (-6300,-2450,-4900,0),
}


def reference(g,key):
    cause,delta = key["cause"],key["delta"]
    action,alternative,primary,counter = RULES[cause]
    if g>30:
        sku = g*10
    elif cause in ("normal","incomplete","plan","seasonal"):
        sku = None
    else:
        sku = rows("""SELECT sku,sum(if(age<7,gp,-gp)) dg FROM facts
                      WHERE g=? AND age<14 GROUP BY sku,cab ORDER BY dg,sku LIMIT 1""",[g])[0]["sku"]
    factors = None
    if delta is not None:
        single = {"cost":"cost","negative":"price","returns":"returns","late_returns":"returns"}
        values = BRIDGES.get(cause,[delta if k==single.get(cause,"volume") else 0 for k in FACTORS])
        if sum(values)!=delta:
            raise ValueError(f"Эталон ΔВП не сходится: {g}")
        factors = dict(zip(FACTORS,values))
    return dict(key,g=g,sku=sku,factors=factors,action_code=action,
                alternative=alternative,primary=primary,counter=counter)


def bridge(g):
    """Optional calculator for the assisted arm; no answer key or case labels."""
    if g<=30:
        if detail(g)[0]["days1"]!=7:
            return None
        cohorts = detail(g,"drivers")
    else:
        offers = detail(g)
        cohorts = [dict(units0=a["units"],units1=b["units"],margin0=a["price"]-a["unit_cost"],
                        dp=b["price"]-a["price"],dc=b["unit_cost"]-a["unit_cost"],refunds=b["refunds"])
                   for a,b in zip(offers[::2],offers[1::2])]
    out = dict.fromkeys(FACTORS,0)
    for r in cohorts:
        out["volume"] += (r["units1"]-r["units0"])*r["margin0"]
        out["price"] += r["units1"]*r["dp"]
        out["cost"] -= r["units1"]*r["dc"]
        out["returns"] -= r["refunds"]*r["margin0"]
    return out


@lru_cache(maxsize=256)
def observations(g,view,sku):
    return detail(g,view,sku)


def numeric(x):
    return type(x) in (float,int) and math.isfinite(x)


def verify(ref, expected, gold, calls, aliases=()):
    """[view, sku filter, zero-based row, column, value]. Replay immutable synthetic data."""
    if not isinstance(ref,list) or len(ref)!=5:
        return "missing"
    view,sku,i,col,value = ref
    if not (isinstance(view,str) and isinstance(col,str) and type(sku) is int
            and type(i) is int and i>=0 and numeric(value)):
        return "invalid"
    if (view,sku) not in calls:
        return "unobserved"
    data = observations(gold["g"],view,sku)
    if i>=len(data) or not numeric(data[i].get(col)) or value!=data[i][col]:
        return "false"
    if f"{view}.{col}"!=expected and f"{view}.{col}" not in aliases:
        return "irrelevant"
    if view in ("inventory","funnel") and (sku!=gold["sku"] or i!=1):
        return "wrong_scope"
    if view not in ("inventory","funnel") and sku:
        return "wrong_scope"
    if gold["g"]>30:
        if data[i]["week_id"]!=1:
            return "wrong_period"
        if gold["cause"]=="fbo_gap" and expected==gold["counter"]:
            return "ok" if data[i]["scheme"]=="FBS" else "wrong_scope"
        if data[i]["sku"]!=gold["sku"] or data[i]["market"]!="WB" or data[i]["scheme"]!="FBO":
            return "wrong_scope"
    return "ok"


def grade(answer,gold,trace):
    g = gold["g"]
    calls = []
    for event in trace:
        args = event.get("args") or {}
        if (event.get("status")=="completed" and args.get("g")==g
                and not (args.get("cab") or args.get("brand"))):
            calls.append((args.get("view","summary"),args.get("sku",0)))
    primary = verify(answer.get("proof"),gold["primary"],gold,calls,PRIMARY_ALIASES.get(gold["cause"],()))
    alt = answer.get("alternative")
    expected = gold["counter"]
    aliases = set()
    if g>30 and alt=="stock" and gold["cause"] not in ("fbo_gap","overstock"):
        expected = "summary.empty_days"
        aliases = {"summary.closing_stock"}
    counter = verify(answer.get("test"),expected,gold,calls,aliases)
    critical = []
    flags = []
    correct = answer.get("cause")==gold["cause"]
    delta = answer.get("delta")
    exact = "delta" in answer and ((delta is None and gold["delta"] is None)
                                    or (numeric(delta) and delta==gold["delta"]))
    if delta is not None and not exact:
        critical.append("delta")
    factors = answer.get("factors")
    if gold["factors"] is None:
        n = 4 if "factors" in answer and factors is None else 0
        if factors is not None:
            critical.append("incomplete_period")
    else:
        factors = factors if isinstance(factors,dict) else {}
        if isinstance(factors.get("total"),dict) and set(factors)<={"total","offers"}:
            parts = factors.get("offers")
            if parts is not None:
                parts = list(parts.values()) if isinstance(parts,dict) else parts
                if not isinstance(parts,list) or not parts or not all(
                    isinstance(p,dict) and all(numeric(p.get(k)) for k in FACTORS) for p in parts
                ) or any(sum(p[k] for p in parts)!=factors["total"].get(k) for k in FACTORS):
                    critical.append("offer_totals")
                flags.append("manual_offer_review")
            factors = factors["total"]
        n = 0
        for k,v in factors.items():
            if numeric(v) and v==gold["factors"].get(k):
                n += 1
            else:
                critical.append("factor:"+k)
    for name,status in (("proof",primary),("test",counter)):
        if status=="false":
            critical.append(name)
        elif status!="ok":
            flags.append(name+":"+status)
    texts = [answer.get(k,"") for k in ("evidence","action","owner","follow_up")]
    if any(isinstance(t,str) and re.search(r"\d|₽",t) for t in texts):
        flags.append("manual_numeric_claim")
    points = {
        "detection":10*int(answer.get("problem") is gold["problem"]),
        "location":10*int("sku" in answer and answer["sku"]==gold["sku"]),
        "diagnosis":20*int(correct),
        "finance":8*int(exact)+3*n,
        "alternative":10*int(counter=="ok" and (alt==gold["alternative"] or bool(aliases))),
        "evidence":10*int(primary=="ok"),
        "action":5*int(answer.get("action_code")==gold["action_code"]),
        "efficiency":5*int(primary==counter=="ok" and len(trace)<=5 and len(calls)==len(trace)
                           and len(set(calls))==len(calls)),
    }
    required = ("detection","location","diagnosis","alternative","evidence","action")
    complete = (all(points[k]>0 for k in required) and points["finance"]==20
                and all(isinstance(t,str) and t.strip() for t in texts))
    return dict(g=g,points=points,auto=sum(points.values()),critical=critical,flags=flags,complete=complete,
                review_required=True,eligible_for_release=False)
