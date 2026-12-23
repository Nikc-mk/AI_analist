"""Contract examples for the Build cabinet pilot. No MCP or optional packages needed."""
from datetime import date, timedelta
import json
from pathlib import Path
import random
import unittest
from unittest.mock import patch

from . import weekly
from .weekly_dax import parameters, queries


REQUEST = dict(channel="CL", market="YD", scheme="DBS", cabinet='Кабинет "А"',
               end_date="2027-01-07", inspect_macros=["B", "unknown"])
SCOPE = ["CL", "YD", "DBS", REQUEST["cabinet"]]
DIMS = ["Канал", "Маркетплейс", "Схема работы", "Кабинет"]
WEEK = ["Revenue0", "Cost0", "GP0", "Qty0", "Revenue1", "Cost1", "GP1", "Qty1", "DeltaGP"]
CHECKS = ["RevenueMatch", "CostMatch", "GPMatch", "QtyMatch", "FactRows", "CompleteRows"]
DAY = ["Revenue", "Cost", "GP", "Qty", "FactRows", "CompleteRows"]


def fixture():
    def table(columns, rows):
        return dict(columns=[f"[{c}]" for c in DIMS+columns], rows=[SCOPE+r for r in rows],
                    row_count=len(rows), truncated=False)

    # +27 total = -80 exit, -20 matched decline, +7 matched growth, +120 entry.
    # A nets to -73, B is absent from the comparable-only ranking.
    total = table(WEEK + [name + w for w in "01" for name in CHECKS],
                  [[830, 520, 310, 9, 1360, 1023, 337, 11, 27, *([1, 1, 1, 1, 9, 9] * 2)]])
    macro = table(["МАКРО код", *WEEK], [
        ["A", 800, 510, 290, 8, 1050, 833, 217, 7, -73],
        ["B", None, None, None, None, 300, 180, 120, 3, None],
        [None, 30, 10, 20, 1, 10, 10, 0, 1, -20],
    ])
    days, items = [], []
    for i in range(14):
        d = (date(2026, 12, 25)+timedelta(days=i)).isoformat()+"T00:00:00"
        daily = [100, 70, 30, 1, 1] if i < 7 else [150, 119, 31, 1, 1]
        items.append([d, "A", "same", *daily])
        if i == 0:
            daily = [230, 100, 130, 3, 3]
            items.extend([[d, "A", "old", 100, 20, 80, 1, 1], [d, None, "other", 30, 10, 20, 1, 1]])
        if i == 7:
            daily = [460, 309, 151, 5, 3]
            items.extend([[d, "B", "new", 300, 180, 120, 3, 1], [d, None, "other", 10, 10, 0, 1, 1]])
        days.append([d, *daily])
    for row in days + items:
        row.append(row[-1])
    return dict(Q6a=total, Q6b=macro, days=table(["Дата", *DAY], days),
                items=table(["Дата", "МАКРО код", "Товар_Но", *DAY], items))


def set_total(data, **values):
    table = data["Q6a"]
    for key, value in values.items():
        table["rows"][0][table["columns"].index(f"[{key}]")] = value


