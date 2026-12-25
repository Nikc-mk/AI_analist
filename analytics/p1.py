"""Deterministic analysis of a single, reconciled channel and scope. No exam keys or I/O."""
from collections import defaultdict
from decimal import Decimal
from math import ceil, fsum, isfinite


if __package__:
    from .scope import CHANNELS, MATRIX, PLAN_MATRIX, blank_cabinet, retail_cabinet
else:
    from scope import CHANNELS, MATRIX, PLAN_MATRIX, blank_cabinet, retail_cabinet

TARGET = .80
PROFIT_LABEL_NOTE = ("Пиши полностью во всём ответе, включая заголовки и таблицы: gp — «валовая прибыль», "
                     "delta_gp — «изменение валовой прибыли». Выполнение плана — отдельный показатель.")
API_COST_NOTE = ("GP-01: оборот и валовая прибыль — самостоятельные меры факт API. Себестоимость — условная средняя "
                 "по партиям товара в остатке в месяце продажи. Только справочно, не для расчёта или объяснения валовой прибыли.")


def plan_bridge(gp, rev, plan_gp, plan_rev):
    """Positive gap is a shortfall. Split it without allocating plans to items."""
    data = {}
    for metric, actual, target in (("gp", gp, plan_gp), ("rev", rev, plan_rev)):
        if any(type(x) not in (int, float) or not isfinite(x) for x in (actual, target)):
            raise ValueError("Нет сверенного дневного плана или факта")
        data[metric] = dict(actual=actual, plan=target, gap=round(target-actual, 2),
                            completion=actual/target if target > 0 else None)
    if min(rev, plan_rev) > 0:
        margin, target = gp/rev, plan_gp/plan_rev
        volume = round((plan_rev-rev)*target, 2)
        data.update(margin=margin, plan_margin=target, turnover_gap=volume,
                    margin_gap=round(data["gp"]["gap"]-volume, 2))
    return data


def scenario(q0, q1, gp0, gp1, cost1=None):
    """Two separate constant-volume / constant-unit-margin scenarios, not a forecast."""
    if min(q0, q1, gp0) <= 0 or gp1 >= gp0:
        return None
    required = ceil(Decimal(str(gp0))*Decimal(str(q1))/Decimal(str(gp1))) if gp1 > 0 else None
    result = dict(base_units=q0, units=q1, base_unit_gp=round(gp0/q0, 2),
                  unit_gp=round(gp1/q1, 2), required_units=required,
                  required_unit_gp=round(gp0/q1,2))
    if cost1 is not None:
        # Only for a ledger with actual unit costs, never the API stock estimate.
        price = ceil(100*(gp0+cost1)/q1)/100
        result.update(price_step=round((gp0-gp1)/q1, 2), current_price=round((gp1+cost1)/q1,2),required_price=price,
                      sensitivity=[dict(demand_pct=p,gp=round((q1*price-cost1)*p/100,2))
                                   for p in (80,90,100,110,120)])
    return result


def raw_change(pair):
    return Decimal(str(pair[1])) - Decimal(str(pair[0]))


def change(pair):
    return float(round(raw_change(pair), 2))


def total(rows, field):
    return [round(sum(r[field][w] for r in rows), 2) for w in (0, 1)]


def coverage(rows, expected, target=TARGET):
    """Each row is one matched offer. Pareto is measured against gross declines, not net."""
    if not 0 < target <= 1 or not rows or len({r["key"] for r in rows}) != len(rows):
        raise ValueError("Некорректная детализация или повтор предложения")
    if any(abs(x-y) > .010001 for x, y in zip(total(rows, "gp"), expected, strict=True)):
        raise ValueError("Детализация не сходится с итогом обеих недель")
    raw = {r["key"]: raw_change(r["gp"]) for r in rows}
    return loss_coverage(raw, target)


