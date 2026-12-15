"""Local integration checks; never contacts an actual SSAS instance."""
from datetime import date, timedelta
import json
import sys
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import server


START = date(2026,6,1)
END = date(2026,6,14)


def fixture():
    return {"columns":["Календарь[Дата]","[rev]","[cost]","[gp]","[qty]","[plan_gp]","[plan_rev]"],
            "rows":[[(START+timedelta(days=i)).isoformat()+"T00:00:00",100,70,30,1,40,100]
                    for i in range(14)],"row_count":14,"truncated":False}


class Checks(unittest.IsolatedAsyncioTestCase):
    async def test_stdio(self):
        params = StdioServerParameters(command=sys.executable,args=[__file__,"fixture"])
        q = server.dax(START,END,{"market":'a"b'},True)
        self.assertIn('"a""b"',q)
        with self.assertRaises(ValueError):
            server.dax(START,END,{"brand":"X"},True)
        data = await server.fetch(params,q,100)
        result = server.report(data,START,END,True,False)["totals"]
        self.assertEqual((result["completion_pct_gp"],result["gap_gp"]),(75,140))

    def test_bad_rows(self):
        for mutate in [lambda x:x.update(truncated=True),
                       lambda x:x["rows"][1].__setitem__(0,x["rows"][0][0]),
                       lambda x:x["rows"][0].__setitem__(3,None),
                       lambda x:x["rows"][0].__setitem__(3,31),
                       lambda x:x["rows"].pop()]:
            data = fixture()
            mutate(data)
            with self.assertRaises(ValueError):
                server.table(data,START,END,True)

    def test_factor_bridge(self):
        a = dict(qty=10,rev=100,cost=60,gp=40)
        b = dict(qty=12,rev=132,cost=84,gp=48)
        self.assertEqual(server.factors(dict(previous=a,current=b)),
                         dict(volume=8,price=12,cost=-12,residual=0))

    async def test_duckdb_mcp(self):
        params = StdioServerParameters(command=sys.executable,args=[str(server.HERE/"server.py")])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            request = {"group":1,"view":"bim","dimensions":["'Справочник товар'[Бренд]"],
                       "measures":["Прибыль валовая факт API, руб"]}
            response = await client.call_tool("demo",request)
            self.assertFalse(response.isError,response.content)
            result = response.structuredContent or json.loads(response.content[0].text)
            self.assertEqual(result["filters"]["'Справочник товар'[ПЛАН код]"],"P1")
            self.assertIn("'Справочник товар'[Бренд]",result["result"][0])
            self.assertIn("Прибыль валовая факт API, руб",result["result"][0])
            response = await client.call_tool("demo",{"group":31,"view":"summary"})
            self.assertFalse(response.isError,response.content)
            paired = (response.structuredContent or json.loads(response.content[0].text))["result"]
            self.assertEqual([r["стенд: период"] for r in paired],[0,1,0,1])
            for row in paired:
                self.assertIn("'Справочник товар'[Товар_Но]",row)
                self.assertEqual(row["стенд: ВП за вычетом рекламы"],
                                 row["Оборот факт API, руб"]-row["Себестоимость факт API, руб"]-row["Расходы по РК"])
            # At most one group is incomplete, regardless of seed.
            for g in (1,2):
                res = await client.call_tool("demo",{"group":g})
                if not res.isError:
                    result = res.structuredContent or json.loads(res.content[0].text)
                    self.assertEqual(result["rows"],84)
                    self.assertIn("signals",result)
                    self.assertNotIn("raw",result)
                    for view in ("finance","traffic","ads","balance","funnel","inventory"):
                        response = await client.call_tool("demo",{"group":g,"view":view,"sku":(g-1)*100+1})
                        self.assertFalse(response.isError,response.content)
                        rows = (response.structuredContent or json.loads(response.content[0].text))["result"]
                        self.assertEqual(len(rows),2)
                        if view=="finance":
                            self.assertIsNone(rows[1]["Прибыль валовая план, руб"])
                    return
            self.fail("Не удалось получить контрольный результат")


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
