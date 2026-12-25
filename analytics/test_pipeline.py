"""Local contract checks; never contacts an actual SSAS instance."""
from datetime import date, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import acceptance
import server


START = date(2026,6,1)
END = date(2026,6,14)
SCOPE = dict(channel="CL",market="WB",category="P4")
FACT_COLUMNS = ["Календарь[Дата]","Справочник кабинеты[Канал]","[rev]","[cost]","[gp]","[qty]",
                "Справочник кабинеты[Маркетплейс]","Справочник товар[ПЛАН код]","Справочник кабинеты[Схема работы]"]
OFFER_KEYS = ["[Товар_Но]","[Кабинет]","[CabinetBlank]"]


def fixture():
    return {"columns":[*FACT_COLUMNS,"[plan_gp]","[plan_rev]"],
            "rows":[[(START+timedelta(days=i)).isoformat()+"T00:00:00","CL",100,70,30,1,"WB","P4","DBS",40,100]
                    for i in range(14)],"row_count":14,"truncated":False}


class Checks(unittest.IsolatedAsyncioTestCase):
    async def test_stdio(self):
        params = StdioServerParameters(command=sys.executable,args=[__file__,"fixture"])
        q = server.dax(START,END,SCOPE|{"category":'a"b'},True)
        self.assertIn('"a""b"',q)
        for channel in ("CL","ЕКОМ"):
            for plan in (False,True):
                query = server.dax(START,END,dict(market="WB",channel=channel),plan)
                self.assertIn(f"""TREATAS({{"{channel}"}},'Справочник кабинеты'[Канал])""",query)
                choices = ('"DBS"' if plan else '"C&C","DBS"') if channel=="CL" else '"FBO","FBP"'
                self.assertIn(f"""TREATAS({{{choices}}},'Справочник кабинеты'[Схема работы])""",query)
        for args in ({},{"channel":"OTHER"},{"channel":"ECOM"},{"channel":"CL","brand":"X"}):
            with self.assertRaises(ValueError):
                server.dax(START,END,{"market":"WB",**args},True)
        data = await server.fetch(params,server.dax(START,END,SCOPE,True),100)
        result = server.report(data,START,END,SCOPE,True,False)["totals"]
        self.assertEqual((result["completion_pct_gp"],result["gap_gp"]),(75,140))

    def test_bad_rows(self):
        for mutate in [lambda x:x.update(truncated=True),
                       lambda x:x["rows"][1].__setitem__(0,x["rows"][0][0]),
                       lambda x:x["rows"][0].__setitem__(1,"ЕКОМ"),
                       lambda x:x["rows"][0].__setitem__(4,None),
                       lambda x:x["rows"][0].__setitem__(3,None),
                       lambda x:x["rows"][0].__setitem__(6,"OZON"),
                       lambda x:x["rows"][0].__setitem__(7,"P5"),
                       lambda x:x["rows"][0].__setitem__(8,None),
                       lambda x:x["rows"][0].__setitem__(8,"FBO"),
                       lambda x:x["rows"][0].__setitem__(9,None),
                       lambda x:x["rows"][0].__setitem__(10,None),
                       lambda x:x["rows"].pop()]:
            data = fixture()
            mutate(data)
            with self.assertRaises(ValueError):
                server.table(data,START,END,SCOPE,True)

    async def test_b2b_and_sales_only_schemes_do_not_change_plans(self):
        prod = server.Analytics("PROD")
        for channel in ("CL","ЕКОМ"):
            for name in ("b2B-cab","cab_B2B","B2B"):
                with patch.object(prod.adapter,"daily") as read:
                    with self.assertRaises(ValueError):
                        await prod.investigate(str(END),"YD",channel,cabinet=name)
                    read.assert_not_awaited()
            for plan in (True,False):
                q = server.dax(START,END,dict(channel=channel,market="YD"),plan)
                self.assertEqual(q.count('LEN(__label) > 0 && LEFT(__label, 3) <> "B2B"'),1)
                self.assertNotIn("UnmappedSales",q)
                self.assertIn("LEFT(",q)
                self.assertIn("RIGHT(",q)
                if plan:
                    self.assertIn('"plan_gp", [Прибыль валовая план, руб]',q)
                    self.assertIn('"plan_rev", [Оборот план, руб]',q)
                    self.assertNotIn("Кабинет",q.split("SUMMARIZECOLUMNS(")[1].split('"rev",')[0])
                    self.assertEqual(q.count("KEEPFILTERS(__CabinetFilter)"),4)
        for mode in ("p1","mtd"):
            with patch.object(prod.adapter,"daily") as read:
                with self.assertRaises(ValueError):
                    await prod.investigate(str(END),"YD","CL",category="P4",scheme="express",mode=mode)
                read.assert_not_awaited()

    async def test_matrix(self):
        prod = server.Analytics("PROD")
        matrix = {("CL","OZON"):{"DBS"}, ("CL","WB"):{"DBS"}, ("CL","YD"):{"DBS","FBS"},
                  ("ЕКОМ","OZON"):{"FBO","FBP","FBS"}, ("ЕКОМ","WB"):{"FBO","FBP"},
                  ("ЕКОМ","YD"):{"DBS","FBO","FBP","FBS"}}
        for (channel,market),allowed in matrix.items():
            for scheme in ("DBS","FBO","FBP","FBS","C&C","express"):
                scope = dict(market=market,channel=channel,scheme=scheme)
                if channel=="CL" and (scheme=="C&C" or (market=="YD" and scheme=="express")):
                    self.assertIn(f'TREATAS({{"{scheme}"}}',server.dax(START,END,scope,False))
                    with self.assertRaises(ValueError):
                        server.dax(START,END,scope,True)
                    continue
                if scheme not in allowed:
                    with patch.object(prod.adapter,"daily") as read:
                        for mode in ("weekly","trend","mtd","p1"):
                            with self.assertRaisesRegex(ValueError,"допустимые схемы"):
                                await prod.investigate(str(END),**scope,mode=mode,category="P4")
                        read.assert_not_awaited()
                    continue
                for plan in (False,True):
                    query = server.dax(START,END,scope,plan)
                    self.assertIn(f"""TREATAS({{"{scheme}"}},'Справочник кабинеты'[Схема работы])""",query)

    def test_p1_direct_plan_requires_a_known_retail_cabinet_and_planned_scheme(self):
        plan = server.p1.plan_bridge(6,10,8,16)
        offer = dict(key="A",sku="T",channel="CL",market="YD",scheme="DBS",cab="A",
                     rev=[5,5],gp=[3,3],cost=[2,2])
        for channel, market, schemes in [
                ("CL","OZON",("DBS",)), ("CL","WB",("DBS",)), ("CL","YD",("DBS","FBS")),
                ("ЕКОМ","OZON",("FBO","FBP","FBS")), ("ЕКОМ","WB",("FBO","FBP")),
                ("ЕКОМ","YD",("DBS","FBO","FBP","FBS"))]:
            for scheme in schemes:
                row = offer | dict(channel=channel,market=market,scheme=scheme)
                self.assertEqual(server.p1.financial(channel,[3,3],[row],plan)["plan"]["gp"]["gap"],2)
        for market,scheme in (("OZON","C&C"),("WB","C&C"),("YD","C&C"),("YD","express")):
            row = offer | dict(market=market,scheme=scheme)
            with self.assertRaises(ValueError):
                server.p1.financial("CL",[3,3],[row],plan)
        for row in [offer | {"cab":"B2B-A"}, {k:v for k,v in offer.items() if k!="cab"}]:
            with self.assertRaises(ValueError):
                server.p1.financial("CL",[3,3],[row],plan)

    def test_blank_offers_are_not_assigned_to_the_named_offer_or_its_plan(self):
        plan = server.p1.plan_bridge(6,10,8,16)
        named = dict(key="A",sku="T",channel="CL",market="WB",scheme="DBS",cab="A",
                     rev=[5,5],gp=[3,3],cost=[2,2])
        for value in (None, "", " \t\u00a0"):
            unassigned = named | dict(key="excluded",cab=value,gp=[30,-30])
            result = server.p1.financial("CL",[3,3],[unassigned,named],plan)
            self.assertEqual(result["flags"],["A04"])
            self.assertEqual(result["plan"]["gp"]["gap"],2)
            self.assertNotIn("excluded",str(result))
            with self.assertRaises(ValueError):
                server.p1.financial("CL",[33,-27],[unassigned,named],plan)

        ledger = named | dict(units=[1,1],price=[5,5],unit_cost=[2,2],refunds=[0,0])
        case = dict(rows=[ledger],channel="CL",days=[7,7],gp=[3,3],plan=[8,16])
        mixed = case | dict(rows=[ledger,ledger | dict(cab=None,key="excluded")])
        self.assertEqual(server.p1.prepare(mixed),server.p1.prepare(case))

    def test_cl_p1_does_not_assign_central_signals_to_an_offer(self):
        f = dict(channel="CL",market="YD",category="P4")
        data = fixture()
        sales = [[r[0],"CL",*r[2:6],"YD","P4",s] for r in data["rows"] for s in ("DBS","FBS")]
        controls = server.daily_rows(data|dict(columns=FACT_COLUMNS,rows=sales,
                                                row_count=len(sales)),START,END,f,plan_scope=True)
        detail = data|dict(columns=FACT_COLUMNS+OFFER_KEYS+list(server.SIGNALS),
                           rows=[r+["T",r[8]+"-A",0]+([10,5,3,2,1] if r[8]=="DBS" else [None]*5)
                                 for r in sales],row_count=len(sales))
        offers = server.matched_offers(detail,f,controls)
        result = server.p1.financial("CL",[420,420],offers)
        self.assertTrue(set(server.SIGNALS)<=set(result["unavailable"]))
        self.assertNotIn("[Воронка показы]",server.dax(START,END,f,False,True,True,plan_scope=True))
        detail["rows"][0][4] = None
        with self.assertRaises(ValueError):
            server.matched_offers(detail,f,controls)

    def test_partial_scheme_or_code_is_not_a_complete_total(self):
        data = fixture()
        for row in data["rows"]:
            row[1],row[8] = "ЕКОМ","FBO"
        filters = {"channel":"ЕКОМ","market":"WB"}
        with self.assertRaisesRegex(ValueError,"отсутствуют схемы работы FBP"):
            server.table(data,START,END,filters,True)
        for code,scheme in (("P4","FBP"),("P5","FBO")):
            scope = filters if scheme=="FBP" else filters|{"scheme":"FBO"}
            rows = data["rows"]+[r[:7]+[code,scheme]+r[9:] for r in data["rows"]]
            full = data|dict(rows=rows,row_count=28)
            self.assertEqual(server.summary(server.table(full,START,END,scope,True),True)["plan_gp"],1120)
            with self.assertRaisesRegex(ValueError,"Неполный ряд"):
                server.table(full|dict(rows=rows[:-1],row_count=27),START,END,scope,True)
            with self.assertRaises(ValueError):
                server.table(full|dict(rows=rows[:-1]+[rows[0]]),START,END,scope,True)
        with self.assertRaisesRegex(ValueError,"Схема работы"):
            server.table(data,START,END,filters|{"scheme":"FBP"},True)

    def test_wb_impressions_are_unavailable_even_with_legacy_signal_columns(self):
        data = fixture()
        f = SCOPE | dict(channel="ЕКОМ", scheme="FBP")
        query = server.dax(START,END,f,False,True,True,plan_scope=True)
        self.assertNotIn("[Воронка показы]",query)
        self.assertIn("[Переходы в карточку]",query)
        for market in ("YD","OZON"):
            self.assertIn("[Воронка показы]",server.dax(START,END,f|dict(market=market),False,True,True))
        sales = [[r[0],"ЕКОМ",*r[2:8],"FBP"] for r in data["rows"]]
        controls = server.daily_rows(data|dict(columns=FACT_COLUMNS,rows=sales),START,END,f)
        columns = FACT_COLUMNS+OFFER_KEYS+["clicks","carts","orders","ads"]
        detail = [r+["T1","Cab",0,5,3,2,1] for r in sales]
        for extra in ([],["shows"]):
            values = [r+([0] if extra else []) for r in detail]
            offers = server.matched_offers(data|dict(columns=columns+extra,rows=values),f,controls)
            self.assertNotIn("shows",offers[0])
            self.assertEqual(offers[0]["clicks"],[35,35])
            self.assertIn("shows",server.p1.financial("ЕКОМ",[210,210],offers)["unavailable"])
        with self.assertRaises(ValueError):
            server.matched_offers(data|dict(columns=columns[:-1],rows=[r[:-1] for r in detail]),f,controls)

    def test_inventory_requires_an_explicit_ecom_fbo_slice(self):
        for channel, scheme in (("CL","DBS"),("CL","FBS"),("ЕКОМ","DBS"),("ЕКОМ","FBP"),
                                ("ЕКОМ","FBS"),("ЕКОМ",""),("ЕКОМ","FBO")):
            filters = dict(channel=channel,market="YD",scheme=scheme,category="P4")
            query = server.dax(START,END,filters,False,split=True,signals=True)
            self.assertIn("[Воронка показы]",query)
            for measure in ("ТМЗ свободный на конец периода, шт","ТМЗ транзит на конец периода, шт"):
                self.assertEqual(f"[{measure}]" in query,scheme=="FBO",filters)
            if not scheme:
                self.assertIn('TREATAS({"DBS","FBO","FBP","FBS"}',query)

    def test_unnamed_details_are_dropped_before_matching_named_controls(self):
        data = fixture()
        columns = FACT_COLUMNS+OFFER_KEYS
        for channel, scheme in (("CL","DBS"),("ЕКОМ","FBO")):
            filters = SCOPE|dict(channel=channel,scheme=scheme)
            rows = [[r[0],channel,*r[2:8],scheme] for r in data["rows"]]
            controls = server.daily_rows(data|dict(columns=FACT_COLUMNS,rows=rows),START,END,filters)
            detail = [r+["T1","Cab",0] for r in rows]
            for name in (None,""," \t\u00a0"):
                unassigned = detail[0].copy()
                unassigned[5], unassigned[10] = 30, name
                unassigned[11] = int(name is None)
                mixed = data|dict(columns=columns,rows=[unassigned,*detail],row_count=len(detail)+1)
                offers = server.matched_offers(mixed,filters,controls)
                self.assertEqual([(o["cab"],o["qty"]) for o in offers],[("Cab",[7,7])])

    def test_lost_cabinet_name_cannot_silently_remove_non_sales_signals(self):
        f = SCOPE|dict(channel="ЕКОМ",scheme="FBP")
        query = server.dax(START,END,f,False,True,True,plan_scope=True)
        self.assertIn('"CabinetBlank", IF(ISBLANK(',query)
        data = fixture()
        sales = [[r[0],"ЕКОМ",*r[2:8],"FBP"] for r in data["rows"]]
        controls = server.daily_rows(data|dict(columns=FACT_COLUMNS,rows=sales),START,END,f)
        named = [r+["T1","Cab",0,10,5,3,2,0] for r in sales]
        other = [[r[0],"ЕКОМ",0,0,0,0,*r[6:],"T1","Cab2",0,0,0,0,0,1] for r in sales]
        source = data|dict(columns=FACT_COLUMNS+OFFER_KEYS+list(server.SIGNALS),
                           rows=named+other,row_count=len(named)+len(other))
        offers = server.matched_offers(source,f,controls)
        self.assertEqual(offers[1]["ads"],[7,7])
        for r in other:
            r[10] = None
        with self.assertRaises(ValueError):
            server.matched_offers(source,f,controls)
        for r in other:
            r[11] = 1
        self.assertEqual(server.matched_offers(source,f,controls),offers[:1])

    def test_non_fbo_zero_cannot_become_a_stockout(self):
        data = fixture()
        ordinary = ["shows","clicks","carts","orders","ads"]
        for channel, scheme in (("CL","DBS"),("ЕКОМ","FBO")):
            filters = SCOPE|dict(channel=channel,scheme=scheme)
            rows = [[r[0],channel,*r[2:8],scheme] for r in data["rows"]]
            controls = server.daily_rows(data|dict(columns=FACT_COLUMNS,rows=rows),START,END,filters)
            columns = FACT_COLUMNS+OFFER_KEYS+[f"[{k}]" for k in ordinary]
            detail = [r+["T1","Cab",0,10,5,3,2,1] for r in rows]
            for name in (None,"B2B-Cab","Cab b2b"):
                wrong = [r.copy() for r in detail]
                for r in wrong:
                    r[10] = name
                with self.assertRaises(ValueError):
                    server.matched_offers(data|dict(columns=columns,rows=wrong),filters,controls)
            with_stock = data|dict(columns=columns+["[stock]","[transit]"],rows=[r+[0,1] for r in detail])
            if scheme=="DBS":
                with self.assertRaises(ValueError):
                    server.matched_offers(with_stock,filters,controls)
                offers = server.matched_offers(data|dict(columns=columns,rows=detail),filters,controls)
                self.assertNotIn("empty",offers[0])
                self.assertNotIn("A05",server.p1.financial(channel,[210,210],offers)["flags"])
            else:
                offers = server.matched_offers(with_stock,filters,controls)
                self.assertEqual(offers[0]["empty"],[7,7])
                self.assertEqual(offers[0]["transit"],[1,1])

    async def test_p1_rejects_mixed_sales_snapshots_before_reading_more(self):
        service = server.Analytics("PROD")
        for first, second, reason in ((1,"different","Версия данных изменилась"),
                                      (1,None,"не на всех этапах"),(None,1,"не на всех этапах"),
                                      (1,True,"Некорректная версия данных")):
            replies = [(fixture()|dict(data_version=v),False) for v in (first,second)]
            with patch.object(service.adapter,"daily",side_effect=replies) as read:
                with self.assertRaisesRegex(ValueError,reason):
                    await service.investigate(str(END),**SCOPE,mode="p1")
                self.assertEqual(read.await_count,2)

    async def test_mixed_ecom_sales_reconcile_even_without_version_metadata(self):
        async def daily(start,end,filters,plan,split=False,*,plan_scope=False):
            extra = ["[plan_gp]","[plan_rev]"] if plan else OFFER_KEYS if split else []
            rows = []
            for i in range((end-start).days+1):
                for scheme,gp in (("FBO",10),("FBP",20)):
                    if plan and scheme=="FBP" and i in revised_days:
                        gp += .01
                    rows.append([str(start+timedelta(days=i)),"ЕКОМ",100,70,gp,1,"WB","P4",scheme]+
                                 ([30,100] if plan else ["T1","Cab",0] if split else []))
            return dict(columns=FACT_COLUMNS+extra,rows=rows,row_count=len(rows),truncated=False), False

        service = server.Analytics("PROD")
        args = SCOPE|dict(channel="ЕКОМ",mode="p1")
        revised_days = set()
        with patch.object(service.adapter,"daily",side_effect=daily):
            result = await service.investigate(str(END),**args)
            self.assertEqual(result["totals"]["current"]["gp"],210)
            self.assertEqual(set(result["by_scheme"]),{"FBO","FBP"})
            self.assertNotIn("A05",result["p1"]["flags"])
            self.assertIn("empty",result["p1"]["unavailable"])
            self.assertIn("TMZ-01",str(result["p1"]["limits"]))
            for revised_days in (set(range(14)),{0,7}):
                with self.assertRaisesRegex(ValueError,"MTD"):
                    await service.investigate(str(END),**args)

    async def test_no_plan_below_plan_code(self):
        service = server.Analytics("PROD")
        with patch.object(service.adapter,"daily") as read:
            for detail in ({"cabinet":"Кабинет 1"},{"item":"301"},{"brand":"Бренд 1"}):
                for mode in ("mtd","p1"):
                    with self.assertRaisesRegex(ValueError,"Отдельного плана для кабинета"):
                        await service.investigate(str(END),**SCOPE,scheme="DBS",**detail,mode=mode)
            read.assert_not_awaited()

    async def test_daily_plan_sums_and_matching_scope(self):
        data = fixture()
        data["rows"][-1][-2:] = [80,200]
        service = server.Analytics("PROD")
        with patch.object(service.adapter,"daily",return_value=(data,True)) as read:
            result = await service.investigate(str(END),**SCOPE,mode="mtd")
            self.assertEqual(read.await_args.args[:2],(START,END))
            self.assertEqual(result["plan_grain"],["'Справочник кабинеты'[Канал]",
                "'Справочник кабинеты'[Маркетплейс]","'Справочник кабинеты'[Схема работы]",
                "'Справочник товар'[ПЛАН код]","'Календарь'[Дата]"])
            totals = result["totals"]
            self.assertEqual((totals["plan_gp"],totals["plan_rev"]),(600,1500))
            self.assertEqual((totals["completion_pct_gp"],totals["completion_pct_rev"]),(70,93.33))

    def test_factor_bridge(self):
        a = dict(qty=10,rev=100,cost=75,gp=40)
        b = dict(qty=12,rev=132,cost=80,gp=36)
        self.assertEqual(server.factors(dict(previous=a,current=b)),
                         dict(volume=8,unit_gp=-12,residual=0))
        self.assertEqual(server.p1.scenario(12,12,1.12,.48)["required_units"],28)

    async def test_unit_gp_uses_unrounded_totals(self):
        data = fixture()
        data["columns"] = FACT_COLUMNS
        data["rows"] = [row[:-2] for row in data["rows"]]
        for i,row in enumerate(data["rows"]):
            row[4:6] = [1,1] if i<7 else [11,11]
        data["rows"][0][4] = 1.004
        data["rows"][7][4] = 11.044
        service = server.Analytics("PROD")
        with patch.object(service.adapter,"daily",return_value=(data,True)):
            r = await service.investigate(str(END),**SCOPE,item="T1",cabinet="Cab")
        self.assertEqual(r["factors_rub"],dict(volume=70.04,unit_gp=0,residual=0))

    async def test_api_profit_not_implied_by_cost_in_all_production_paths(self):
        async def daily(start,end,filters,plan,split=False,*,plan_scope=False):
            extra = ["[plan_gp]","[plan_rev]"] if plan else OFFER_KEYS if split else []
            rows = []
            for i in range((end-start).days+1):
                day = start+timedelta(days=i)
                # Revenue and revenue minus cost both rise. GP and GP/unit fall.
                measures = [120,60,27,2] if (end-day).days<7 else [100,65,33,1]
                rows.append([str(day),"CL",*measures,"WB","P4","DBS"]+
                             ([40,140] if plan else ["T1","Cab",0] if split else []))
            return dict(columns=FACT_COLUMNS+extra,rows=rows,row_count=len(rows),truncated=False), True

        service = server.Analytics("PROD")
        with patch.object(service.adapter,"daily",side_effect=daily):
            for mode in ("weekly","trend","mtd","p1"):
                filters = {"item":"T1","cabinet":"Cab"} if mode in ("weekly","trend") else {}
                result = await service.investigate(str(END),**SCOPE,**filters,mode=mode)
                self.assertIn("условн", result["cost_note"])
                if mode=="mtd":
                    self.assertEqual(result["totals"]["gap_gp"],140)
                else:
                    self.assertEqual(result["totals"]["delta"]["gp"],-42)
                if filters:
                    self.assertEqual(result["factors_rub"],dict(volume=231,unit_gp=-273,residual=0))
                if mode=="p1":
                    p = result["p1"]
                    self.assertFalse(result["version_checked"])
                    self.assertIn("SALES-01",str(p["limits"]))
                    self.assertIn("A03",p["flags"])
                    self.assertTrue(p["checked_facts"])
                    entry = p["coverage"]["positions"][0]
                    self.assertEqual(entry["factors"],dict(volume=231,unit_gp=-273,residual=0))
                    self.assertNotIn("required_price",entry.get("scenario",{}))
                    self.assertNotIn("price_step",entry.get("scenario",{}))
        controls = server.daily_rows((await daily(START,END,SCOPE,False))[0],START,END,SCOPE)
        split = (await daily(START,END,SCOPE,False,True))[0]
        split["rows"][1][4] += 1
        with self.assertRaisesRegex(ValueError,"дневным контролем"):
            server.matched_offers(split,SCOPE,controls)
        split["rows"][1][4] -= 1
        for row in split["rows"][7:]:
            row[2] += .01
        with self.assertRaisesRegex(ValueError,"недел"):
            server.matched_offers(split,SCOPE,controls)

    async def test_decline_matches_across_modes(self):
        # GP falls by one ruble per day. Each day of the last week is 7 ₽ below its peer.
        async def daily(start,end,filters,plan,split=False,*,plan_scope=False):
            query = server.dax(start,end,filters,plan,split,plan_scope=plan_scope)
            self.assertEqual('"C&C"' in query, not (plan or plan_scope))
            self.assertIn('LEN(__label) > 0',query)
            self.assertNotIn('"UnmappedSales"',query)
            statements.append(query)
            extra = ["[plan_gp]","[plan_rev]"] if plan else OFFER_KEYS if split else []
            rows = []
            for i in range((end-start).days+1):
                day = start+timedelta(days=i)
                gp = 31+(end-day).days
                row = [str(day),"CL",100+gp,100,gp,1,"WB","P4","DBS"]
                rows.append(row+([40,140] if plan else ["T1","Тестовый кабинет",0] if split else []))
            return dict(columns=FACT_COLUMNS+extra,rows=rows,row_count=len(rows),truncated=False,
                        data_version="PRIVATE_VERSION"), False

        service = server.Analytics("PROD")
        with patch.object(service.adapter,"daily",side_effect=daily):
            for mode in ("weekly","trend","p1"):
                statements = []
                result = await service.investigate(str(END),**SCOPE,mode=mode)
                self.assertEqual((result["environment"],result["source"]),("PROD","SSAS"))
                self.assertEqual(result["totals"]["delta"]["gp"],-49)
                self.assertEqual(result["rows"],84 if mode=="trend" else 14)
                if mode=="trend":
                    self.assertEqual(result["signals"]["trend_gp_rub_per_day"],-1)
                if mode=="p1":
                    self.assertEqual(len(statements),4)
                    for q in statements:
                        self.assertNotIn('"C&C"',q)
                        self.assertIn('"B2B"',q)
                    self.assertTrue(result["version_checked"])
                    self.assertNotIn("PRIVATE_VERSION",str(result))
                    self.assertEqual(result["p1"]["delta"],-49)
                    self.assertEqual(result["p1"]["scheme_shortfalls"],{"DBS":35})

    async def test_environment_isolation(self):
        for value in (None,"","prod","AUTO","TEST"):
            with self.assertRaises(ValueError):
                server.Analytics(value)
        prod = server.Analytics("PROD")
        with tempfile.TemporaryDirectory() as tmp, patch.object(server,"HERE",Path(tmp)), \
                patch.object(server,"fetch") as fetch:
            path = Path(tmp)/"ssas.local.json"
            for cfg in (None,{"validated":False}):
                if cfg:
                    path.write_text(json.dumps(cfg))
                with self.assertRaisesRegex(ValueError,"Нет данных"):
                    await prod.investigate(str(END),"WB","CL")
            fetch.assert_not_awaited()
            path.write_text(json.dumps(dict(validated=True,python=sys.executable,server="fixture",catalog="fixture",
                                            validated_plan_channels=["CL"])))
            with self.assertRaisesRegex(ValueError,"план"):
                await prod.investigate(str(END),"WB","ЕКОМ",mode="mtd")
            fetch.assert_not_awaited()
            fetch.side_effect = TimeoutError()
            with self.assertRaisesRegex(ValueError,"Нет данных"):
                await prod.investigate(str(END),"WB","CL")
            fetch.side_effect = None
            fetch.return_value = fixture()
            result = await prod.investigate(str(END),"WB","CL",category="P4",mode="mtd")
            self.assertEqual((result["environment"],result["source"]),("PROD","SSAS"))
            self.assertEqual(result["totals"]["gap_gp"],140)
            query = fetch.await_args.args[1]
            self.assertIn("""TREATAS({"WB"},'Справочник кабинеты'[Маркетплейс])""",query)
            self.assertIn("""TREATAS({"P4"},'Справочник товар'[ПЛАН код])""",query)
            self.assertNotIn("[Кабинет]",query.split("SUMMARIZECOLUMNS(")[1].split('"rev",')[0])
            self.assertIn("""TREATAS({"DBS"},'Справочник кабинеты'[Схема работы])""",query)
            for mismatch in ({"source":"OTHER"},{"environment":"OTHER"}):
                fetch.return_value = fixture() | mismatch
                with self.assertRaisesRegex(ValueError,"источник"):
                    await prod.investigate(str(END),"WB","CL",category="P4",mode="mtd")

    async def test_mcp_contract(self):
        params = StdioServerParameters(command=sys.executable,
            args=[str(server.HERE/"server.py"),"--environment","PROD"])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            self.assertEqual([t.name for t in tools],["investigate"])
            props = tools[0].inputSchema["properties"]
            self.assertEqual(set(props),
                {"market","channel","scheme","end_date","mode","category","brand","item","cabinet"})
            self.assertIn("channel",tools[0].inputSchema["required"])
            self.assertEqual(props["channel"]["enum"],["CL","ЕКОМ"])
            self.assertEqual(props["market"]["enum"],["OZON","WB","YD"])
            self.assertEqual(set(props["scheme"]["enum"]),{"","DBS","FBO","FBP","FBS","C&C","express"})
            for args in ({"cabinet":"b2b-private"},{"scheme":"express","mode":"mtd"}):
                reply = await client.call_tool("investigate",dict(end_date=str(END),market="YD",channel="CL",**args))
                self.assertTrue(reply.isError)
                self.assertNotIn("private",reply.content[0].text)


class ReleaseChecks(unittest.TestCase):
    def test_release_drift(self):
        baseline = dict(model="a",profiles="b",mcp="c")
        for candidate in (baseline|{"profiles":"x"},baseline|{"new":"x"},{"model":"a","profiles":"b"}):
            with self.assertRaises(ValueError):
                acceptance.compare(baseline,candidate)


if __name__=="__main__":
    if sys.argv[1:]==["fixture"]:
        from mcp.server.fastmcp import FastMCP
        fake = FastMCP("fixture",log_level="WARNING")

        @fake.tool()
        def execute_query(query:str,max_rows:int) -> str:
            return json.dumps(fixture())

        fake.run()
    else:
        unittest.main()