def loss_coverage(raw, target=TARGET, *, include_subcent=False):
    """Rank reconciled Decimal changes. Offer positions require a visible loss
    in cents; market profiles can also identify smaller losses by their sign."""
    moves = sorted((round(d, 2), key) for key, d in raw.items())
    losses = -sum(d for d, _ in moves if d < 0)
    gains = sum(d for d, _ in moves if d > 0)
    raw_losses = -sum(d for d in raw.values() if d < 0)
    threshold = Decimal(str(target))
    selected, covered, raw_covered = [], 0, 0
    for d, key in moves:
        # Rank in cents, but do not stop at an apparent 80% caused by rounding.
        if covered >= threshold*losses and raw_covered >= threshold*raw_losses:
            break
        if raw[key] >= 0 or (d == 0 and not include_subcent):
            continue
        selected.append(dict(key=key, delta=float(d)))
        covered -= d
        raw_covered -= raw[key]
    return dict(declines=float(losses), offsets=float(gains), covered=float(covered),
                share=float(raw_covered/raw_losses) if raw_losses else None, remaining=float(losses-covered),
                positions=selected, target=target)


def repeats(gp, year):
    return bool(year and min(gp[0], year[0]) > 0 and change(gp) < 0 and change(year) < 0
                and abs(change(gp)/gp[0]-change(year)/year[0]) <= .010000001)


def breakdown(rows):
    """First observed drop per SKU (not causal attribution). Pool cabinets first."""
    items = defaultdict(list)
    for r in rows:
        items[r["sku"]].append(r)
    stages = {}
    for sku, group in items.items():
        delta = change(total(group, "gp"))
        if delta >= 0:
            continue
        stage = "other"
        if all("empty" in r and r["empty"][1] == 7 for r in group):
            stage = "empty"
        else:
            for name in ("shows", "clicks", "carts", "orders", "units"):
                if all(name in r for r in group) and change(total(group, name)) < 0:
                    stage = name
                    break
        bucket = stages.setdefault(stage, dict(items=[], delta=0))
        bucket["items"].append(sku)
        bucket["delta"] = round(bucket["delta"]+delta, 2)
    return stages


def diagnostics(rows, detail):
    """Scan all offers, including changes masked by offsets outside the Pareto selection."""
    groups = defaultdict(list)
    for r in rows:
        groups[r["sku"]].append(r)
    balances = []
    for sku, offers in groups.items():
        falls = [r for r in offers if change(r["gp"]) < 0]
        gains = [r for r in offers if change(r["gp"]) > 0]
        if falls and gains:
            balances.append(dict(sku=sku,declines=-change(total(falls,"gp")),
                                 offsets=change(total(gains,"gp")),net=change(total(offers,"gp"))))
    detail["same_sku_offsets"] = balances
    available = {k for k in ("empty","shows","clicks","carts","orders","rating","refunds","ads")
                 if all(k in r for r in rows)}
    detail["unavailable"] = sorted({"empty","shows","clicks","carts","orders","rating","refunds","ads"}-available)
    if "ads" in available:
        ads = total(rows,"ads")
        detail["ads"] = dict(spend=ads,after=[g-a for g,a in zip(total(rows,"gp"),ads)])
    if "empty" in available and any(r["empty"][1] for r in rows):
        detail["flags"].append("A05")
        detail["checks"].append("Для оценки возможности нужны склады, схема, спрос в похожие дни и переносы")
    if "refunds" in available:
        detail["refunds"] = total(rows,"refunds")
    fields = ("gp","qty","units","refunds","stock","empty","transit","shows","clicks",
              "carts","orders","rating","ads")
    grouped = {r["key"]:r for r in rows}
    for entry in detail["coverage"]["positions"]:
        r = grouped[entry["key"]]
        entry["observations"] = {k:r[k] for k in fields if k in r}