class Pilot(unittest.TestCase):
    def run_case(self, data, request=REQUEST):
        self.calls = []
        def fetch(step, query, max_rows):
            self.calls.append(step)
            return data[step]
        return weekly.investigate(request, fetch)

    def test_checked_weekly_bridge(self):
        with patch.object(weekly.p1, "financial", wraps=weekly.p1.financial) as financial:
            r = self.run_case(fixture())
            self.assertEqual(self.calls, ["Q6a", "Q6b", "days", "items"])
            self.assertEqual(r["status"], "PRELIMINARY", r)
            financial.assert_called_once()
            self.assertEqual({row["sku"] for row in financial.call_args.args[2]}, {"same", "other", "old", "new"})
        self.assertEqual(r["periods"], [["2026-12-25", "2026-12-31"], ["2027-01-01", "2027-01-07"]])
        self.assertEqual(set(r["rules"]), {"CL-YD-001", "GP-01", "TMZ-01", "MP-01", "SALES-01", "SKU-01"})
        self.assertTrue(r["checked_facts"])
        self.assertFalse(r["version_checked"])
        self.assertEqual([c["period"] for c in r["gp_checks"]], r["periods"])
        self.assertTrue(all(c["ok"] for c in r["gp_checks"]))
        self.assertEqual(r["flags"], [])
        totals = r["totals"]
        self.assertEqual(totals["delta_gp"], 27)
        self.assertEqual(totals["margin_pct"], [37.35, 24.78])
        self.assertEqual(totals["margin_change_pp"], -12.57)
        self.assertEqual(totals["gp_minus_revenue_growth_pp"], -55.15)
        o, m = r["offers"], r["macro"]
        self.assertEqual([o[k] for k in ("declines", "offsets", "covered", "remaining", "share")],
                         [100, 127, 80, 20, .8])
        self.assertEqual([m[k] for k in ("declines", "offsets", "covered", "remaining", "share")],
                         [93, 120, 93, 0, 1])
        self.assertEqual(m["largest_comparable_abs"]["key"], "A")
        self.assertEqual(m["gain_leaders"][0]["key"], "B")
        self.assertIsNone(m["loss_leaders"][1]["key"])
        self.assertEqual(o["only_current"], dict(count=1, delta_gp=120))
        self.assertEqual(o["only_base"], dict(count=1, delta_gp=-80))
        a, b, unknown = r["details"]
        self.assertEqual(a["offers"]["loss_leaders"][0]["gp"], [80, None])
        self.assertEqual(b["offers"]["gain_leaders"][0]["gp"], [None, 120])
        self.assertIsNone(b["offers"]["share"])
        self.assertFalse(unknown["found"])
        self.assertNotIn("rows", json.dumps(r))

    def test_estimated_cost_cannot_change_reported_gp_or_coverage(self):
        baseline = self.run_case(fixture())
        data = fixture()
        # Change only the monthly estimate for one offer in week 1.
        # Revenue minus estimated cost drops from 310 to 187; reported GP rises to 337.
        set_total(data, Cost1="1173,0000", GP1="337,0000", DeltaGP="27,0000")
        data["Q6b"]["rows"][0][10] = "983,0000"
        data["days"]["rows"][7][6] = "459,0000"
        data["items"]["rows"][9][8] = "269,0000"
        r = self.run_case(data)
        self.assertEqual(r["status"], "PRELIMINARY", r)
        self.assertEqual(self.calls, ["Q6a", "Q6b", "days", "items"])
        self.assertEqual(r["totals"], baseline["totals"] | {"cost": (520, 1173)})
        for key in ("macro", "offers", "details", "flags", "checked_facts"):
            self.assertEqual(r[key], baseline[key])
        self.assertEqual(r["totals"]["delta_gp"], 27)
        self.assertIn("условн", " ".join(r["limits"]))
        data["items"]["rows"][9][8] = 119
        self.assertEqual(self.run_case(data)["step"], "items")

    def test_p1_checks_the_reported_gp_even_when_estimated_margin_rises(self):
        offer = dict(key="A", sku="A", channel="CL", rev=[100, 120], cost=[60, 55], gp=[38, 29], qty=[2, 3])
        r = weekly.p1.financial("CL", [38, 29], [offer])
        self.assertEqual(r["flags"], ["A02", "A03"])
        self.assertEqual(r["delta"], -9)
        self.assertTrue(r["checked_facts"])
        with self.assertRaises(ValueError):
            weekly.p1.checked_facts([38, 29], [offer | {"gp": [39, 30]}], r)
        for invalid in [{"gp": [38, 30]}, {"cost": [60, None]}, {"rev": [100, None]}]:
            with self.assertRaises(ValueError):
                weekly.p1.financial("CL", [38, 29], [offer | invalid])

    def test_api_delta_at_half_cent_is_checked_as_decimal(self):
        for value, delta in [("99,9950", "-0,0050"), ("100,0050", "0,0050")]:
            data = fixture()
            set_total(data, GP0="100,0000", GP1=value, DeltaGP=delta)
            # The totals intentionally differ from the unchanged macro control.
            self.assertEqual(self.run_case(data)["step"], "Q6b")
            self.assertEqual(self.calls, ["Q6a", "Q6b"])

    def test_one_week_only_measure_mismatch_or_incomplete_source(self):
        for key, value, field, expected in [
                ("CostMatch1", 0, "measure_mismatches", ["Cost"]),
                ("GPMatch1", 0, "measure_mismatches", ["GP"]),
                ("RevenueMatch1", 0, "measure_mismatches", ["Revenue"]),
                ("QtyMatch1", 0, "measure_mismatches", ["Qty"]),
                ("CompleteRows1", 8, "complete", False)]:
            with self.subTest(key=key):
                data = fixture()
                set_total(data, **{key: value})
                r = self.run_case(data)
                self.assertEqual(self.calls, ["Q6a"])
                self.assertEqual(r["status"], "BLOCKED")
                a, b = r["gp_checks"]
                self.assertTrue(a["ok"])
                self.assertFalse(b["ok"])
                self.assertEqual(b[field], expected)
                self.assertIn("2027-01-01", r["reason"])
                self.assertNotIn("2026-12-25", r["reason"])

    def test_q6a_does_not_ignore_missing_invalid_or_inconsistent_controls(self):
        data = fixture()
        table = data["Q6a"]
        width = len(DIMS) + len(WEEK)
        table["columns"] = table["columns"][:width]
        table["rows"][0] = table["rows"][0][:width]
        self.assertIn("схема", self.run_case(data)["reason"])
        self.assertEqual(self.calls, ["Q6a"])
        data = fixture()
        data["Q6a"]["rows"] *= 2
        data["Q6a"]["row_count"] = 2
        self.assertEqual(self.run_case(data)["gp_checks"], [])
        self.assertEqual(self.calls, ["Q6a"])
        for name, value in [("GPMatch0", None), ("RevenueMatch1", "PRIVATE_VALUE"), ("GPMatch0", True),
                            ("CostMatch0", 2), ("FactRows0", 0), ("CompleteRows1", -1)]:
            data = fixture()
            set_total(data, **{name: value})
            r = self.run_case(data)
            self.assertEqual(r["status"], "BLOCKED")
            self.assertEqual(self.calls, ["Q6a"])
            self.assertNotIn("PRIVATE_VALUE", str(r))
        for sign in (-1, 1):
            data = fixture()
            set_total(data, Cost0=520+sign*.01)
            self.assertEqual(self.run_case(data)["status"], "PRELIMINARY")
            set_total(data, Cost0=520+sign*.010001)
            self.assertEqual(self.run_case(data)["status"], "BLOCKED")
            self.assertEqual(self.calls, ["Q6a", "Q6b"])

    def test_invalid_match_flag_keeps_other_week_and_does_not_claim_discrepancy(self):
        data = fixture()
        set_total(data, GPMatch1=2)
        r = self.run_case(data)
        self.assertEqual(self.calls, ["Q6a"])
        self.assertEqual(r["status"], "BLOCKED")
        a, b = r["gp_checks"]
        self.assertTrue(a["ok"])
        self.assertEqual(b, dict(period=["2027-01-01", "2027-01-07"], ok=False, invalid_fields=["GPMatch1"]))

    def test_weekly_row_counts_must_match_each_seven_day_sum(self):
        data = fixture()
        set_total(data, FactRows0=10, CompleteRows0=10, FactRows1=8, CompleteRows1=8)
        with patch.object(weekly.p1, "financial") as financial:
            r = self.run_case(data)
            self.assertEqual(self.calls, ["Q6a", "Q6b", "days"])
            self.assertEqual(r["status"], "BLOCKED")
            self.assertIn("FactRows0", r["reason"])
            financial.assert_not_called()

    def test_numeric_mcp_text_preserves_all_financial_checks(self):
        baseline = self.run_case(fixture())
        for separator in [".", ","]:
            data = fixture()
            for table in data.values():
                for i, key in enumerate(table["columns"]):
                    name = key.strip("[]")
                    if name not in WEEK + DAY:
                        continue
                    for row in table["rows"]:
                        if row[i] is not None:
                            row[i] = str(row[i]) if name.startswith("Qty") or name.endswith("Rows") else f"{row[i]}{separator}0000"
            r = self.run_case(data)
            self.assertEqual(r["status"], "PRELIMINARY", r)
            for key in ("totals", "checked_facts", "macro", "offers", "details", "flags"):
                self.assertEqual(r[key], baseline[key])
            kind = "string:comma" if separator == "," else "string:dot"
            self.assertEqual(r["numeric_formats"]["Q6a"]["Revenue0"], [kind])
            self.assertEqual(r["numeric_formats"]["Q6b"]["DeltaGP"], ["null", kind])
            self.assertEqual(r["numeric_formats"]["items"]["FactRows"], ["string:integer"])

    def test_invalid_facts_name_the_alias_and_type_without_values(self):
        for value, label in [(None, "null"), (False, "boolean"), ("", "string:empty"),
                             ("PRIVATE_TAG", "string:invalid"), ("1 234,56", "string:invalid"),
                             ("1,234.56", "string:invalid"), ("1,234", "string:ambiguous"),
                             ("1.234", "string:ambiguous"), ("1e45", "string:invalid"),
                             ("NaN", "string:invalid"), ("Infinity", "string:invalid"),
                             ("+12 ₽", "string:invalid"), ({"amount": 5}, "object"),
                             ("1234567890123456.01", "string:precision"), ([], "array")]:
            with self.subTest(label=label):
                data = fixture()
                data["Q6a"]["rows"][0][9] = value
                r = self.run_case(data)
                self.assertEqual(self.calls, ["Q6a"])
                self.assertEqual(r["status"], "BLOCKED")
                self.assertEqual(r["row_counts"], {"Q6a": 1})
                self.assertIn("Cost1", r["reason"])
                self.assertIn(label, r["reason"])
                self.assertEqual(r["numeric_formats"]["Q6a"]["Cost1"], [label])
                self.assertNotIn(REQUEST["cabinet"], str(r))
                if isinstance(value, str) and value:
                    self.assertNotIn(value, str(r))

    def test_fractional_negative_and_zero_are_values_not_blank(self):
        data = fixture()
        for step, pos, columns in [("Q6a", 0, (5, 6, 12)), ("Q6b", 0, (6, 7, 13)),
                                    ("days", 0, (6, 7)), ("items", 1, (8, 9))]:
            row = data[step]["rows"][pos]
            for idx, diff in zip(columns, (.25, -.25, .25)):
                row[idx] = str(row[idx] + diff).replace(".", ",")
        data["Q6b"]["rows"][2][11] = "0.0000"
        r = self.run_case(data)
        self.assertEqual(r["status"], "PRELIMINARY", r)
        self.assertEqual(r["totals"]["delta_gp"], 27.25)
        self.assertEqual(r["macro"]["loss_leaders"][0]["delta_gp"], -72.75)
        self.assertEqual(r["offers"]["only_base"]["delta_gp"], -79.75)
        self.assertEqual(r["macro"]["loss_leaders"][1]["gp"], [20, 0])

    def test_numbers_are_not_coerced_in_identifiers_metadata_or_blank_weeks(self):
        for field in ("row_count", "truncated"):
            data = fixture()
            data["Q6a"][field] = "1" if field == "row_count" else "false"
            self.assertEqual(self.run_case(data)["status"], "BLOCKED")
        for step, i, value, name in [("Q6b", 5, None, "Revenue0"), ("Q6a", 12, None, "DeltaGP"),
                                     ("days", -2, "3.00", "FactRows"), ("items", -1, True, "CompleteRows"),
                                     ("items", 9, None, "GP"), ("Q6a", 6, "310,01", "DeltaGP")]:
            with self.subTest(step=step, field=name):
                data = fixture()
                data[step]["rows"][0][i] = value
                r = self.run_case(data)
                self.assertEqual(r["status"], "BLOCKED")
                self.assertIn(name, r["reason"])
        data = fixture()
        data["Q6a"]["rows"][0][3] = None
        r = self.run_case(data)
        self.assertIn("кабинет", r["reason"])
        self.assertNotIn("Q6a", r.get("numeric_formats", {}))
        data = fixture()
        data["Q6b"]["rows"][1][5] = ""
        self.assertIn("Revenue0", self.run_case(data)["reason"])

    def test_template_parity_and_escaped_scope(self):
        source = (Path(__file__).parents[1]/"audit/first_checks.dax").read_text()
        scope, days, _ = parameters(REQUEST | dict(end_date="2026-12-20", cabinet="<Кабинет>"))
        for step, query in list(queries(scope, days))[:2]:
            block = source.split("// "+step+".")[1].split("// Q")[0]
            self.assertEqual(block[block.index("EVALUATE"):].split(), query.split())
        scope, days, _ = parameters(REQUEST)
        for step, query in queries(scope, days):
            self.assertEqual(query.count("TREATAS("), 4)
            self.assertIn('TREATAS({"Кабинет ""А"""},', query)
            self.assertIn("DATE(2026, 12, 25)", query)
            self.assertIn("DATE(2027, 1, 7)", query)
            self.assertNotIn("TOPN", query)
            if step in ("items", "days"):
                self.assertIn("KEEPFILTERS('Продажи'[order_type] = \"Учтенный\")", query)
                self.assertEqual("[Товар_Но]" in query, step == "items")

    def test_no_request_for_invalid_input_or_missing_rule(self):
        for bad in [dict(query="DAX"), dict(environment="TEST"), dict(market="WB"), dict(cabinet=" "),
                    dict(channel="ЕКОМ"), dict(scheme="FBS"), dict(end_date="2026-02-29"),
                    dict(end_date="20260101"), dict(inspect_macros=["B", "B"]), dict(cabinet="x\ny")]:
            self.assertEqual(self.run_case({}, REQUEST | bad)["step"], "input")
            self.assertFalse(self.calls)
        cards = weekly.knowledge.load()
        selected = weekly.knowledge.select(cards, "CL", "YD", ["profit", "sku"], "DBS")
        with patch.object(weekly.knowledge, "select", return_value=[c for c in selected if c.id != "SALES-01"]):
            self.assertEqual(self.run_case({})["step"], "knowledge")
            self.assertFalse(self.calls)

    def test_stop_before_p1_on_ambiguous_or_incomplete_data(self):
        cases = [
            ("Q6a", lambda t: t.update(row_count=True)),
            ("Q6a", lambda t: t["rows"][0].__setitem__(1, "OZON")),
            ("Q6a", lambda t: t["rows"][0].__setitem__(6, 300)),
            ("Q6b", lambda t: t["rows"][1].__setitem__(-1, 120)),
            ("Q6b", lambda t: t["rows"][2].__setitem__(4, "A")),
            ("Q6b", lambda t: t["rows"][2].__setitem__(8, 2)),
            ("Q6b", lambda t: t.update(data_version="changed")),
            ("days", lambda t: t["rows"][0].__setitem__(4, "2026-12-24")),
            ("days", lambda t: t["rows"][0].__setitem__(4, t["rows"][1][4])),
            ("days", lambda t: t.update(rows=t["rows"][1:], row_count=13)),
            ("items", lambda t: t["columns"].__setitem__(7, "[Cost]")),
            ("items", lambda t: t["columns"].__setitem__(6, "Другая[Товар_Но]")),
            ("items", lambda t: t["rows"][0].__setitem__(-1, 2)),
            ("items", lambda t: t["rows"][0].__setitem__(-4, None)),
            ("items", lambda t: t["rows"][1].__setitem__(5, None)),
            ("items", lambda t: t["rows"][0].__setitem__(6, "old")),
            ("items", lambda t: t["rows"][0].__setitem__(3, "OTHER")),
            ("items", lambda t: t["rows"][0].__setitem__(7, float("nan"))),
            ("items", lambda t: t["rows"][0].__setitem__(6, "")),
        ]
        for step in fixture():
            cases.extend([(step, lambda t: t.update(truncated=True)), (step, lambda t: t.pop("truncated")),
                          (step, lambda t: t.update(rows=[], row_count=0)), (step, lambda t: t.update(source="OTHER"))])
        with patch.object(weekly.p1, "financial") as financial:
            for idx, (step, change) in enumerate(cases):
                with self.subTest(case=idx, step=step):
                    data = fixture()
                    change(data[step])
                    result = self.run_case(data)
                    self.assertEqual(result["status"], "BLOCKED")
                    self.assertEqual(result["step"], step)
                    self.assertEqual(self.calls[-1], step)
                    self.assertNotIn("totals", result)
            financial.assert_not_called()

    def test_reordered_columns_and_rows_are_equivalent(self):
        expected = self.run_case(fixture())
        rng = random.Random(7319)
        for _ in range(15):
            data = fixture()
            for table in data.values():
                rng.shuffle(table["rows"])
                order = list(range(len(table["columns"])))
                rng.shuffle(order)
                for row in [table["columns"], *table["rows"]]:
                    row[:] = [row[i] for i in order]
            self.assertEqual(self.run_case(data), expected)

    def test_no_rates_for_nonpositive_denominators(self):
        t = weekly.totals([(-10, -5, -5, -1), (100, 30, 70, 1)])
        self.assertEqual(t["delta_gp"], 75)
        for key in ("revenue_growth_pct", "gp_growth_pct", "qty_growth_pct",
                    "margin_change_pp", "gp_minus_revenue_growth_pp"):
            self.assertIsNone(t[key])

    def test_explicit_version_and_unreported_version(self):
        for value in ("", " ", True, 1, "batch-01"):
            data = fixture()
            for table in data.values():
                table.update(data_version=value)
            result = self.run_case(data)
            if type(value) is int or value == "batch-01":
                self.assertTrue(result["version_checked"])
            else:
                self.assertEqual(result["status"], "BLOCKED")
        for first, second, reason in [("batch-01", None, "не на всех этапах"), (None, "batch-01", "не на всех этапах"),
                                      ("batch-01", "batch-02", "Версия данных изменилась")]:
            data = fixture()
            data["Q6a"]["data_version"] = first
            data["Q6b"]["data_version"] = second
            result = self.run_case(data)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn(reason, result["reason"])
            self.assertEqual(self.calls, ["Q6a", "Q6b"])

    def test_hidden_blank_inside_aggregate_and_accumulating_pennies(self):
        data = fixture()
        data["days"]["rows"][0][-1] = 2  # 3 rows, but only 2 with all four source columns
        self.assertEqual(self.run_case(data)["status"], "BLOCKED")
        for n in (1, 2):
            data = fixture()
            # Two different days and two different groups; each local error is only .01.
            for row in [data["items"]["rows"][10], data["items"]["rows"][13]][:n]:
                row[7] += .01
                row[8] += .01
            result = self.run_case(data)
            self.assertEqual(result["status"], "PRELIMINARY" if n == 1 else "BLOCKED")

    def test_no_false_a03_and_no_impossible_gross_losses(self):
        scope, days, _ = parameters(REQUEST)
        total = [(700, 420, 280, 7), (700, 490, 210, 7)]
        offers = [dict(key="a", sku="a", channel="CL", market="YD", scheme="DBS",
                       rev=[700, 700.01], cost=[420, 490.01], gp=[280, 210], qty=[7, 7])]
        with self.assertRaises(weekly.Block):
            weekly.summary(scope, days, total, {"A": total}, offers, {"a": total}, {"a": "A"}, [], {"A": -70})
        flat = [(56, 28, 28, 28)] * 2
        offers, macros, observations = [], {}, {}
        drift = {"A": -.01, "B": -.01, "C": .01, "D": .01}
        for sku, diff in drift.items():
            macros[sku] = [(14, 7, 7, 7), (14+diff, 7, 7+diff, 7)]
            observations[sku] = [(14, 7, 7, 7)] * 2
            offers.append(dict(key=sku, sku=sku, channel="CL", rev=[14]*2, cost=[7]*2, gp=[7]*2, qty=[7]*2))
        with self.assertRaises(weekly.Block):
            weekly.summary(scope, days, flat, macros, offers, observations, {k:k for k in drift}, [], drift)

    def test_money_tie_and_fractional_coverage(self):
        scope, days, _ = parameters(REQUEST)
        total = [(1, .5, .5, 2), (1, .7, .3, 2)]
        for order in ["AB", "BA"]:
            pairs, offers = {}, []
            for sku in order:
                g0, g1 = (.3, .2) if sku == "A" else (.2, .1)
                pairs[sku] = [(.5, .5-g0, g0, 1), (.5, .5-g1, g1, 1)]
                offers.append(dict(key=sku, sku=sku, channel="CL", rev=[.5, .5], cost=[.5-g0, .5-g1],
                                   gp=[g0, g1], qty=[1, 1]))
            r = weekly.summary(scope, days, total, pairs, offers, pairs, {"A":"A", "B":"B"}, [], {"A":-.1, "B":-.1})
            self.assertEqual(r["macro"]["largest_comparable_abs"]["key"], "A")
            self.assertEqual(r["details"][0]["key"], "A")
        changes = [-.80, -.20] + [-.004]*3 + [.004]*3
        pairs = {str(i): [(1, 0, 1, 1), (1, -d, 1+d, 1)] for i, d in enumerate(changes)}
        cov = weekly.p1.coverage([dict(key=k, gp=[a[2], b[2]]) for k, (a, b) in pairs.items()], [8, 7])
        with self.assertRaises(weekly.Block):
            weekly.ranked(pairs, cov)
        offers = [dict(key=k, sku=k, channel="CL", rev=[2, 2], cost=[1, 1], gp=[a[2], b[2]])
                  for k, (a, b) in pairs.items()]
        with self.assertRaisesRegex(ValueError, "покрытие"):
            weekly.p1.financial("CL", [8, 7], offers)


if __name__ == "__main__":
    unittest.main()
