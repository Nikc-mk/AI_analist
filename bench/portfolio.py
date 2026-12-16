"""Reconcile a temporary DuckDB/MCP ledger before exposing observations to a solver."""
from hybrid_data import dataset, scout, initial


def offers(raw, channel):
    out = []
    for a,b in zip(raw[::2],raw[1::2],strict=True):
        if (a["week_id"],b["week_id"]) != (0,1):
            raise ValueError("Не совпадают периоды")
        for r in (a,b):
            if (r.get("channel",channel)!=channel or r["days_loaded"]!=7 or r.get("records",7)!=7
                    or any(r.get(k)!=a.get(k) for k in ("sku","cab","scheme","market"))):
                raise ValueError("Смена канала, позиции или неполный календарь")
        key = "/".join(str(a.get(k,"")) for k in ("market","cab","scheme","sku"))
        row = dict(key=key,channel=channel,**{k:a[k] for k in ("sku","market","scheme","cab") if k in a})
        for k in ("rev","cost","gp","units","refunds","price","unit_cost","shows","clicks","carts",
                  "orders","stock","transit","empty","ads","capital"):
            if k in a:
                row[k] = [a[k],b[k]]
        if "promo" in a:
            row["promo"] = [int(a["promo"]),int(b["promo"])]
            row["rating"] = [a["rating_start"],b["rating_end"]]
            row["stock"] = [a["closing_stock"],b["closing_stock"]]
            row["empty"] = [a["empty_days"],b["empty_days"]]
            row["rev"] = [a["revenue"],b["revenue"]]
            row["cost"] = [a["cogs"],b["cogs"]]
            if b["lag_days"] is not None:
                row["lag"] = [0,b["lag_days"]]  # level relative to zero, not a prior lag
        out.append(row)
    return out


async def development(seed):
    events = []
    cases, gold = [], {}
    async with dataset(seed,events) as (call,keys,scales):
        records = await scout(call,keys,seed,events)
        # Include every quiet group too, retaining original H01–H25 for historical comparisons.
        used = {c["g"] for c in records}
        for row in events[0]["rows"]:
            if row["g"] not in used:
                c = await initial(call,row,events)
                c["refs"].insert(0,0)
                records.append(c | {"id":f"H{len(records)+1:02}"})
        for c in records:
            g, f, ch = c["g"], c["finance"], c["channel"]
            ref = (ch or "MASK")+"-"+c["id"]
            case = dict(id=ref,label=c["label"],channel=ch,days=f["days"])
            cases.append(case)
            if g is None:
                case.update(extract=c["hints"],gp=f["gp"])
                gold[ref] = dict(cause="limited",problem=True,delta=None)
                continue
            k = keys.get(str(g),dict(cause="normal",problem=False,delta=0))
            gold[ref] = dict(cause=k["cause"],problem=k["problem"],
                             delta=None if k["delta"] is None else k["delta"]*scales[g])
            if f["delta"] is None:
                continue
            summary = events[c["refs"][1]]["rows"]
            case["gp"] = f["gp"]
            if g <= 30:
                raw = await call("offer_weeks",g=g,channel=ch)
                signal, = [r for r in events[c["refs"][0]]["rows"] if r["g"]==g]
                if not raw or any(any(r[k]!=signal[k] for k in ("channel","market","scheme")) for r in raw):
                    raise ValueError("Предложения не соответствуют срезу дневного плана")
                prior, = await call("detail",g=g,view="year")
                if prior["days0"]==prior["days1"]==7:
                    case["year"] = [prior["gp0"],prior["gp1"]]
                finance = await call("detail",g=g,view="finance")
                amounts = ("Прибыль валовая план, руб","Оборот план, руб")
                if (len(finance)!=2 or any(x["days_loaded"]!=7 or x["week_id"]!=w or
                        any(x[name] is None for name in amounts) for w,x in enumerate(finance))):
                    raise ValueError("Нет полных недель плана")
                daily = await call("detail",g=g,view="daily")
                if ([r["day_id"] for r in daily]!=[f"2026-06-{i:02}" for i in range(1,15)]
                        or any(r[k]!=signal[k] for r in daily for k in ("channel","market","scheme","category"))):
                    raise ValueError("Даты или срез дневного плана не совпадают с контрольным запросом")
                for w,week in enumerate(finance):
                    days = daily[w*7:w*7+7]
                    for field,name in zip(("plan_gp","plan_revenue"),amounts):
                        if any(r[field] is None for r in days) or sum(r[field] for r in days)!=week[name]:
                            raise ValueError("Дневной план не совпадает с неделей")
                case["plan"] = [sum(x[name] for x in finance) for name in amounts]
                case["plan_by_scheme"] = {signal["scheme"]:case["plan"]}
                if case["plan"] != [summary[0]["plan_gp_mtd"],summary[0]["plan_revenue_mtd"]]:
                    raise ValueError("Планы не совпадают с контрольным итогом")
            else:
                raw = summary
            case["rows"] = offers(raw,ch)
    return cases,gold