def checked_facts(gp, rows, result):
    """Recompute the sign, monetary bridge and selected keys independently of the ranking."""
    def equal(a,b):
        if abs(a-b)>.010001:
            raise ValueError("Невязка контрольного денежного моста")
    delta = result["delta"]
    equal(delta,gp[1]-gp[0])
    # Compare unrounded reported GP in each period, even when errors cancel in the delta.
    for w in (0, 1):
        equal(gp[w], fsum(r["gp"][w] for r in rows))
    equal(delta, fsum(r["gp"][1]-r["gp"][0] for r in rows))
    amounts = {r["key"]:change(r["gp"]) for r in rows}
    cov = result["coverage"]
    selected = set()
    for pos in cov["positions"]:
        key = pos["key"]
        if key in selected or amounts.get(key,0)>=0 or amounts[key]!=pos["delta"]:
            raise ValueError("Повтор, неизвестный ключ или неверный вклад")
        selected.add(key)
    equal(sum(max(0,d) for d in amounts.values()),cov["offsets"])
    equal(-sum(amounts[k] for k in selected),cov["covered"])
    equal(-sum(min(0,d) for k,d in amounts.items() if k not in selected),cov["remaining"])
    equal(cov["declines"],cov["covered"]+cov["remaining"])
    equal(delta,cov["offsets"]-cov["declines"])
    losses = {r["key"]:max(0, -raw_change(r["gp"])) for r in rows}
    raw_total = sum(losses.values())
    raw_covered = sum(losses[k] for k in selected)
    if (cov["covered"]+.000001 < cov["target"]*cov["declines"] or
            raw_covered < Decimal(str(cov["target"]))*raw_total or
            abs(raw_total - Decimal(str(cov["declines"]))) > Decimal("0.01") or
            cov["share"] != (float(raw_covered/raw_total) if raw_total else None)):
        raise ValueError("Недостаточное или несогласованное покрытие отрицательных вкладов")
    direction = "рост" if delta>0 else "снижение" if delta<0 else "без изменения"
    facts = [f"Валовая прибыль за две недели по отдельности: {gp[0]} → {gp[1]} ₽, {direction}, изменение {delta:+} ₽.",
             f"Снижения {cov['declines']} ₽, компенсации {cov['offsets']} ₽, вне отбора снижений {cov['remaining']} ₽."]
    plan = result["plan"]
    if plan:
        for key,name in (("gp","Валовая прибыль"),("rev","Оборот")):
            p = plan[key]
            equal(p["plan"]-p["actual"],p["gap"])
            facts.append(f"{name} MTD: план {p['plan']} ₽, факт {p['actual']} ₽, план − факт {p['gap']} ₽.")
        if "margin_gap" in plan:
            equal(plan["gp"]["gap"],plan["margin_gap"]+plan["turnover_gap"])
    return facts


def check_scheme_plans(rows, plan, scheme_plans):
    """Plan and fact must cover the same market, schemes and MTD window."""
    if not plan or len({r["market"] for r in rows})!=1 or set(scheme_plans)!={r["scheme"] for r in rows}:
        raise ValueError("Разные границы плана и факта по схемам работы")
    for metric in ("gp","rev"):
        for p in scheme_plans.values():
            value = p[metric]
            if abs(value["plan"]-value["actual"]-value["gap"])>.010001:
                raise ValueError("Разрыв по схеме работы не совпадает с планом и фактом")
        for field in ("plan","actual"):
            if abs(sum(p[metric][field] for p in scheme_plans.values())-plan[metric][field])>.010001:
                raise ValueError("Сумма по схемам работы не совпадает с итогом MTD")
    return {s:p["gp"]["gap"] for s,p in scheme_plans.items() if p["gp"]["gap"]>0}


def scoped_offers(channel, rows):
    # The control GP is already filtered in SSAS. A missing column is not
    # the same as an explicitly blank cabinet on an offer.
    selected = []
    for row in rows:
        if row.get("channel") != channel:
            raise ValueError("Обнаружен другой канал")
        if "cab" not in row or not blank_cabinet(row["cab"]):
            selected.append(row)
    return selected


