"""Local integration checks; never contacts an actual SSAS instance."""
from datetime import date, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import duckdb
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import acceptance
import server


START = date(2026,6,1)
END = date(2026,6,14)
SCOPE = dict(channel="CL",market="WB",category="P4")
FACT_COLUMNS = ["Календарь[Дата]","Справочник кабинеты[Канал]","[rev]","[cost]","[gp]","[qty]",
                "Справочник кабинеты[Маркетплейс]","Справочник товар[ПЛАН код]","Справочник кабинеты[Схема работы]"]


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
                choices = '"DBS"' if channel=="CL" else '"FBO","FBP"'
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
                       lambda x:x["rows"][0].__setitem__(4,31),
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

    async def test_matrix(self):
        test = server.Analytics("TEST")
        prod = server.Analytics("PROD")
        matrix = {("CL","OZON"):{"DBS"}, ("CL","WB"):{"DBS"}, ("CL","YD"):{"DBS","FBS"},
                  ("ЕКОМ","OZON"):{"FBO","FBP","FBS"}, ("ЕКОМ","WB"):{"FBO","FBP"},
                  ("ЕКОМ","YD"):{"DBS","FBO","FBP","FBS"}}
        for (channel,market),allowed in matrix.items():
            for scheme in ("DBS","FBO","FBP","FBS"):
                scope = dict(market=market,channel=channel,scheme=scheme)
                if scheme not in allowed:
                    for service in (test,prod):
                        with patch.object(service.adapter,"daily") as read:
                            for mode in ("weekly","trend","mtd","p1"):
                                with self.assertRaisesRegex(ValueError,"допустимые схемы"):
                                    await service.investigate(str(END),**scope,mode=mode,category="P4")
                            read.assert_not_awaited()
                    continue
                for plan in (False,True):
                    query = server.dax(START,END,scope,plan)
                    self.assertIn(f"""TREATAS({{"{scheme}"}},'Справочник кабинеты'[Схема работы])""",query)
                result = await test.investigate("2026-05-14",**scope,mode="mtd")
                self.assertGreater(result["totals"]["plan_gp"],0)
                self.assertEqual(result["filters"]["scheme"],scheme)
                self.assertEqual(result["by_scheme"],{scheme:result["totals"]})
            all_schemes = await test.investigate("2026-05-14",market,channel,mode="mtd")
            self.assertEqual(set(all_schemes["by_scheme"]),allowed)
            for name in ("gp","rev","plan_gp","plan_rev","gap_gp","gap_rev"):
                self.assertEqual(all_schemes["totals"][name],sum(
                    part[name] for part in all_schemes["by_scheme"].values()))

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

    async def test_no_plan_below_plan_code(self):
        for environment in ("TEST","PROD"):
            service = server.Analytics(environment)
            with patch.object(service.adapter,"daily") as read:
                for detail in ({"cabinet":"Кабинет 1"},{"item":"301"},{"brand":"Бренд 1"}):
                    with self.assertRaisesRegex(ValueError,"Отдельного плана для кабинета"):
                        await service.investigate(str(END),**SCOPE,scheme="DBS",**detail,mode="mtd")
                read.assert_not_awaited()

    async def test_daily_plan_sums_and_matching_scope(self):
        data = fixture()
        data["rows"][-1][-2:] = [80,200]
        for environment in ("TEST","PROD"):
            service = server.Analytics(environment)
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
        a = dict(qty=10,rev=100,cost=60,gp=40)
        b = dict(qty=12,rev=132,cost=84,gp=48)
        self.assertEqual(server.factors(dict(previous=a,current=b)),
                         dict(volume=8,price=12,cost=-12,residual=0))

    async def test_environment_isolation(self):
        for value in (None,"","prod","AUTO"):
            with self.assertRaises(ValueError):
                server.Analytics(value)
        prod = server.Analytics("PROD")
        with tempfile.TemporaryDirectory() as tmp, patch.object(server,"HERE",Path(tmp)), \
                patch.object(server.DuckDBAdapter,"daily") as demo, patch.object(server,"fetch") as fetch:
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
            demo.assert_not_awaited()
            fetch.side_effect = None
            fetch.return_value = fixture()
            result = await prod.investigate(str(END),"WB","CL",category="P4",mode="mtd")
            self.assertEqual((result["environment"],result["source"]),("PROD","SSAS"))
            self.assertEqual(result["totals"]["gap_gp"],140)
            query = fetch.await_args.args[1]
            self.assertIn("""TREATAS({"WB"},'Справочник кабинеты'[Маркетплейс])""",query)
            self.assertIn("""TREATAS({"P4"},'Справочник товар'[ПЛАН код])""",query)
            self.assertNotIn("[Кабинет]",query)
            self.assertIn("""TREATAS({"DBS"},'Справочник кабинеты'[Схема работы])""",query)
            fetch.return_value = fixture() | {"source":"DuckDB"}
            with self.assertRaisesRegex(ValueError,"источник"):
                await prod.investigate(str(END),"WB","CL",category="P4",mode="mtd")

    async def test_same_calculations(self):
        args = dict(market="WB",channel="CL",category="P4",item="301",cabinet="Кабинет 1",brand="Бренд 1")
        end = "2026-05-28"
        with patch.object(server.SSASAdapter,"daily") as ssas:
            test = await server.Analytics("TEST").investigate(end,**args)
            ssas.assert_not_awaited()
            # One offer, not both cabinets or the entire group.
            with duckdb.connect(str(server.HERE.parent/"bench/private/shop.duckdb"),read_only=True) as db:
                rows = db.execute("""SELECT d::VARCHAR,'CL',revenue,cogs,revenue-cogs,units-refunds,
                    'WB','P4',fulfillment FROM sales
                    WHERE g=4 AND sku=301 AND cab=1 AND d BETWEEN '2026-05-15' AND '2026-05-28'""").fetchall()
            payload = dict(columns=FACT_COLUMNS,rows=rows,row_count=len(rows),truncated=False)
            ssas.return_value = payload, True
            prod = await server.Analytics("PROD").investigate(end,**args)
            self.assertIn("factors_rub",test)
            self.assertNotIn("plan_grain",test)
            self.assertNotIn("plan_gp",test["totals"]["current"])
            self.assertEqual(test,prod | {"environment":"TEST","source":"DuckDB"})
            ssas.return_value = payload, False
            self.assertNotIn("factors_rub",await server.Analytics("PROD").investigate(end,**args))

    async def test_incomplete_market(self):
        with duckdb.connect(str(server.HERE.parent/"bench/private/shop.duckdb"),read_only=True) as db:
            market,channel = db.execute("""SELECT market,channel FROM sales JOIN segments USING(g)
                GROUP BY g,market,channel HAVING max(d)<DATE '2026-06-14'""").fetchone()
        for mode in ("weekly","mtd"):
            with self.assertRaisesRegex(ValueError,"Неполный ряд"):
                await server.Analytics("TEST").investigate(str(END),market,channel,mode=mode)

    async def test_p1_same_scope_and_provenance(self):
        test = server.Analytics("TEST")
        prod = server.Analytics("PROD")
        for ch,delta in (("CL",-162260),("ЕКОМ",-680)):
            args = dict(market="WB",channel=ch,category="P4",mode="p1",end_date=str(END))
            stored = []
            daily = test.adapter.daily
            async def collect(*params):
                result = await daily(*params)
                stored.append(result)
                return result
            with patch.object(test.adapter,"daily",side_effect=collect):
                result = await test.investigate(**args)
            self.assertEqual(result["p1"]["delta"],delta)
            self.assertGreaterEqual(result["p1"]["coverage"]["share"],.80)
            self.assertIn("spend",result["p1"]["ads"])
            self.assertEqual(result["p1"]["unavailable"],["rating"])
            ledgers = result["p1"]["coverage"]["positions"]
            self.assertIn("clicks",ledgers[0]["observations"])
            self.assertIn("stock",ledgers[0]["observations"])
            with patch.object(prod.adapter,"daily",side_effect=stored):
                checked = await prod.investigate(**args)
            self.assertEqual(checked["p1"],result["p1"])
            with patch.object(prod.adapter,"daily",side_effect=[(v,False) for v,_ in stored]):
                limited = await prod.investigate(**args)
            self.assertNotIn("factors",limited["p1"]["coverage"]["positions"][0])
            data,_ = stored[-1]
            for bad in (data | {"truncated":True},data | {"rows":data["rows"][:-1],"row_count":len(data["rows"])-1}):
                with patch.object(prod.adapter,"daily",side_effect=[*stored[:-1],(bad,True)]):
                    with self.assertRaises(ValueError):
                        await prod.investigate(**args)
            if ch=="ЕКОМ":
                prior,_ = stored[2]
                column = prior["columns"].index(server.DIMS["scheme"])
                subset = [r for r in prior["rows"] if r[column]=="FBO"]
                changed = prior|dict(rows=subset,row_count=len(subset))
                with patch.object(prod.adapter,"daily",side_effect=[*stored[:2],(changed,True),stored[3]]):
                    with self.assertRaisesRegex(ValueError,"охват схем"):
                        await prod.investigate(**args)
                # Swapping the two schemes preserves the marketplace total, but breaks its breakdown.
                idx = data["columns"].index(server.DIMS["scheme"])
                rows = [r[:idx]+("FBP" if r[idx]=="FBO" else "FBO",)+r[idx+1:] for r in data["rows"]]
                with patch.object(prod.adapter,"daily",side_effect=[*stored[:-1],(data|dict(rows=rows),True)]):
                    with self.assertRaisesRegex(ValueError,"дневным контролем"):
                        await prod.investigate(**args)
        with patch.object(prod.adapter,"daily") as read:
            for filters in ({"item":"301"},{"cabinet":"Кабинет 1"},{"category":""}):
                with self.assertRaises(ValueError):
                    await prod.investigate(**(args | filters))
            read.assert_not_awaited()
        query = server.dax(START,END,SCOPE,False,True)
        self.assertIn("[Товар_Но]",query)
        self.assertIn("[Кабинет]",query)
        self.assertNotIn("plan_gp",query)

    async def test_no_cross_channel_totals(self):
        test = server.Analytics("TEST")
        with duckdb.connect(str(server.HERE.parent/"bench/private/shop.duckdb"),read_only=True,
                            config={"threads":3,"enable_external_access":False}) as db:
            for channel,first,last in (("CL",1,3),("ЕКОМ",11,16)):
                for category in ("P4",""):
                    answer = await test.investigate("2026-05-14","WB",channel,category,mode="mtd")
                    expected, = db.execute("""SELECT sum(revenue-cogs) FROM sales
                        WHERE d BETWEEN '2026-05-01' AND '2026-05-14' AND cab BETWEEN ? AND ?
                        AND (?='' OR sku BETWEEN 301 AND 400)""",[first,last,category]).fetchone()
                    self.assertEqual(answer["totals"]["gp"],expected)
                    groups = [4] if channel=="CL" else [41,43]
                    if not category:
                        groups = [2,4,6,8,10] if channel=="CL" else [1,3,5,7,9,41,43]
                    plan,rev = db.execute("""SELECT sum(plan_gp),sum(plan_revenue) FROM plans
                        WHERE d BETWEEN '2026-05-01' AND '2026-05-14' AND g IN ?""",[groups]).fetchone()
                    self.assertEqual(answer["totals"]["plan_gp"],plan)
                    self.assertEqual(answer["totals"]["plan_rev"],rev)
                    self.assertEqual(answer["filters"]["channel"],channel)
        with self.assertRaisesRegex(ValueError,"Неполный ряд"):
            await test.investigate("2026-05-14","WB","ЕКОМ","P4",cabinet="Кабинет 1")

    async def test_two_schemes_one_code(self):
        service = server.Analytics("TEST")
        parts = []
        for scheme,target,gap in (("FBO",4134000,680),("FBP",2067000,0),("",6201000,680)):
            args = dict(channel="ЕКОМ",market="WB",scheme=scheme,category="P4",end_date=str(END))
            checked = await service.investigate(**args,mode="mtd")
            mtd = checked["totals"]
            parts.append(mtd)
            self.assertEqual((mtd["plan_gp"],mtd["gap_gp"]),(target,gap))
            self.assertEqual(mtd["completion_pct_gp"],round(100*(target-gap)/target,2))
            result = await service.investigate(**args,mode="p1")
            p1 = result["p1"]
            self.assertEqual(p1["plan"]["gp"]["plan"],target)
            self.assertEqual(p1["scheme_shortfalls"],{"FBO":680} if gap else {})
            self.assertEqual(p1["delta"],-gap)
            if not scheme:
                self.assertEqual(checked["by_scheme"],{"FBO":parts[0],"FBP":parts[1]})
                for s in ("FBO","FBP"):
                    self.assertEqual(p1["plan_by_scheme"][s]["gp"]["gap"],checked["by_scheme"][s]["gap_gp"])
                    self.assertEqual(result["by_scheme"][s]["delta"]["gp"],-checked["by_scheme"][s]["gap_gp"])
        for k in ("rev","gp","plan_rev","plan_gp","gap_gp","gap_rev"):
            self.assertEqual(parts[0][k]+parts[1][k],parts[2][k])

    async def test_shared_contract(self):
        schemas = []
        for environment in ("TEST","PROD"):
            params = StdioServerParameters(command=sys.executable,
                args=[str(server.HERE/"server.py"),"--environment",environment])
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                tools = (await client.list_tools()).tools
                self.assertEqual([t.name for t in tools],["investigate"])
                schemas.append(tools[0].model_dump())
                self.assertEqual(set(tools[0].inputSchema["properties"]),
                    {"market","channel","scheme","end_date","mode","category","brand","item","cabinet"})
                self.assertIn("channel",tools[0].inputSchema["required"])
                props = tools[0].inputSchema["properties"]
                self.assertEqual(props["channel"]["enum"],["CL","ЕКОМ"])
                self.assertEqual(props["market"]["enum"],["OZON","WB","YD"])
                self.assertEqual(set(props["scheme"]["enum"]),{"","DBS","FBO","FBP","FBS"})
        self.assertEqual(*schemas)

    async def test_duckdb_mcp(self):
        params = StdioServerParameters(command=sys.executable,
            args=[str(server.HERE/"server.py"),"--environment","TEST"])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            request = {"market":"WB","end_date":"2026-05-23","category":"P4"}
            self.assertTrue((await client.call_tool("investigate",request)).isError)
            for channel in ("","OTHER","ECOM","CL,ЕКОМ",["CL","ЕКОМ"],None):
                self.assertTrue((await client.call_tool("investigate",request|{"channel":channel})).isError)
            request["channel"] = "CL"
            for invalid in ({"environment":"PROD"},{"group":4},{"brand":"X","mode":"mtd"},
                            {"cabinet":"Кабинет 1","mode":"mtd"},{"scheme":"FBO","mode":"mtd"},
                            {"market":"Ozon"},{"market":"Яндекс Маркет"},{"market":""},{"mode":"demo"},
                            {"category":"P4' OR true --"}):
                self.assertTrue((await client.call_tool("investigate",request|invalid)).isError)
            for mode,days in (("weekly",14),("trend",84),("mtd",23),("p1",14)):
                response = await client.call_tool("investigate",request|{"mode":mode,"scheme":"DBS"})
                self.assertFalse(response.isError,response.content)
                result = response.structuredContent or json.loads(response.content[0].text)
                self.assertEqual((result["environment"],result["source"]),("TEST","DuckDB"))
                self.assertEqual(result["rows"],days)
                self.assertEqual("signals" in result,mode=="trend")
                self.assertNotIn("raw",result)
                if mode=="mtd":
                    with duckdb.connect(str(server.HERE.parent/"bench/private/shop.duckdb"),read_only=True) as db:
                        expected, = db.execute("""SELECT sum(plan_gp) FROM plans WHERE g=4
                            AND d BETWEEN '2026-05-01' AND '2026-05-23'""").fetchone()
                    self.assertEqual(result["totals"]["plan_gp"],expected)


class ReleaseChecks(unittest.TestCase):
    def test_require_control_evidence(self):
        data = dict(environment="TEST",source="DuckDB",mode="weekly",rows=14,gp_check="ok",
                    filters=dict(market="WB",channel="CL",scheme="DBS",category="P4",item="",brand="",cabinet=""),
                    totals={"delta":{"gp":-162260}}) | {"from":"2026-06-01","to":"2026-06-14"}
        def call(result):
            return dict(type="tool",name="analytics_investigate",
                        state=dict(status="completed",input={"channel":"CL","scheme":"DBS"},content=[dict(text=json.dumps(result))]))
        acceptance.check_calls([call(data)],"critic","CL")
        for parts in ([{"type":"text","text":"ACCEPT"}],[call(data|{"to":"2026-06-13"})],
                      [call(data),call(data|{"filters":data["filters"]|{"channel":"ЕКОМ"}})],
                      [call(data|{"filters":data["filters"]|{"scheme":""}})],
                      [call(data|{"rows":12})],[call(data),call(data|{"source":"SSAS"})]):
            with self.assertRaises(ValueError):
                acceptance.check_calls(parts,"critic","CL")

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
