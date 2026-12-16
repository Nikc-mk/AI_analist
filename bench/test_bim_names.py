"""Contract of the BIM-facing lab tools, independent of the private model export."""
import sys
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bim_names import GP, field, named_row, query


ROOT = Path(__file__).resolve().parent


class Names(unittest.IsolatedAsyncioTestCase):
    def test_quantity_and_fractions(self):
        row = named_row(dict(category=4,sku=304,units=55,qty=7,buyout_rub_pct=12.5))
        self.assertEqual(row["'Справочник товар'[ПЛАН код]"],"P4")
        self.assertEqual(row["'Справочник товар'[Товар_Но]"],"304")
        self.assertEqual(row["Оборот факт API, шт"],7)
        self.assertEqual(row["стенд: продажи до возвратов, шт"],55)
        self.assertEqual(row["Выкупаемость факт API, %"],0.125)
        self.assertNotIn(field("category"),named_row(dict(g=31,category=31),True))

    def test_no_guessed_names_or_unallocated_plan(self):
        for dims,measures in [(["'Справочник товар'[Категория]"],[GP]),
                              ([field("category")],["ВП"]),
                              ([field("brand")],["Оборот план, руб"])]:
            with self.assertRaises(ValueError):
                query(None,dims,measures)

    def test_no_detail_plan_or_completion_rate(self):
        for dim in ("cab","fulfillment","brand","sku","warehouse","macro"):
            for metric in ("Оборот план, руб","Прибыль валовая план, руб","Оборот ВП, %","Прибыль валовая ВП, %"):
                with self.assertRaisesRegex(ValueError,"нет отдельного плана"):
                    query(None,[field(dim)],[metric])
                with self.assertRaisesRegex(ValueError,"нет отдельного плана"):
                    query(None,[],[metric],{field(dim):"X"})

    @unittest.skipUnless((ROOT/"private/shop.duckdb").exists(),"Сначала сгенерируй стенд")
    async def test_named_mcp(self):
        params = StdioServerParameters(command=sys.executable,args=[str(ROOT/"server.py")])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            async def call(tool,**args):
                r = await client.call_tool(tool,args)
                self.assertFalse(r.isError,str(r.content)[:400])
                data = r.structuredContent
                return data.get("result",data)
            catalog = await call("bim_catalog")
            signals = await call("bim_scan")
            signal = next(s for s in signals if s["стенд: загружено дней"]==7)
            filters = {k:signal[k] for k in (field("market"),field("channel"),field("category"))}
            split = await call("bim_query",dimensions=[],measures=[GP,"Прибыль валовая план, руб"],
                               filters={field("market"):"WB",field("category"):"P4"})
            self.assertEqual(len(split),4)
            self.assertEqual({row[field("channel")] for row in split},{"CL","ECOM"})
            markets = await call("bim_query",dimensions=[],measures=["Оборот план, руб"],
                                 filters={field("channel"):"CL",field("category"):"P4"})
            self.assertEqual(len(markets),6)
            self.assertEqual({row[field("market")] for row in markets},{"WB","Ozon","Яндекс Маркет"})
            self.assertTrue(all(row[field("channel")] in ("CL","ECOM") for row in signals))
            totals = await call("bim_query",dimensions=[field("plan_name")],
                                measures=catalog["measures"],filters=filters)
            self.assertEqual(len(totals),2)
            for i,row in enumerate(totals):
                self.assertTrue(set(catalog["measures"])<=row.keys())
                self.assertEqual(row[GP],signal[f"стенд: период {i}"][GP])
            for dim in catalog["dimensions"]:
                rows = await call("bim_query",dimensions=[dim],measures=[GP],filters=filters)
                self.assertTrue(rows and all(dim in r for r in rows))
                self.assertEqual(sum(r[GP] for r in rows),sum(r[GP] for r in totals))
            summary = await call("bim_detail",g=signal["стенд: ID сценария"])
            self.assertEqual(sum(r["Прибыль валовая план, руб"] for r in totals),
                             summary[0]["стенд: с начала месяца"]["Прибыль валовая план, руб"])
            g = signal["стенд: ID сценария"]
            cabinets = await call("detail",g=g,view="cab")
            self.assertGreater(len(cabinets),1)
            for i in (0,1):
                self.assertEqual(sum(r[f"gp{i}"] for r in cabinets),totals[i][GP])
            detail = await call("bim_detail",g=g,view="finance",cab=cabinets[0]["cab"])
            for row in detail:
                self.assertIsNotNone(row[GP])
                for name in ("Прибыль валовая план, руб","Оборот план, руб","Прибыль валовая ВП, %","Оборот ВП, %"):
                    self.assertIsNone(row[name])


if __name__=="__main__":
    unittest.main()