def financial(channel, gp, rows, plan=None, year=None, scheme_plans=None):
    """Reconcile supplied GP to the two control totals, never infer it from cost."""
    if channel not in CHANNELS:
        raise ValueError("Нужен один канал")
    if any(len(pair)!=2 or any(type(x) not in (int,float) or not isfinite(x) for x in pair)
           for pair in (gp,year) if pair is not None):
        raise ValueError("Неполная контрольная пара")
    rows = scoped_offers(channel, rows)
    matrix = PLAN_MATRIX if plan is not None else MATRIX
    for row in rows:
        if ("cab" in row or plan is not None) and not retail_cabinet(row.get("cab")):
            raise ValueError("Кабинет не определён или вне среза")
        if ("market" in row or "scheme" in row or plan is not None) and (
                row.get("scheme") not in matrix.get((channel,row.get("market")),())):
            raise ValueError("Недопустимое сочетание канала, площадки и схемы работы")
        if not {"rev", "cost", "gp"} <= row.keys():
            raise ValueError("Неполные показатели предложения")
        for k, pair in row.items():
            if k in ("key","sku","channel","market","scheme","cab"):
                continue
            if not isinstance(pair, (list, tuple)) or len(pair) != 2 or any(
                    type(x) not in (int,float) or not isfinite(x) for x in pair):
                raise ValueError("BLANK или некорректная пара: "+k)
    detail = coverage(rows, gp)
    worst = min(rows, key=lambda r: (change(r["gp"]), r["key"]))
    negative = min(r["gp"][1] for r in rows)
    delta = change(gp)
    gap = plan["gp"]["gap"] if plan else 0
    shortfalls = check_scheme_plans(rows,plan,scheme_plans) if scheme_plans is not None else {}
    flags = []
    if negative < 0:
        flags.append("A01")
    if delta < 0:
        flags.append("A02")
        if change(total(rows,"rev")) > 0:
            flags.append("A03")
    if gap > 0 or shortfalls:
        flags.append("A04")
    checks = []
    if negative < 0:
        checks.append("Сверить возвраты, корректировки и валовую прибыль убыточных предложений")
    if detail["offsets"] and detail["declines"]:
        checks.append("Сопоставить предложения одного товара по кабинетам до вывода о потере")
    if gap > 0 or shortfalls:
        checks.append("Сверить плановые оборот и маржинальность даже при стабильной валовой прибыли за неделю")
    if repeats(gp,year):
        checks.append("Динамика похожа на прошлогоднюю; проверить календарь и независимые причины")
    if delta < 0 and not checks:
        checks.append("Сопоставить вклад товара, воронку, наличие и возвраты")
    result = dict(channel=channel, delta=delta, flags=flags, checks=checks, coverage=detail, plan=plan,
                  worst_offer=worst["key"], min_offer_gp=negative, prior_year=year,
                  losses=[dict(key=r["key"],gp=r["gp"][1]) for r in rows if r["gp"][1]<0],
                  similar_year=repeats(gp,year), stages=breakdown(rows))
    diagnostics(rows,result)
    result["checked_facts"] = checked_facts(gp,rows,result)
    if scheme_plans is not None:
        result.update(plan_by_scheme=scheme_plans,scheme_shortfalls=shortfalls)
        if len(scheme_plans)>1:
            result["checked_facts"].extend(
                f"{s} · Валовая прибыль MTD: план {p['gp']['plan']} ₽, факт {p['gp']['actual']} ₽, "
                f"план − факт {p['gp']['gap']} ₽." for s,p in scheme_plans.items())
    return result


def driver_views(rows, detail):
    """Pairs are always scoped: totals, declines cohort, or one explicitly identified offer."""
    focus = min(rows, key=lambda r: (change(r["gp"]), -change(r.get("capital",[0,0])), r["key"]))
    detail["focus"] = focus["key"]
    lost = [r for r in rows if change(r["gp"]) < 0]
    cover = detail["coverage"]
    views = {"drivers":dict(declines=[0,cover["declines"]], offsets=[0,cover["offsets"]],
                            min_gp=[0,detail["min_offer_gp"]], focus_gp=focus["gp"])}
    for name, keys in (("terms",("price","unit_cost","promo")), ("inventory",("stock","empty","transit")),
                       ("funnel",("shows","clicks","carts","orders","units")),
                       ("returns",("refunds","lag")), ("rating",("rating",))):
        values = {k:focus[k] for k in keys if k in focus}
        if values:
            views[name] = values
    if "ads" in detail:
        views["ads"] = detail["ads"]
    if all("capital" in r for r in rows):
        views.setdefault("inventory",{})["capital"] = total(rows,"capital")
    # Optional follow-up cuts at a different grain from the focal offer.
    views["portfolio"] = {k:total(rows,k) for k in ("shows","clicks","carts","orders","stock")
                          if all(k in r for r in rows)}
    same = [r for r in rows if r["sku"] == focus["sku"]]
    views["sku"] = {k:total(same,k) for k in ("gp","rev","cost","units","refunds")}
    if lost:
        views["declining"] = {k:total(lost,k) for k in ("gp","rev","cost","units","refunds")}
        views["other"] = {k:total([r for r in rows if change(r["gp"]) >= 0],k)
                          for k in ("gp","rev","units","refunds")}
    # Check both sides. A swap of unrelated items at unchanged GP is not a cabinet transfer.
    peers = [r for r in rows if r["sku"] == focus["sku"] and r["key"] != focus["key"]]
    if peers:
        views["cab"] = dict(same_sku_gp=total([focus,*peers],"gp"), other_gp=total(peers,"gp"),
                            other_units=total(peers,"units"))
        for key in ("market","cab","scheme"):
            if key in focus:
                others = [r for r in peers if r[key] != focus[key]]
                if others:
                    views["cab"][key+"_gp"] = total(others,"gp")
    if lost:
        cohort = [r for r in lost if min(r["units"]) > 0 and not any(r["refunds"])
                  and change(r["price"]) < 0]
        if cohort:
            detail["scenario"] = scenario(*total(cohort,"units"),*total(cohort,"gp"),total(cohort,"cost")[1])
    return {name:data for name,data in views.items() if data}


