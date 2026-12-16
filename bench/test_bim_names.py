"""Contract of the BIM-facing lab tools, independent of the private model export."""
import sys
import unittest
from pathlib import Path

import duckdb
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
        for dim in ("cab","brand","sku","warehouse","macro"):
            for metric in ("Оборот план, руб","Прибыль валовая план, руб","Оборот ВП, %","Прибыль валовая ВП, %"):
                with self.assertRaisesRegex(ValueError,"нет отдельного плана"):
                    query(None,[field(dim)],[metric])
                with self.assertRaisesRegex(ValueError,"нет отдельного плана"):
                    query(None,[],[metric],{field(dim):"X"})

    def test_invalid_scope_before_sql(self):
        for channel,market,scheme in (("ECOM","WB","FBO"),("CL","OZON","FBO"),
                                      ("ЕКОМ","WB","FBS"),("CL","YD","FBP")):
            filters = {field("channel"):channel,field("market"):market,field("scheme"):scheme}
            with self.assertRaisesRegex(ValueError,"сочетание"):
                query(None,[],[GP],filters)

    @unittest.skipUnless((ROOT/"private/shop.duckdb").exists(),"Сначала сгенерируй стенд")
    def test_missing_plan_day_cannot_be_hidden_by_another_scheme(self):
        with duckdb.connect(str(ROOT/"private/shop.duckdb"),read_only=True) as db:
            db.execute("""CREATE TEMP VIEW "План продажи МП" AS
                SELECT * FROM shop.main."План продажи МП"
                WHERE NOT (source_base_marketplace_name_sales_model_key='MP:WB:ЕКОМ:FBP'
                           AND plan_code='P4' AND report_date=DATE '2026-06-08')""")
            def rows(sql,args):
                result = db.execute(sql,args)
                return [dict(zip([c[0] for c in result.description],r)) for r in result.fetchall()]
            filters = {field("market"):"WB",field("category"):"P4",field("channel"):"ЕКОМ"}
            with self.assertRaisesRegex(ValueError,"Неполный дневной план"):
                query(rows,[],["Прибыль валовая план, руб"],filters)
            self.assertEqual(len(query(rows,[],[GP],filters)),2)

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
            filters = {k:signal[k] for k in (field("market"),field("channel"),field("scheme"),field("category"))}
            split = await call("bim_query",dimensions=[],measures=[GP,"Прибыль валовая план, руб"],
                               filters={field("market"):"WB",field("category"):"P4"})
            self.assertEqual(len(split),4)
            self.assertEqual({row[field("channel")] for row in split},{"CL","ЕКОМ"})
            self.assertIn(field("scheme"),catalog["plan_scope"])
            by_scheme = await call("bim_query",dimensions=[field("scheme")],
                measures=[GP,"Прибыль валовая план, руб","Прибыль валовая ВП, %"],
                filters={field("market"):"WB",field("category"):"P4",field("channel"):"ЕКОМ"})
            self.assertEqual(len(by_scheme),4)
            self.assertEqual({row[field("scheme")] for row in by_scheme},{"FBO","FBP"})
            for name in (GP,"Прибыль валовая план, руб"):
                self.assertEqual(sum(r[name] for r in by_scheme),sum(r[name] for r in split if r[field("channel")]=="ЕКОМ"))
            for r in by_scheme:
                self.assertAlmostEqual(r["Прибыль валовая ВП, %"],r[GP]/r["Прибыль валовая план, руб"])
            markets = await call("bim_query",dimensions=[],measures=["Оборот план, руб"],
                                 filters={field("channel"):"CL",field("category"):"P4"})
            self.assertEqual(len(markets),6)
            self.assertEqual({row[field("market")] for row in markets},{"WB","OZON","YD"})
            self.assertTrue(all(row[field("channel")] in ("CL","ЕКОМ") for row in signals))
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
            daily = await call("bim_detail",g=g,view="daily")
            self.assertEqual(len({r[field("d")] for r in daily}),14)
            self.assertTrue(all(filters.items()<=r.items() for r in daily))
            for name in ("Прибыль валовая план, руб","Оборот план, руб"):
                for week in (0,1):
                    self.assertEqual(sum(r[name] for r in daily[7*week:7*week+7]),totals[week][name])
            sku = 1+100*(int(signal[field("category")][1:])-1)
            item_days = await call("bim_detail",g=g,view="daily",sku=sku)
            self.assertEqual(len(item_days),14)
            self.assertTrue(all("Прибыль валовая план, руб" not in r for r in item_days))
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
