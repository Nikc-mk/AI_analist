"""MCP integration check, not an LLM score. Classify without seeing the private key."""
import json
import time


async def check(groups,call,private):
    start = time.monotonic()
    predictions = {}
    calls = 1
    if len(groups)!=30:
        raise ValueError("Ожидалось 30 групп")
    for r in groups:
        g = r["g"]
        async def detail(view,sku=0):
            nonlocal calls
            calls += 1
            return await call("detail",g=g,view=view,sku=sku)
        s = (await detail("summary"))[0]
        for k in ("0","1"):
            if s["revenue"+k]-s["cogs"+k]!=r["gp"+k]:
                raise ValueError(f"Расхождение итогов g={g}")
            if s["units"+k]-s["refunds"+k]!=s["qty"+k]:
                raise ValueError(f"Расхождение возвратов g={g}")
        if s["plan_gp_mtd"]-s["gp0"]-s["gp1"]!=r["gap_mtd"]:
            raise ValueError(f"Расхождение плана g={g}")
        delta = r["gp1"]-r["gp0"]
        if r["day_count"]<7:
            cause,delta = "incomplete",None
        elif r["worst_offer_gp"]<0:
            for k,week in enumerate(await detail("finance")):
                if week["Прибыль валовая факт API, руб"]!=r["gp"+str(k)]:
                    raise ValueError("Не совпадает ВП в слое BIM")
                if week["Прибыль валовая план, руб"] is None:
                    raise ValueError("Нет плана группы")
            cause = "negative"
        elif s["refunds1"]>s["refunds0"]:
            cause = "returns"
        elif delta==0:
            if r["worst_offer_delta"]<0:
                cabs = await detail("cab")
                if sum(t["delta"] for t in cabs)!=0 or min(t["delta"] for t in cabs)>=0:
                    raise ValueError("Не подтверждён перенос")
                cause = "transfer"
            else:
                cause = "plan" if r["gap_mtd"]>0 else "normal"
        elif s["qty1"]==s["qty0"] and s["cogs1"]>s["cogs0"]:
            cause = "cost"
        elif r["revenue_change"]>0 and delta<0:
            cause = "mix"
        elif (await detail("year"))[0]["delta"]==delta:
            cause = "seasonal"
        else:
            top = (await detail("sku"))[0]
            days = await detail("daily",top["sku"])
            inv = await detail("inventory",top["sku"])
            funnel = await detail("funnel",top["sku"])
            traffic = await detail("traffic",top["sku"])
            ads = await detail("ads",top["sku"])
            balance = await detail("balance",top["sku"])
            finance = await detail("finance",top["sku"])
            for k,t in enumerate(traffic):
                if finance[k]["Прибыль валовая план, руб"] is not None:
                    raise ValueError("Размножен план на уровне товара")
                if (balance[k]["ТМЗ свободный на конец периода, шт"]!=inv[k]["closing_stock"]
                    or t["Воронка CTR, %"]!=funnel[k]["carts"]/funnel[k]["impressions"]
                    or ads[k]["CTR по РК, %"]!=ads[k]["Клики по РК"]/ads[k]["Показы по РК"]):
                    raise ValueError("Расхождение снимка или CTR")
            if inv[1]["closing_stock"]!=days[-1]["stock"] or funnel[1]["gp"]!=top["gp1"]:
                raise ValueError("Расхождение с детализацией SKU")
            if len(days)==14 and all(d["stock"]==0 for d in days[-7:]):
                if inv[1]["zero_stock_days"]!=7 or inv[1].get("potential_gp_rub")!=-delta:
                    raise ValueError("Не совпала контрольная оценка дефицита")
                cause = "stockout"
            elif s["impressions1"]==s["impressions0"] and s["units1"]<s["units0"]:
                stages = set()
                for row in await detail("sku"):
                    a,b = await detail("funnel",row["sku"])
                    stages.add(next((key for key in ("clicks","carts","orders") if b[key]<a[key]),None))
                if stages!={"clicks","carts","orders"}:
                    raise ValueError("Не выявлены все три этапа снижения конверсии")
                if inv[1]["zero_stock_days"] or not (funnel[1]["sales_per_impression_pct"] <
                                                     funnel[0]["sales_per_impression_pct"]):
                    raise ValueError("Не подтверждено снижение продаж на показ при наличии")
                cause = "conversion"
            else:
                cause = "unknown"
        predictions[str(g)] = dict(cause=cause,delta=delta,
            problem=cause not in ("normal","transfer","seasonal","incomplete"))
    key = json.loads((private/"answers.json").read_text())
    neutral = dict(cause="normal",delta=0,problem=False)
    wrong = [g for g in map(str,range(1,31)) if predictions.get(g)!=key["answers"].get(g,neutral)]
    result = dict(mode="offline",seed=key["seed"],groups=len(groups),mcp_calls=calls,
                  seconds=round(time.monotonic()-start,2),errors=wrong)
    print(result)
    (private/"offline.json").write_text(json.dumps(dict(result,predictions=predictions),indent=2))
    if wrong:
        raise SystemExit(1)