def factor_bridge(rows):
    """Reconcile each selected population separately, including incomparable offers."""
    bridge = dict(volume=0, price=0, cost=0, returns=0, other=0)
    for r in rows:
        u,v = r["units"]
        if min(u,v) <= 0:
            bridge["other"] += change(r["gp"])
            continue
        margin = r["price"][0]-r["unit_cost"][0]
        bridge["volume"] += (v-u)*margin
        bridge["price"] += v*change(r["price"])
        bridge["cost"] -= v*change(r["unit_cost"])
        # In this ledger reversals use the original unit margin.
        bridge["returns"] -= change(r["refunds"])*margin
    if abs(sum(bridge.values())-change(total(rows,"gp"))) > .01:
        raise ValueError("Невязка факторного расчёта")
    return bridge


def prepare(case):
    """Separate unit-cost ledger with known reversals; not the corporate API feed."""
    days = case["days"]
    views = {"base":{"days":days}}
    if days != [7,7]:
        return views, dict(delta=None,flags=[])
    gp = case["gp"]
    base = views["base"]
    base["gp"] = gp
    if case["channel"] is None:
        base.update(case["extract"])
        return views, dict(delta=change(gp),flags=[])
    rows = scoped_offers(case["channel"], case["rows"])
    for k in ("rev","cost","units","refunds"):
        base[k] = total(rows,k)
    plan = scheme_plans = None
    if "plan" in case:
        # Both weeks of this lab are exactly the MTD window, not a generic MTD rule.
        plan = plan_bridge(sum(gp),sum(base["rev"]),*case["plan"])
        views["plan"] = {k:[plan[k]["plan"],plan[k]["actual"]] for k in ("gp","rev")}
        schemes = {r["scheme"] for r in rows}
        targets = case.get("plan_by_scheme")
        if targets is None and len(schemes)==1:
            targets = {next(iter(schemes)):case["plan"]}
        if not targets or set(targets)!=schemes:
            raise ValueError("Нет отдельного дневного плана для каждой схемы")
        scheme_plans = {}
        for s in sorted(schemes):
            part = [r for r in rows if r["scheme"]==s]
            local = plan_bridge(sum(total(part,"gp")),sum(total(part,"rev")),*targets[s])
            scheme_plans[s] = local
            if len(schemes)>1:
                for k in ("gp","rev"):
                    views["plan"][f"{s}_{k}"] = [local[k]["plan"],local[k]["actual"]]
    if "year" in case:
        views["year"] = {"gp":case["year"]}
    detail = financial(case["channel"],gp,rows,plan,case.get("year"),scheme_plans)
    for row in rows:
        if any(abs(a-b-c) > .010001 for a,b,c in zip(row["rev"],row["cost"],row["gp"])):
            raise ValueError("Валовая прибыль предложения не сходится")
    views.update(driver_views(rows,detail))
    if "inventory" in views and "capital" in views["inventory"]:
        detail["stock_value"] = views["inventory"]["capital"]
    bridge = factor_bridge(rows)
    detail["factors"] = bridge
    views["bridge"] = {k:[0,v] for k,v in bridge.items()}
    if "declining" in views:
        lost = [r for r in rows if change(r["gp"])<0]
        views["declining_bridge"] = {k:[0,v] for k,v in factor_bridge(lost).items()}
    return views, detail


def mandatory(views):
    """Always start with finance; follow specific symptoms, never scenario numbers."""
    names = ["base","plan","drivers","bridge"]
    base = views["base"]
    if "drivers" in views:
        if change(base["gp"]) < 0 or change(base["units"]) < 0 or views["drivers"]["declines"][1]:
            names += ["year","terms","funnel","inventory","returns"]
        if views["drivers"]["declines"][1] > 0:
            names += ["cab","terms"]
        if "clicks" in views.get("funnel",{}) and change(views["funnel"]["clicks"]) < 0:
            names.append("rating")
        if change(base["refunds"]) or "ads" in views:
            names += ["returns","ads"]
        if "capital" in views.get("inventory",{}):
            names.append("inventory")
    return list(dict.fromkeys(k for k in names if k in views))


def diagnose(v):
    """Primary observable mechanism. Never infer a causal link from a correlation."""
    def pair(group, key):
        return v.get(group,{}).get(key)
    def diff(group,key):
        p = pair(group,key)
        return change(p) if p is not None else None
    if v["base"]["days"] != [7,7]:
        return "incomplete"
    if "drivers" not in v:
        return "limited"
    d = diff("base","gp")
    gap = "plan" in v and diff("plan","gp") < 0
    local_gap = any(k.endswith("_gp") and change(values)<0 for k,values in v.get("plan",{}).items())
    loss = diff("drivers","declines")
    if diff("drivers","min_gp") < 0:
        if diff("base","refunds") > 0:
            return "returns"
        return "loss_promo" if diff("terms","promo") == 1 else "negative"
    if (gap or local_gap) and d >= 0:
        return "plan" if gap else "scheme_plan"
    if d >= 0 and loss:
        if d > 0:
            return "hidden"
        if diff("cab","market_gp") and diff("cab","same_sku_gp") == 0:
            return "market_shift"
        if diff("cab","cab_gp") and diff("cab","same_sku_gp") == 0:
            return "transfer"
        return "cannibalization"
    if d >= 0:
        if (diff("inventory","capital") or 0) > 0 and diff("base","units") <= 0:
            return "overstock"
        if (diff("ads","after") or 0) < 0:
            return "ad_drag"
        return "normal"
    if diff("base","refunds") > 0:
        return "late_returns" if (diff("returns","lag") or 0) > 0 else "returns"
    if (diff("inventory","empty") or 0) > 0 and pair("inventory","stock")[1] == 0:
        return "fbo_gap" if diff("cab","scheme_gp") and diff("cab","other_units") > 0 else "stockout"
    if (diff("ads","spend") or 0) > -d and diff("ads","after") < 0:
        return "ad_drag"
    if diff("bridge","price") < 0 and diff("bridge","cost") < 0:
        return "multiple" if diff("bridge","volume") < 0 else "price_cost"
    if diff("bridge","cost") < 0:
        return "cost"
    if diff("bridge","price") < 0:
        return "mix" if diff("base","rev") > 0 and 0 < diff("bridge","volume") < -diff("bridge","price") else "price"
    if (diff("rating","rating") or 0) < 0 and diff("funnel","clicks") < 0:
        return "rating_drop"
    if repeats(pair("base","gp"),pair("year","gp")) and (diff("funnel","shows") or 0) < 0:
        return "seasonal"
    if diff("funnel","shows") == 0 and diff("funnel","units") < 0:
        return "conversion"
    return "volume"


def priority(detail):
    """Comparable ruble magnitudes, never add plan, loss, weekly change or inventory."""
    if detail.get("plan"):
        kind,gap = "gap_mtd",detail["plan"]["gp"]["gap"]
        for scheme,amount in sorted(detail.get("scheme_shortfalls",{}).items()):
            if amount>gap:
                kind,gap = "gap_mtd:"+scheme,amount
        if gap > max(0,-detail["delta"],-detail.get("min_offer_gp",0)):
            return (kind,gap)
    if detail.get("min_offer_gp",0) < min(0,detail["delta"]):
        return ("negative",-detail["min_offer_gp"])
    if detail["delta"] < 0:
        return ("weekly",-detail["delta"])
    if detail["coverage"]["declines"]:
        return ("declines",detail["coverage"]["declines"])
    if change(detail.get("stock_value",[0,0])) > 0:
        return ("stock_value",change(detail["stock_value"]))
    if "ads" in detail:
        return ("after_ads",max(0,-change(detail["ads"]["after"])))
    return ("weekly",0)


def rank(cards, channel):
    if channel not in CHANNELS:
        raise ValueError("Нужен один канал")
    group = [c for c in cards if c["channel"] == channel and c["eligible"]]
    return sorted(group,key=lambda c:(c["priority"][0] in ("stock_value","after_ads"),
                                      -c["priority"][1],c["id"]))
