"""Synthetic SSAS results for a market, including centrally recorded orders."""
from dataclasses import replace
from datetime import date, timedelta
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch


REQUEST = dict(channel="CL", market="YD", end_date="2026-12-20")
COLUMNS = ("Kind", "Канал", "Маркетплейс", "Схема работы", "Кабинет", "DayKey", "МАКРО код",
           "Revenue", "GP", "Qty", "Cost", "Created", "FactRows", "CompleteRows", "FunnelRows",
           "CreatedRows", "RawCreated", "BlankCreatedRows", "RawRevenue", "RawGP", "RawQty", "RawCost",
           "Markup", "Price", "FunnelEmpty", "QtyWithoutAmountRows",
           "SchemeBlank", "CabinetBlank", "OrderedQty", "RawOrderedQty", "OrderedRows", "PairedRows",
           "МАКРО название")


def fixture(end_date=date(2026, 12, 20)):
    rows = []

    def add(kind, day=None, **fields):
        record = {"Kind": kind, "Канал": "CL", "Маркетплейс": "YD",
                  "DayKey": int(day.strftime("%Y%m%d")) if day else None, **fields}
        if kind in ("scope", "day"):
            record.update(SchemeBlank=0, CabinetBlank=0)
        rows.append([record.get(c) for c in COLUMNS])

    roster = [("C&C", "cab-a"), ("DBS", "cab-b"), ("FBS", "cab-c"), ("express", "cab-d")]
    for scheme, cabinet in roster:
        add("scope", **{"Схема работы": scheme, "Кабинет": cabinet})
    for w in (0, 1):
        end = end_date - timedelta(days=7*(1-w))
        # Per day: 100 → 150 turnover, 30 → 33 GP, 2 → 3 units. Cost is an estimate.
        rev, gp, qty, cost, orders = (150, 33, 3, 110, 150) if w else (100, 30, 2, 75, 125)
        add("total", end, Revenue=7*rev, GP=7*gp, Qty=7*qty, Cost=7*cost, Created=7*orders,
            RawRevenue=7*rev, RawGP=7*gp, RawQty=7*qty, RawCost=7*cost, RawCreated=7*orders,
            Markup=gp/cost, Price=rev/qty,
            FactRows=21, CompleteRows=21, FunnelRows=7, CreatedRows=7, FunnelEmpty=0, QtyWithoutAmountRows=0)
        for i in range(7):
            d = end - timedelta(days=i)
            add("day", d, Revenue=rev-20, GP=gp-5, Qty=qty-1, Cost=cost-10, Created=orders, RawCreated=orders,
                FactRows=2, CompleteRows=2, FunnelRows=1, CreatedRows=1,
                **{"Схема работы": "C&C", "Кабинет": "cab-a"})
            scheme, cabinet = roster[(i+1) % 3 + 1]
            add("day", d, Revenue=20, GP=5, Qty=1, Cost=10, FactRows=1, CompleteRows=1,
                **{"Схема работы": scheme, "Кабинет": cabinet})
            for key, r, g in [("A", rev-40, 8 if w else 20), ("B", 25, 20 if w else 5),
                              ("new" if w else None, 15, 5)]:
                add("macro", d, **{"МАКРО код": key, "МАКРО название": "Категория А" if key == "A" else None},
                    Revenue=r, GP=g, RawRevenue=r, RawGP=g, FactRows=1)
    return dict(columns=[f"[{c}]" for c in COLUMNS], rows=rows, row_count=len(rows),
                truncated=False, data_version="private-version")


def rows(data, kind, **filters):
    return [r for r in data["rows"] if r[0] == kind and all(r[COLUMNS.index(k)] == v for k, v in filters.items())]


def update(row, **values):
    for k, v in values.items():
        row[COLUMNS.index(k)] = v


def independent_funnels(data, market):
    """CL OZON/WB: per day C&C falls from 100 to 80, DBS rises from 25 to 70."""
    data["rows"] = [r for r in data["rows"] if r[0] != "scope" or r[3] in ("C&C", "DBS")]
    data["row_count"] = len(data["rows"])
    base_end = min(r[5] for r in rows(data, "total"))
    for r in data["rows"]:
        r[2] = market
        if r[0] == "total":
            update(r, FunnelRows=14, CreatedRows=14)
        if r[0] in ("day", "hist_day") and r[3] != "C&C":
            r[3:5] = ["DBS", "cab-b"]
        if r[0] == "day":
            amounts = (100, 80) if r[3] == "C&C" else (25, 70)
            amount = amounts[int(r[5] > base_end)]
            update(r, Created=amount, RawCreated=amount, FunnelRows=1, CreatedRows=1)
    return data


def ordered_funnels(data, market="OZON"):
    """Two recorded sources: quantity halves at C&C but doubles at DBS."""
    data = independent_funnels(data, market)
    base_end = min(r[5] for r in rows(data, "total"))
    for r in rows(data, "day"):
        qty = ((10, 5) if r[3] == "C&C" else (2, 4))[r[5] > base_end]
        update(r, OrderedQty=qty, RawOrderedQty=qty, OrderedRows=1, PairedRows=1)
    for r in rows(data, "total"):
        qty = 63 if r[5] > base_end else 84
        update(r, OrderedQty=qty, RawOrderedQty=qty, OrderedRows=14, PairedRows=14)
    return data


def sparse_fixture():
    """Two funnel sources. Only cab-a has amounts, including on days with other events."""
    data = fixture()
    for w, total in enumerate(rows(data, "total")):
        update(total, FunnelRows=70+14*w, CreatedRows=14+7*w, BlankCreatedRows=56+7*w)
        for day in rows(data, "day", Кабинет="cab-a")[7*w:7*w+7]:
            update(day, FunnelRows=6+2*w, CreatedRows=2+w, BlankCreatedRows=4+w)
            other = rows(data, "day", Кабинет="cab-b", DayKey=day[5])
            if not other:
                extra = day.copy()
                update(extra, **{"Схема работы": "DBS"}, Кабинет="cab-b", Created=None, RawCreated=None,
                       CreatedRows=None, FactRows=None, CompleteRows=None, Revenue=None, GP=None, Cost=None, Qty=None)
                data["rows"].append(extra)
                data["row_count"] += 1
                other = [extra]
            update(other[0], FunnelRows=4, BlankCreatedRows=4)
    return data


class Market(unittest.TestCase):
    def run_case(self, data=None, **params):
        from .weekly_market import investigate
        self.calls = []

        def fetch(step, query, limit):
            self.calls.append((step, query, limit))
            return fixture() if data is None else data

        return investigate(REQUEST | params, fetch)

    def test_pair_and_all_macros(self):
        result = self.run_case(output_mode="full")
        self.assertEqual(result["status"], "PRELIMINARY", result)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(result["version_checked"])
        self.assertEqual(result["periods"], [["2026-12-07", "2026-12-13"], ["2026-12-14", "2026-12-20"]])
        self.assertEqual(result["scope"]["cabinet_count"], 4)
        self.assertEqual(result["scope"]["schemes"], ["C&C", "DBS", "express", "FBS"])
        t = result["totals"]
        self.assertEqual(t["revenue"], [700, 1050])
        self.assertEqual(t["created_revenue"], [875, 1050])
        self.assertEqual(t["gp"], [210, 231])
        self.assertEqual(t["qty"], [14, 21])
        self.assertEqual(t["average_price"], [50, 50])
        self.assertNotIn("buyout_pct", t)
        self.assertNotIn("buyout_change_pp", t)
        self.assertEqual(t["markup_pct"], [40, 30])
        self.assertEqual(t["markup_change_pp"], -10)
        self.assertEqual(t["gp_minus_revenue_growth_pp"], -40)
        # 210 / 14 -> 231 / 21, despite +10% in total gross profit.
        self.assertEqual(t["unit_gp_growth_pct"], -26.67)
        profiles = {p["key"]: p for p in result["macro"]["profiles"]}
        self.assertEqual(set(profiles), {"A", "B", None, "new"})
        self.assertEqual(profiles["A"]["gp_growth_pct"], -60)
        self.assertEqual(profiles["A"]["gp_growth_contribution_pp"], -40)
        self.assertEqual(profiles["A"]["growth_gap_contribution_pp"], -90)
        self.assertEqual(profiles[None]["growth_gap_contribution_pp"], -1.67)
        self.assertEqual(profiles["new"]["growth_gap_contribution_pp"], 1.67)
        self.assertEqual(profiles["B"]["revenue_growth_pct"], 0)
        self.assertEqual(profiles[None]["gp"], [35, None])
        self.assertEqual(profiles["new"]["presence"], "only_current")
        self.assertIsNone(profiles["new"]["gp_growth_pct"])
        self.assertEqual(result["macro"]["share"], 1)
        self.assertEqual(result["macro"]["selected"], 2)

    def test_unassigned_roster_without_activity_does_not_change_any_total(self):
        data = fixture()
        for r in rows(data, "scope"):
            blank = r.copy()
            update(blank, Кабинет=None, CabinetBlank=1)
            data["rows"].append(blank)
            data["row_count"] += 1
        data["rows"].reverse()
        result = self.run_case(data)
        self.assertEqual(result["status"], "PRELIMINARY", result)
        self.assertEqual(result["row_counts"]["scope"], 8)
        scope = result["scope"]
        self.assertEqual((scope["cabinet_count"], scope["blank_cabinet_groups"]), (4, 4))
        self.assertEqual(scope["sales_cabinets_by_scheme"], {s:[1,1] for s in ("C&C","DBS","express","FBS")})
        self.assertEqual(scope["created_cabinets_by_scheme"], {"C&C":[1,1],"DBS":[0,0],"express":[0,0],"FBS":[0,0]})
        self.assertEqual(scope["funnel_cabinets_by_scheme"], scope["created_cabinets_by_scheme"])
        self.assertEqual(result["totals"]["created_revenue_growth_pct"], 20)
        self.assertEqual(result["macro"], self.run_case()["macro"])
        blank = rows(data, "scope", Кабинет=None)[0]
        update(blank, GP=0)
        self.assert_blocked(data)
        update(blank, GP=None)
        data["rows"].append(blank.copy())
        data["row_count"] += 1
        self.assert_blocked(data)

    def test_unassigned_activity_is_excluded_before_any_market_calculation(self):
        for channel, market in (("CL", "YD"), ("ЕКОМ", "YD")):
            data = fixture()
            if channel == "ЕКОМ":
                for r in data["rows"]:
                    r[1] = channel
                    r[3] = {"C&C": "FBO", "express": "FBP"}.get(r[3], r[3])
            clean = self.run_case(data, channel=channel, market=market, output_mode="full")
            self.assertEqual(clean["status"], "PRELIMINARY")
            # Independent totals and macros have the correct named-only slice.
            # Extra daily data must not supply sales, orders or a second funnel.
            for name, flag, key in [(None, 1, 20261207), ("", 0, 20261214), (" \t\u00a0\u202f", 0, 20261220)]:
                extra = rows(data, "day", DayKey=key)[0].copy()
                update(extra, Кабинет=name, CabinetBlank=flag, Qty=30, GP=-12345, Created=98765,
                       **{"Схема работы": "DBS"})
                data["rows"].append(extra)
                data["row_count"] += 1
            data["rows"].reverse()
            result = self.run_case(data, channel=channel, market=market, output_mode="full")
            self.assertEqual(result["status"], "PRELIMINARY", result)
            for field in ("totals", "macro", "scope", "checks", "row_counts"):
                self.assertEqual(result[field], clean[field])
            self.assertEqual(result["totals"]["qty"], [14, 21])
            # A total that still includes an excluded operation is inconsistent.
            update(rows(data, "total", DayKey=20261213)[0], Qty=44, RawQty=44, Price=700/44)
            self.assert_blocked(data, channel=channel, market=market)

    def test_excluded_day_does_not_hide_corrupt_response_structure(self):
        for invalid in (dict(DayKey=20261221), dict(RawGP=12), {"МАКРО код":"private"}):
            data = fixture()
            extra = rows(data, "day")[0].copy()
            update(extra, Кабинет=None, CabinetBlank=1, **invalid)
            data["rows"].append(extra)
            data["row_count"] += 1
            self.assert_blocked(data)

    def test_b2b_cannot_enter_activity_even_when_numbers_match(self):
        for name in ("B2B-private", "private_b2b"):
            for kind in ("scope", "day"):
                data = fixture()
                update(rows(data, kind)[0], Кабинет=name)
                result = self.run_case(data)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["scope_checks"][kind]["cabinet_errors"], {"b2b":1})
                self.assertFalse({"totals", "macro", "rules"} & result.keys())
                self.assertNotIn("private", json.dumps(result))
        data = fixture()
        for row in rows(data, "day", Кабинет="cab-a") + rows(data, "scope", Кабинет="cab-a"):
            update(row, Кабинет="X-B2B-Y")
        self.assertEqual(self.run_case(data)["status"], "PRELIMINARY")

    def test_six_markets_keep_their_own_matrix_and_one_statement(self):
        from .scope import MATRIX
        self.assertEqual(len(MATRIX), 6)
        for (c, m), choices in MATRIX.items():
            with self.subTest(channel=c, market=m):
                data = fixture()
                for r in data["rows"]:
                    r[1:3] = [c, m]
                    if r[4]:
                        r[3] = choices["abcd".index(r[4][-1]) % len(choices)]
                data["rows"].reverse()
                result = self.run_case(data, channel=c, market=m)
                self.assertEqual(result["status"], "PRELIMINARY", result)
                self.assertEqual(result["scope"]["schemes"], list(choices))
                missing = set(result["scope"]["unavailable_funnel_fields"])
                self.assertEqual("shows" in missing, m == "WB")
                self.assertEqual("page_rating" in missing, m == "YD")
                self.assertEqual("wish_lists" in missing, m != "WB")
                self.assertEqual("feedback_qty" in missing, m != "WB")
                self.assertIn("FUN-02", result["rules"])
                self.assertEqual("CL-YD-001" in result["rules"], (c, m) == ("CL", "YD"))
                self.assertEqual("ECOM-YD-001" in result["rules"], (c, m) == ("ЕКОМ", "YD"))
                self.assertTrue({"WEEK-01", "GP-01", "FUN-01", "SALES-01"} <= result["rules"].keys())
                self.assertNotIn("ADS-02", result["rules"])
                self.assertEqual(len(self.calls), 1)
                _, q, _ = self.calls[0]
                self.assertEqual(q.count("EVALUATE"), 1)
                self.assertIn(f"""TREATAS({{"{c}"}}, 'Справочник кабинеты'[Канал])""", q)
                self.assertIn(f"""TREATAS({{"{m}"}}, 'Справочник кабинеты'[Маркетплейс])""", q)
                self.assertEqual({s for s in ("C&C", "express", "FBO", "FBP", "FBS", "DBS") if f'"{s}"' in q}, set(choices))
                self.assertIn('LEN(__label) > 0 && LEFT(__label, 3) <> "B2B" && RIGHT(__label, 3) <> "B2B"', q)
                for code in (9,10,13,160,8199,8201,8239,12288):
                    self.assertIn(f"UNICHAR({code})",q)
                totals = q.split("RETURN\nUNION(")[1].split("SELECTCOLUMNS(")[0]
                self.assertEqual(totals.count("__CabinetFilter"), 2)
                for part in ("day", "macro", "hist_total", "hist_day", "hist_macro"):
                    section = q.split(f"VAR __{part}Rows = ")[1].split("\n)")[0]
                    self.assertIn("__CabinetFilter", section)
                for measure in ("Оборот факт API, руб", "Оборот созданный API, руб", "Прибыль валовая факт API, руб",
                                "Оборот факт API, шт", "Наценка API, %", "Средняя цена"):
                    self.assertIn(f"[{measure}]", q)
                for unsafe in ("TOPN", "Товар_Но", "по РК", "План продажи", "Остатки", "cab-a", "Выкупаемость", "Buyout"):
                    self.assertNotIn(unsafe, q)

    def test_late_orders_change_created_revenue_without_a_weekly_buyout_signal(self):
        for mode in ("full", "percent_only"):
            baseline = self.run_case(output_mode=mode)
            data = fixture()
            # Extra orders on Sunday; delivery may fall outside the two-week window.
            update(rows(data, "day", DayKey=20261220, Кабинет="cab-a")[0], Created=500, RawCreated=500)
            update(rows(data, "total", DayKey=20261220)[0], Created=1400, RawCreated=1400)
            result = self.run_case(data, output_mode=mode)
            self.assertEqual(result["status"], "PRELIMINARY", result)
            self.assertEqual(result["totals"]["created_revenue_growth_pct"], 60)
            self.assertEqual(result["totals"]["revenue_growth_pct"], 50)
            self.assertEqual(result["macro"], baseline["macro"])
            self.assertNotRegex(json.dumps(result), r'"buyout[^"]*":')
            self.assertEqual(len(self.calls), 1)

    def test_manual_controls_use_the_same_cabinet_filter_as_the_market(self):
        from .scope import RETAIL_FILTER
        audit = (Path(__file__).parents[1]/"audit/first_checks.dax").read_text(encoding="utf-8")
        for step in ("Q2", "Q3", "Q4", "Q5"):
            part = re.split(r"^// Q\d+[ab]?\.", audit.split("// " + step + ".")[1], maxsplit=1, flags=re.M)[0]
            self.assertIn(" ".join(RETAIL_FILTER.split()), " ".join(part.split()), step)

    def test_unknown_filters_bad_dates_and_modes_never_reach_ssas(self):
        for options in [dict(channel="ECOM"), dict(market="WB "), dict(channel=["CL"]), dict(end_date="2026-02-29"),
                        dict(end_date="20261220"), dict(end_date='2026-12-20"'), dict(scheme=""), dict(cabinet=None),
                        dict(output_mode=None), dict(output_mode="unknown"), dict(macro="A"), dict(data_version="v")]:
            with self.subTest(options=options):
                self.assertEqual(self.run_case(**options)["status"], "BLOCKED")
                self.assertFalse(self.calls)

    def test_calendar_key_from_cube_for_totals_and_details(self):
        data = fixture()
        data["rows"].sort(key=lambda row: row[0] != "total")
        self.assertEqual(data["rows"][0][5], 20261213)
        for r in rows(data, "macro"):
            r[5] = str(r[5])
        result = self.run_case(data, output_mode="percent_only")
        self.assertEqual(result["status"], "PRELIMINARY", result)
        self.assertEqual(result["checks"]["days"], 14)
        self.assertEqual(result["totals"]["gp_growth_pct"], 10)
        self.assertEqual(result["row_counts"], dict(scope=4, total=2, day=28, macro=42,
                                                    hist_total=0, hist_day=0, hist_macro=0))
        self.assertEqual(len(self.calls), 1)
        # Inspect the wire schema: synthetic responses alone cannot exercise DAX.
        projections = re.findall(r'"DayKey",\s*(.*?),\s*"МАКРО код",', self.calls[0][1], re.DOTALL)
        self.assertEqual(len(projections), 8)
        self.assertEqual(projections[2], "BLANK()")
        for i in (0, 1, 3, 4, 5, 6, 7):
            source = "MAX('Календарь'[Дата])" if i < 2 else "'Календарь'[Дата]"
            expr = " ".join(projections[i].split())
            self.assertIn("VAR __d = " + source, expr)
            self.assertIn("IF(NOT(ISBLANK(__d)), IF(__d = DATE(YEAR(__d), MONTH(__d), DAY(__d)),", expr)
            self.assertIn("YEAR(__d) * 10000 + MONTH(__d) * 100 + DAY(__d)", expr)

    def test_bad_first_key_is_blocked_without_echoing_source_or_guessing_a_date(self):
        for kind, key in [("total", None), ("day", "2026-12-13T00:00:00Z"),
                          ("macro", "2026-12-13T00:00:00+03:00"), ("total", 46369),
                          ("day", True), ("total", 20261213.5), ("macro", " 20261213"),
                          ("day", "private"), ("macro", 20261221), ("total", 20260229)]:
            with self.subTest(kind=kind, key=key):
                data = fixture()
                data["rows"].sort(key=lambda r: r[0] != kind)
                update(data["rows"][0], DayKey=key)
                result = self.run_case(data)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["step"], "market")
                self.assertIn(kind, result["reason"])
                self.assertIn("DayKey", result["reason"])
                self.assertNotIn(str(key), result["reason"])
                self.assertFalse(any(result["row_counts"].values()))
                self.assertFalse({"totals", "macro"} & result.keys())

    def test_reference_week_crosses_the_year_and_no_version_is_explicit(self):
        data = fixture(date(2027, 1, 7))
        del data["data_version"]
        r = self.run_case(data, end_date="2027-01-07")
        self.assertFalse(r["version_checked"])
        self.assertEqual(r["periods"], [["2026-12-25", "2026-12-31"], ["2027-01-01", "2027-01-07"]])
        self.assertIn("DATE(2026, 12, 25), DATE(2026, 12, 31)", self.calls[0][1])
        self.assertIn("DATE(2027, 1, 1), DATE(2027, 1, 7)", self.calls[0][1])

    def assert_blocked(self, data, **params):
        result = self.run_case(data, **params)
        self.assertEqual(result["status"], "BLOCKED", result)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse({"totals", "rules", "macro", "rows"} & result.keys())
        self.assertNotIn("private", json.dumps(result))

    def test_invalid_transport_and_shape(self):
        for patch in [dict(error="private"), dict(truncated=True), dict(truncated=0), dict(environment="TEST"),
                      dict(source="fixture"), dict(row_count=True), dict(row_count=1), dict(data_version=False),
                      dict(columns=["[GP]"] * len(COLUMNS)), dict(rows=[])]:
            self.assert_blocked(fixture() | patch)
        for kind in ("total", "day", "macro", "scope"):
            data = fixture()
            data["rows"].append(rows(data, kind)[0])
            data["row_count"] += 1
            self.assert_blocked(data)

    def test_scope_and_calendar_are_checked_even_when_amounts_match(self):
        for kind, change in [("day", {"Кабинет": "private"}), ("scope", {"Схема работы": "FBP"}),
                             ("macro", {"Канал": "ЕКОМ"}), ("total", {"Маркетплейс": "WB"}),
                             ("total", {"DayKey": 20261212}), ("day", {"DayKey": "2026-12-07T01:00:00"}),
                             ("scope", {"DayKey": 20261207}), ("macro", {"МАКРО код": " "}),
                             ("macro", {"МАКРО код": 1}), ("day", {"МАКРО код": "A"})]:
            data = fixture()
            update(rows(data, kind)[0], **change)
            self.assert_blocked(data)
        data = fixture()
        data["rows"].remove(rows(data, "scope", Кабинет="cab-b")[0])
        data["row_count"] -= 1
        self.assert_blocked(data)

    def test_bad_keys_report_both_parts_and_independent_totals_in_any_order(self):
        data = fixture()
        data["rows"].sort(key=lambda row: row[0] != "total")
        update(data["rows"][0], FunnelEmpty=1, FunnelRows=None, CreatedRows=None,
               Created=None, RawCreated=None)
        update(rows(data, "scope")[0], Кабинет=None, CabinetBlank=1)
        update(rows(data, "day")[0], **{"Схема работы": "private", "Кабинет": "cab-a ", "GP": 9654321})
        update(rows(data, "day")[1], **{"Схема работы": None})
        result = self.run_case(data)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["step"], "market")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(result["row_counts"], dict(scope=0, total=2, day=0, macro=0,
                                                    hist_total=0, hist_day=0, hist_macro=0))
        checks = result["scope_checks"]
        self.assertEqual(checks["scope"], dict(rows_scanned=4, schemes=["C&C","DBS","FBS","express"], cabinets=3,
                         scheme_errors={}, cabinet_errors={"dax_blank": 1}))
        self.assertEqual(checks["day"]["scheme_errors"], {"outside_matrix": 1, "wire_null": 1})
        self.assertEqual(checks["day"]["cabinet_errors"], {"edge_space": 1})
        self.assertEqual(checks["day"]["rows_scanned"], 28)
        self.assertTrue(result["funnel_checks"]["base"]["empty"])
        self.assertIsNone(result["funnel_checks"]["base"]["funnel_rows"])
        self.assertEqual(result["funnel_checks"]["current"]["funnel_rows"], 7)
        for w in result["funnel_checks"].values():
            for name in ("sales_days", "funnel_days", "created_days", "funnel_sources", "amount_sources",
                         "created_sources", "funnel_schemes", "amount_schemes", "created_schemes"):
                self.assertIsNone(w[name])
        self.assertNotRegex(json.dumps(result), r'cab-a|9654321|private|"(totals|macro_profiles|rules)":')
        data["rows"].reverse()
        self.assertEqual(self.run_case(data), result)
        q = self.calls[0][1]
        for field, flag in (("Схема работы", "SchemeBlank"), ("Кабинет", "CabinetBlank")):
            self.assertEqual(q.count(f'''"{flag}", IF(ISBLANK('Справочник кабинеты'[{field}]), 1, 0)'''), 3)

    def test_classify_key_defects_without_repairing_or_publishing_them(self):
        for field, value, issue in [("Кабинет", "", "empty"), ("Кабинет", 9654321, "non_text"),
                                    ("Кабинет", "private\u200b", "non_printable"),
                                    ("Кабинет", "a"*151, "too_long"), ("Схема работы", "fbs", "case"),
                                    ("Схема работы", "DBS ", "edge_space"),
                                    ("Схема работы", "FBO", "outside_matrix")]:
            with self.subTest(field=field, issue=issue):
                data = fixture()
                update(rows(data, "scope")[0], **{field: value})
                result = self.run_case(data)
                self.assertEqual(result["status"], "BLOCKED")
                key = "cabinet_errors" if field == "Кабинет" else "scheme_errors"
                self.assertEqual(result["scope_checks"]["scope"][key], {issue: 1})
                self.assertNotRegex(json.dumps(result), r'9654321|private|cab-a|FBO')

    def test_scope_error_never_licenses_unverified_weekly_diagnostics(self):
        for wrong in [dict(DayKey=20261212), dict(Канал="ЕКОМ"), dict(Кабинет="private"),
                      dict(FunnelRows="private"), dict(CabinetBlank=1)]:
            data = fixture()
            update(rows(data, "day")[0], Кабинет=None)
            update(rows(data, "total")[0], **wrong)
            result = self.run_case(data)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["scope_checks"]["day"]["cabinet_errors"], {"wire_null": 1})
            self.assertNotIn("funnel_checks", result)
        bad = fixture()
        update(rows(bad, "scope")[0], Кабинет=None)
        update(rows(bad, "day")[0], Канал="ЕКОМ")
        result = self.run_case(bad)
        self.assertNotIn("scope_checks", result)
        self.assertNotIn("funnel_checks", result)
        for flag, issue in [(None, "invalid_flag"), (True, "invalid_flag"), (1, "dax_conflict")]:
            data = fixture()
            update(rows(data, "day")[0], SchemeBlank=flag)
            self.assertEqual(self.run_case(data)["scope_checks"]["day"]["scheme_errors"], {issue: 1})

    def test_gaps_in_sales_and_orders_are_not_zero(self):
        for kind, fields in [("day", dict(Created=None)), ("day", dict(FunnelRows=2)),
                             ("day", dict(Created=None, FunnelRows=None, CreatedRows=None)),
                             ("day", dict(CompleteRows=1)), ("macro", dict(FactRows=2)),
                             ("macro", dict(GP=None)), ("total", dict(FactRows=22, CompleteRows=22)),
                             ("total", dict(FunnelRows=8, CreatedRows=8))]:
            data = fixture()
            update(rows(data, kind)[0], **fields)
            self.assert_blocked(data)

    def test_empty_funnel_is_reported_for_the_right_week_without_financial_results(self):
        data = fixture()
        data["rows"].sort(key=lambda row: row[0] != "total")
        update(data["rows"][0], FunnelEmpty=1, FunnelRows=None, CreatedRows=None,
               Created=None, RawCreated=None)
        for r in rows(data, "day", Кабинет="cab-a")[:7]:
            update(r, FunnelRows=None, CreatedRows=None, Created=None, RawCreated=None)
        result = self.run_case(data)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["step"], "market")
        self.assertIn("ISEMPTY", result["reason"])
        self.assertEqual(result["row_counts"], dict(scope=4, total=2, day=28, macro=42,
                                                    hist_total=0, hist_day=0, hist_macro=0))
        checks = result["funnel_checks"]
        self.assertEqual(checks["base"], dict(empty=True, funnel_rows=None, created_rows=None,
                         blank_created_rows=None, qty_without_amount_rows=0,
                         ordered_rows=None, paired_rows=None, ordered_present=False, raw_ordered_present=False,
                         amount_sources=0, created_sources=0, funnel_schemes=[], amount_schemes=[], created_schemes=[],
                         created_present=False, raw_created_present=False,
                         sales_rows_complete=True, sales_days=7, funnel_days=0, created_days=0, funnel_sources=0))
        self.assertEqual(checks["current"], dict(empty=False, funnel_rows=7, created_rows=7,
                         blank_created_rows=None, qty_without_amount_rows=0,
                         ordered_rows=None, paired_rows=None, ordered_present=False, raw_ordered_present=False,
                         amount_sources=1, created_sources=1, funnel_schemes=["C&C"], amount_schemes=["C&C"],
                         created_schemes=["C&C"],
                         created_present=True, raw_created_present=True,
                         sales_rows_complete=True, sales_days=7, funnel_days=7, created_days=7, funnel_sources=1))
        self.assertEqual(len(self.calls), 1)
        query = self.calls[0][1]
        self.assertEqual(query.count("ISEMPTY('Воронка общая МП')"), 2)
        self.assertNotIn("ISEMPTY", query.split("RETURN\nUNION(")[0])
        self.assertFalse({"totals", "macro", "rules", "rows"} & result.keys())
        data["rows"].reverse()
        self.assertEqual(self.run_case(data, output_mode="full")["funnel_checks"], checks)

    def test_missing_counter_is_distinct_from_empty_funnel_and_incomplete_sales(self):
        data = fixture()
        update(rows(data, "total")[1], FunnelRows=None, RawCreated=9654321)
        result = self.run_case(data)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("FunnelRows", result["reason"])
        current = result["funnel_checks"]["current"]
        self.assertFalse(current["empty"])
        self.assertIsNone(current["funnel_rows"])
        self.assertEqual(current["created_rows"], 7)
        self.assertEqual(current["funnel_days"], 7)
        self.assertTrue(current["raw_created_present"])
        self.assertNotIn("9654321", json.dumps(result))
        for field in (None, 1, 2, True, 0.5):
            bad = fixture()
            update(rows(bad, "total")[0], FunnelEmpty=field)
            self.assert_blocked(bad)
        bad = fixture()
        update(rows(bad, "total")[0], CompleteRows=20)
        result = self.run_case(bad)
        self.assertIn("продаж", result["reason"])
        self.assertNotIn("funnel_checks", result)

    def test_funnel_diagnostics_distinguish_zero_partial_and_missing_days(self):
        data = fixture()
        update(rows(data, "day", Кабинет="cab-a")[0], Created=None, RawCreated=None, FunnelRows=None, CreatedRows=None)
        update(rows(data, "day", Кабинет="cab-a")[1], Created=0, RawCreated=0)
        update(rows(data, "total")[0], CreatedRows=6)
        result = self.run_case(data)
        self.assertEqual(result["status"], "BLOCKED")
        base = result["funnel_checks"]["base"]
        self.assertEqual((base["funnel_days"], base["created_days"], base["sales_days"]), (6, 6, 7))
        self.assertEqual((base["funnel_rows"], base["created_rows"]), (7, 6))
        update(rows(data, "total")[0], CreatedRows=7)
        result = self.run_case(data)
        self.assertEqual(result["step"], "reconcile")
        self.assertEqual(result["funnel_checks"]["base"]["funnel_days"], 6)
        update(rows(data, "day")[0], Кабинет="private")
        self.assertNotIn("funnel_checks", self.run_case(data))

    def test_incomplete_sales_cannot_hide_missing_funnel_in_the_other_week(self):
        data = fixture()
        update(rows(data, "total")[0], CompleteRows=20)
        update(rows(data, "total")[1], FunnelRows=None)
        first = self.run_case(data)
        data["rows"].reverse()
        self.assertEqual(self.run_case(data), first)
        self.assertEqual(first["status"], "BLOCKED")
        self.assertFalse(first["funnel_checks"]["base"]["sales_rows_complete"])
        self.assertIsNone(first["funnel_checks"]["current"]["funnel_rows"])

    def test_sparse_funnel_counts_and_monetary_totals_reconcile_independently(self):
        baseline = self.run_case()
        data = sparse_fixture()
        data["rows"].reverse()
        result = self.run_case(data)
        self.assertEqual(result["status"], "PRELIMINARY", result)
        self.assertEqual(result["totals"], baseline["totals"])
        self.assertEqual(result["macro"], baseline["macro"])
        self.assertEqual(result["scope"]["funnel_cabinets_by_scheme"]["DBS"], [1,1])
        self.assertEqual(result["scope"]["created_cabinets_by_scheme"]["DBS"], [0,0])
        self.assertEqual(result["scope"]["created_cabinets_by_scheme"]["C&C"], [1,1])
        self.assertEqual(len(self.calls), 1)
        query = self.calls[0][1]
        self.assertEqual(query.count("COUNTBLANK('Воронка общая МП'[order_amount])"), 3)
        self.assertEqual(query.count("SUM('Воронка общая МП'[order_amount])"), 3)
        self.assertEqual(query.count("KEEPFILTERS('Воронка общая МП'[order_qty] <> 0)"), 2)
        self.assertEqual(query.count("KEEPFILTERS(ISBLANK('Воронка общая МП'[order_amount]))"), 2)
        for w, label in enumerate(("base", "current")):
            checks = result["funnel_checks"][label]
            self.assertEqual((checks["funnel_sources"], checks["amount_sources"], checks["created_sources"]), (2,1,1))
            self.assertEqual(checks["funnel_schemes"], ["C&C", "DBS"])
            self.assertEqual(checks["amount_schemes"], ["C&C"])
            self.assertEqual(checks["created_schemes"], ["C&C"])
            self.assertEqual(checks["blank_created_rows"], 56+7*w)
        self.assertTrue(any("order_amount" in note for note in result["limits"]))

    def test_quantity_without_amount_is_not_hidden_by_other_orders(self):
        for value in (1, None):
            data = sparse_fixture()
            update(rows(data, "total")[1], QtyWithoutAmountRows=value)
            result = self.run_case(data)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("QtyWithoutAmountRows", result["reason"])
            self.assertEqual(result["funnel_checks"]["current"]["qty_without_amount_rows"], value)
            self.assertNotIn("totals", result)

    def test_daily_created_controls_cannot_compensate_or_accumulate_errors(self):
        for values in ((124, 126), (125.01, 125.01)):
            data = sparse_fixture()
            for day, raw in zip(rows(data, "day", Кабинет="cab-a"), values):
                update(day, RawCreated=raw)
            self.assert_blocked(data)

    def test_sparse_funnel_rejects_mismatches_and_missing_days(self):
        for kind, change in (("day", dict(BlankCreatedRows=None)), ("day", dict(CreatedRows=7)),
                             ("day", dict(Created=None)), ("day", dict(RawCreated=9654321)),
                             ("total", dict(CreatedRows=15, BlankCreatedRows=55)),
                             ("total", dict(CreatedRows=None, BlankCreatedRows=70)),
                             ("total", dict(BlankCreatedRows=57, FunnelRows=71))):
            with self.subTest(kind=kind, change=change):
                data = sparse_fixture()
                update(rows(data, kind)[0], **change)
                result = self.run_case(data)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn("funnel_checks", result)
                self.assertNotIn("9654321", json.dumps(result))
        data = sparse_fixture()
        update(rows(data, "day", Кабинет="cab-b")[0], Created=0, RawCreated=0)
        self.assert_blocked(data)
        data = sparse_fixture()
        update(rows(data, "day", Кабинет="cab-a")[0], Created=None, RawCreated=None, CreatedRows=None, BlankCreatedRows=6)
        update(rows(data, "total")[0], CreatedRows=12, BlankCreatedRows=58, Created=750, RawCreated=750)
        result = self.run_case(data)
        self.assertEqual(result["status"], "BLOCKED")
        base = result["funnel_checks"]["base"]
        self.assertEqual((base["funnel_days"], base["created_days"]), (7,6))

    def test_funnel_rows_in_another_cabinet_need_not_contain_nonzero_turnover(self):
        data = fixture()
        update(rows(data, "day", Кабинет="cab-c")[0], Created=0, RawCreated=0, FunnelRows=1, CreatedRows=1)
        update(rows(data, "total")[0], FunnelRows=8, CreatedRows=8)
        result = self.run_case(data)
        self.assertEqual(result["status"], "PRELIMINARY")
        base = result["funnel_checks"]["base"]
        self.assertEqual((base["amount_sources"], base["created_sources"]), (2, 1))
        self.assertEqual(base["amount_schemes"], ["C&C", "FBS"])
        self.assertEqual(base["created_schemes"], ["C&C"])
        update(rows(data, "total")[1], FunnelRows=None)
        self.assertEqual(self.run_case(data)["funnel_checks"]["base"]["funnel_sources"], 2)

    def test_all_direct_measures_and_denominators_are_checked(self):
        for name in ("RawRevenue", "RawGP", "RawQty", "RawCost", "RawCreated", "Markup", "Price"):
            data = fixture()
            update(rows(data, "total")[0], **{name: 7654321})
            self.assert_blocked(data)
            self.assertNotIn("7654321", json.dumps(self.run_case(data)))
        for value in (True, "1,234", "private", float("inf"), None):
            data = fixture()
            update(rows(data, "macro")[0], RawGP=value)
            self.assert_blocked(data)
        data = fixture()
        update(rows(data, "total")[0], Markup="0,4001", RawGP="210,0100")
        self.assertEqual(self.run_case(data)["status"], "PRELIMINARY")
        for name, value in [("RawQty", 14.001), ("Markup", 0.40011), ("RawGP", 210.01001)]:
            invalid = fixture()
            update(rows(invalid, "total")[0], **{name: value})
            self.assert_blocked(invalid)

    def test_no_hidden_cancellation_between_days_or_macros(self):
        for field in ("GP", "Revenue"):
            data = fixture()
            for r in rows(data, "macro")[:2]:
                r[COLUMNS.index("Raw" + field)] += .01
            self.assert_blocked(data)
        data = fixture()
        a = rows(data, "macro", **{"МАКРО код": "A"})
        update(a[0], GP=21, RawGP=21)
        update(a[1], GP=19, RawGP=19)
        self.assert_blocked(data)
        data = fixture()
        update(rows(data, "macro")[0], Revenue=59)
        update(rows(data, "macro")[1], Revenue=26)
        self.assert_blocked(data)
        data = fixture()
        for r in rows(data, "macro", **{"МАКРО код": "A"})[:7]:
            update(r, GP=20.005, RawGP=20.005)
        self.assert_blocked(data)

    def test_zero_cost_negative_quantity_and_zero_created_base(self):
        data = fixture()
        for r in rows(data, "day", Кабинет="cab-a")[:7]:
            update(r, Created=0, RawCreated=0, Cost=-10, Qty=-2)
        update(rows(data, "total")[0], Created=0, RawCreated=0, Cost=0, RawCost=0,
               Markup=None, Qty=-7, RawQty=-7, Price=-100)
        for r in rows(data, "day", Кабинет="cab-a")[7:]:
            update(r, Created=120, RawCreated=120)
        update(rows(data, "total")[1], Created=840, RawCreated=840)
        t = self.run_case(data, output_mode="full")["totals"]
        self.assertEqual(t["created_revenue"], [0, 840])
        self.assertEqual(t["markup_pct"], [None, 30])
        self.assertEqual(t["average_price"], [None, 50])
        for k in ("qty_growth_pct", "created_revenue_growth_pct", "average_price_growth_pct",
                  "unit_gp_growth_pct", "markup_change_pp"):
            self.assertIsNone(t[k])
        update(rows(data, "total")[0], Markup=0)
        self.assert_blocked(data)

    def test_only_order_cabinet_keeps_created_turnover_without_adding_sales(self):
        data = fixture()
        # On this day cab-a has orders only, cab-b has sales, and cab-c keeps its own sales.
        row = rows(data, "day", Кабинет="cab-a")[0]
        other = row.copy()
        update(other, **{"Схема работы":"DBS", "Кабинет":"cab-b"}, Created=None, RawCreated=None, FunnelRows=None, CreatedRows=None)
        update(row, FactRows=None, CompleteRows=None, Revenue=None, Qty=None, GP=None, Cost=None)
        data["rows"].append(other)
        data["row_count"] += 1
        totals = self.run_case(data, output_mode="full")["totals"]
        self.assertEqual(totals["created_revenue"], [875, 1050])
        self.assertEqual(totals["revenue"], [700, 1050])

    def test_default_full_uses_a_label_without_splitting_macro_totals(self):
        r = self.run_case()
        self.assertEqual(r["status"], "PRELIMINARY", r.get("reason"))
        self.assertEqual(r, self.run_case(output_mode="full"))
        self.assertEqual(r["totals"]["gp"], [210, 231])
        labels = {p["key"]: p["name"] for p in r["macro"]["profiles"]}
        self.assertEqual(labels, {None: None, "A": "Категория А", "B": None, "new": None})
        q = self.calls[0][1]
        self.assertEqual(q.count("CALCULATE(SELECTEDVALUE('Справочник товар'[МАКРО название]))"), 1)
        self.assertNotIn("'Справочник товар'[МАКРО название]", q.split("RETURN\nUNION(")[0])
        data = fixture()
        update(rows(data, "macro")[0], **{"МАКРО название": "Другая категория"})
        conflict = self.run_case(data)
        self.assertEqual(conflict["totals"], r["totals"])
        self.assertIsNone(next(p["name"] for p in conflict["macro"]["profiles"] if p["key"] == "A"))
        data["rows"].reverse()
        self.assertEqual(self.run_case(data), conflict)

    def test_percent_only_does_not_report_names_or_monetary_fields(self):
        r = self.run_case(output_mode="percent_only")
        self.assertEqual(r["output_mode"], "percent_only")
        self.assertNotIn("Категория А", json.dumps(r, ensure_ascii=False))
        self.assertTrue(all("name" not in p for p in r["macro"]["profiles"]))
        self.assertNotRegex(json.dumps(r), r'cab-a|private-version|"(rows|revenue|gp|cost|average_price|created_revenue|delta_gp|delta_revenue|delta_created_revenue|delta_average_price|declines|offsets|checked_facts)"\s*:')
        self.assertEqual(r["macro"]["profiles"][0]["delta_gp_sign"], -1)

    def test_profit_is_spelled_out_in_both_modes(self):
        for mode in ("full", "percent_only"):
            result = self.run_case(output_mode=mode)
            notes = " ".join(result["limits"])
            self.assertNotIn("ВП", notes)
            self.assertIn("валовая прибыль", notes.lower())
            if mode == "full":
                card = result["rules"]["GP-01"]
                self.assertIn("[Прибыль валовая ВП, %]", card)
                self.assertIn("выполнение плана по валовой прибыли", card)

    def test_examples_in_cards_and_worker_errors_do_not_bypass_redaction(self):
        import knowledge
        from .weekly import Block
        from .weekly_market import investigate
        cards = knowledge.load()
        card = cards["WEEK-01"]
        cards[card.id] = replace(card, body=card.body + "\nПример: 12 345 ₽.")
        with patch.object(knowledge, "load", return_value=cards):
            r = self.run_case(output_mode="percent_only")
        self.assertEqual(r["rules"]["WEEK-01"], "confirmed")
        self.assertNotIn("12 345", json.dumps(r, ensure_ascii=False))

        def faulty(*args):
            raise Block("GP: 9654321")

        for mode in ("full", "percent_only"):
            blocked = investigate(REQUEST | dict(output_mode=mode), faulty)
            self.assertEqual(blocked["status"], "BLOCKED")
            self.assertNotIn("9654321", json.dumps(blocked))

    def test_orders_do_not_establish_that_a_scheme_has_sales(self):
        data = fixture()
        for r in rows(data, "day", Кабинет="cab-a")[:7]:
            other = r.copy()
            secondary = rows(data, "day", DayKey=r[5])[1]
            other[3:5] = ["DBS","cab-b"] if secondary[3] != "DBS" else ["FBS","cab-c"]
            update(other, Created=None, RawCreated=None, FunnelRows=None, CreatedRows=None)
            update(r, FactRows=None, CompleteRows=None, Revenue=None, GP=None, Cost=None, Qty=None)
            data["rows"].append(other)
            data["row_count"] += 1
        self.assertIn("продаж по схеме",self.run_case(data)["reason"])

    def test_ecom_yd_warns_per_missing_week_without_weakening_day_and_total_controls(self):
        data = fixture()
        for r in data["rows"]:
            r[1] = "ЕКОМ"
            r[3] = {"C&C": "FBO", "express": "FBP"}.get(r[3], r[3])
            if r[0] == "day" and (r[3] == "DBS" or r[3] == "FBP" and r[5] > 20261213):
                r[3:5] = ["FBS", "cab-c"]
        result = self.run_case(data, channel="ЕКОМ")
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        sales = result["scope"]["sales_cabinets_by_scheme"]
        self.assertEqual(sales["DBS"], [0, 0])
        self.assertEqual(sales["FBP"], [1, 0])
        self.assertEqual(result["totals"]["gp"], [210, 231])
        warnings = [s for s in result["limits"] if "нет учтённых операций" in s]
        self.assertEqual(len(warnings), 2)
        self.assertIn("2026-12-07", warnings[0])
        self.assertIn("DBS", warnings[0])
        self.assertNotIn("FBP", warnings[0])
        self.assertIn("2026-12-14", warnings[1])
        self.assertIn("DBS, FBP", warnings[1])
        # A missing scheme in the directory is different from an inactive one.
        incomplete = [r for r in data["rows"] if r[3] != "DBS"]
        self.assert_blocked(data | dict(rows=incomplete, row_count=len(incomplete)), channel="ЕКОМ")
        bad = rows(data, "day")[0]
        update(bad, GP=999)
        self.assert_blocked(data, channel="ЕКОМ")
        data["rows"] = [r for r in data["rows"] if r[0] != "day" or r[5] != bad[5]]
        data["row_count"] = len(data["rows"])
        self.assert_blocked(data, channel="ЕКОМ")

    def test_only_the_shared_fbo_can_confirm_a_zero_day_for_the_pair(self):
        data = fixture()
        for r in data["rows"]:
            r[1] = "ЕКОМ"
            r[3] = {"C&C": "FBO", "express": "FBP"}.get(r[3], r[3])
            if r[3] in ("FBO", "FBS"):
                r[4] = "YD ECOM " + r[3]
        for day in rows(data, "day", Кабинет="YD ECOM FBO"):
            update(day, Created=1, RawCreated=1)
        for total in rows(data, "total"):
            update(total, Created=7, RawCreated=7)
        opts = dict(channel="ЕКОМ", output_mode="percent_only")
        # No independent FBS, FBP or DBS funnel. The contribution check still applies.
        current = rows(data, "total")[1]
        update(current, Created=7.01, RawCreated=7.01)
        self.assert_blocked(data, **opts)
        fbo, fbs = rows(data, "day", DayKey=20261220)
        update(current, Created=6, RawCreated=6)
        update(fbo, Created=0, RawCreated=0)
        self.assertEqual(self.run_case(data, **opts)["status"], "PRELIMINARY")
        update(fbs, Created=0, RawCreated=0, CreatedRows=1, FunnelRows=1)
        update(current, CreatedRows=8, FunnelRows=8)
        self.assertEqual(self.run_case(data, **opts)["status"], "PRELIMINARY")
        for r in (fbs, current):
            update(r, OrderedQty=1, RawOrderedQty=1, OrderedRows=1, PairedRows=1)
        misplaced = self.run_case(data, **opts)
        self.assertEqual(misplaced["status"], "BLOCKED")
        self.assertIn("FBS", misplaced["reason"])
        for r in (fbs, current):
            update(r, OrderedQty=0, RawOrderedQty=0)
        update(fbo, Created=None, RawCreated=None, CreatedRows=None, FunnelRows=None)
        update(current, CreatedRows=7, FunnelRows=7)
        missing = self.run_case(data, **opts)
        self.assertEqual(missing["status"], "BLOCKED")
        self.assertIn("не подтверждает день", missing["reason"])

    def test_central_created_turnover_cannot_be_split_across_cl_yd_cabinets(self):
        data = fixture()
        update(rows(data, "day", Кабинет="cab-a")[0], Created=105, RawCreated=105)
        update(rows(data, "day", Кабинет="cab-c")[0], Created=20, RawCreated=20, FunnelRows=1, CreatedRows=1)
        update(rows(data, "total")[0], FunnelRows=8, CreatedRows=8)
        self.assert_blocked(data)
        base = self.run_case(data)["funnel_checks"]["base"]
        self.assertEqual(base["created_schemes"], ["C&C","FBS"])
        self.assertEqual(base["created_sources"], 2)

    def test_cl_yd_express_adds_to_the_three_cabinet_funnel_once(self):
        data = fixture()
        for day, extra, total in ((20261212, 35, 910), (20261219, 315, 1365)):
            update(rows(data, "day", DayKey=day, Кабинет="cab-d")[0], Created=extra, RawCreated=extra,
                   FunnelRows=1, CreatedRows=1)
            update(rows(data, "total", DayKey=day+1)[0], Created=total, RawCreated=total,
                   FunnelRows=8, CreatedRows=8)
        result = self.run_case(data, output_mode="full")
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        for week in result["funnel_checks"].values():
            self.assertEqual(week["created_schemes"], ["C&C", "express"])
        self.assertEqual(result["totals"]["created_revenue"], [910, 1365])
        self.assertEqual(result["totals"]["created_revenue_growth_pct"], 50)
        self.assertEqual(result["totals"]["gp"], [210, 231])

    def test_cl_yd_rejects_even_a_single_misplaced_funnel(self):
        for scheme in ("DBS", "FBS"):
            with self.subTest(scheme=scheme):
                data = fixture()
                for r in data["rows"]:
                    if r[3] in ("C&C", scheme):
                        r[3] = scheme if r[3] == "C&C" else "C&C"
                result = self.run_case(data)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["step"], "reconcile")
                self.assertIn(scheme, result["reason"])
                self.assertEqual(result["funnel_checks"]["current"]["created_schemes"], [scheme])
                self.assertFalse({"totals", "macro", "seasonality"} & result.keys())

    def test_cl_yd_distinguishes_unreported_express_from_a_filled_zero(self):
        data = fixture()
        update(rows(data, "day", Кабинет="cab-d")[0], Created=0, RawCreated=0, FunnelRows=1, CreatedRows=1)
        update(rows(data, "total")[0], FunnelRows=8, CreatedRows=8)
        result = self.run_case(data)
        self.assertEqual(result["status"], "PRELIMINARY")
        self.assertEqual(result["funnel_checks"]["base"]["amount_schemes"], ["C&C", "express"])
        self.assertEqual(result["funnel_checks"]["current"]["amount_schemes"], ["C&C"])
        warnings = [s for s in result["limits"] if "order_amount" in s and "express" in s]
        self.assertEqual(len(warnings), 1)
        self.assertIn("current", warnings[0])

    def test_cl_ozon_and_wb_reconcile_independent_funnels_across_new_year(self):
        end = date(2026, 1, 11)
        for market in ("OZON", "WB"):
            with self.subTest(market=market):
                data = independent_funnels(fixture(end), market)
                params = dict(market=market, end_date=end.isoformat())
                result = self.run_case(data, output_mode="percent_only", **params)
                self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(result["scope"]["cabinet_count"], 2)
                for week in result["funnel_checks"].values():
                    self.assertEqual(week["created_schemes"], ["C&C", "DBS"])
                self.assertEqual(result["totals"]["created_revenue_growth_pct"], 20)
                self.assertNotIn("created_revenue", result["totals"])
                full = self.run_case(data, output_mode="full", **params)
                self.assertEqual(full["totals"]["created_revenue"], [875, 1050])
                # Dropping DBS from both weekly controls must still fail reconciliation.
                update(rows(data, "total")[0], Created=700, RawCreated=700)
                self.assert_blocked(data, **params)

    def test_created_sources_separate_volume_from_value_and_keep_weekday_order(self):
        data = ordered_funnels(fixture())
        # Move a single unit and its amount between two nonadjacent days.
        for day, qty, amount in ((20261214, 4, 60), (20261220, 6, 100)):
            update(rows(data, "day", DayKey=day, Кабинет="cab-a")[0],
                   OrderedQty=qty, RawOrderedQty=qty, Created=amount, RawCreated=amount)
        data["rows"].reverse()
        result = self.run_case(data, market="OZON")
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        self.assertEqual(len(self.calls), 1)
        query = self.calls[0][1]
        for source in ("[Оборот созданный API, шт]", "SUM('Воронка общая МП'[order_qty])",
                       "KEEPFILTERS(NOT(ISBLANK('Воронка общая МП'[order_amount])))"):
            self.assertEqual(query.count(source), 3)
        sources = result["created_by_scheme"]
        cc, dbs = sources["C&C"], sources["DBS"]
        self.assertEqual(cc["ordered_qty"], [70, 35])
        self.assertEqual(cc["daily_ordered_qty"], [10]*7 + [4, 5, 5, 5, 5, 5, 6])
        self.assertEqual(cc["source_counts"], [1]*14)
        self.assertEqual(result["funnel_checks"]["base"]["paired_rows"], 14)
        self.assertEqual(cc["daily_created_growth_pct"], [-40] + [-20]*5 + [0])
        self.assertEqual(cc["daily_created_contribution_pp"], [-4.57] + [-2.29]*5 + [0])
        self.assertEqual((cc["created_growth_pct"], cc["created_contribution_pp"]), (-20, -16))
        self.assertEqual((cc["ordered_qty_growth_pct"], cc["created_unit_growth_pct"]), (-50, 60))
        self.assertEqual((dbs["created_growth_pct"], dbs["created_contribution_pp"]), (180, 36))
        self.assertEqual((dbs["ordered_qty_growth_pct"], dbs["created_unit_growth_pct"]), (100, 40))
        self.assertEqual(self.run_case(data, market="OZON", output_mode="full")["created_by_scheme"], sources)

    def test_unmatched_amount_keeps_amount_but_cannot_supply_a_quantity(self):
        data = ordered_funnels(fixture(), "WB")
        update(rows(data, "day", DayKey=20261214, Кабинет="cab-b")[0],
               OrderedQty=None, RawOrderedQty=None, OrderedRows=None, PairedRows=None)
        update(rows(data, "total")[1], OrderedQty=59, RawOrderedQty=59, OrderedRows=13, PairedRows=13)
        dbs = self.run_case(data, market="WB")["created_by_scheme"]["DBS"]
        self.assertEqual(dbs["daily_ordered_qty"], [2]*7 + [None] + [4]*6)
        self.assertEqual(dbs["ordered_qty"], [14, None])
        self.assertIsNone(dbs["created_unit_growth_pct"])
        self.assertEqual(dbs["created_growth_pct"], 180)
        yd = self.run_case()["created_by_scheme"]
        self.assertEqual(set(yd), {"C&C", "express"})
        self.assertEqual(yd["express"]["source_counts"], [0]*14)
        self.assertIsNone(yd["express"]["created_contribution_pp"])
        self.assertIsNone(yd["express"]["created_growth_pct"])

    def test_equal_filled_counts_do_not_imply_equal_sets_of_funnel_rows(self):
        data = ordered_funnels(fixture())
        # Two amount rows and two quantity rows but only one complete pair.
        # On the third row, quantity is explicitly zero without an amount.
        update(rows(data, "day", DayKey=20261207, Кабинет="cab-a")[0],
               FunnelRows=3, CreatedRows=2, BlankCreatedRows=1, OrderedRows=2, PairedRows=1)
        update(rows(data, "total")[0], FunnelRows=16, CreatedRows=15, BlankCreatedRows=1,
               OrderedRows=15, PairedRows=14)
        result = self.run_case(data, market="OZON")
        self.assertEqual(result["status"], "PRELIMINARY")
        cc = result["created_by_scheme"]["C&C"]
        self.assertIsNone(cc["daily_ordered_qty"][0])
        self.assertEqual(cc["ordered_qty"], [None, 35])
        self.assertEqual(cc["created_contribution_pp"], -16)
        self.assertIsNone(cc["ordered_qty_growth_pct"])
        self.assertIsNone(cc["created_unit_growth_pct"])
        self.assertEqual(result["funnel_checks"]["base"]["ordered_rows"], 15)
        self.assertEqual(result["funnel_checks"]["base"]["paired_rows"], 14)
        update(rows(data, "total")[0], PairedRows=15)
        self.assert_blocked(data, market="OZON")

    def test_cl_yd_zero_amount_does_not_authorize_misplaced_ordered_quantity(self):
        data = fixture()
        extra = rows(data, "day", Кабинет="cab-b")[0]
        for qty in (0, 1):
            update(extra, Created=0, RawCreated=0, CreatedRows=1, FunnelRows=1,
                   OrderedQty=qty, RawOrderedQty=qty, OrderedRows=1, PairedRows=1)
            update(rows(data, "total")[0], CreatedRows=8, FunnelRows=8,
                   OrderedQty=qty, RawOrderedQty=qty, OrderedRows=1, PairedRows=1)
            result = self.run_case(data)
            self.assertEqual(result["status"], "BLOCKED" if qty else "PRELIMINARY")
            if qty:
                self.assertIn("DBS", result["reason"])
                self.assertNotIn("created_by_scheme", result)

    def test_zero_order_quantity_and_missing_amount_are_not_interchangeable(self):
        data = ordered_funnels(fixture())
        for row in rows(data, "day", Кабинет="cab-a"):
            if row[5] < 20261214:
                update(row, OrderedQty=0, RawOrderedQty=0, Created=0, RawCreated=0)
        update(rows(data, "total")[0], OrderedQty=14, RawOrderedQty=14, Created=175, RawCreated=175)
        cc = self.run_case(data, market="OZON")["created_by_scheme"]["C&C"]
        self.assertEqual(cc["ordered_qty"], [0, 35])
        self.assertEqual(cc["created_contribution_pp"], 320)
        for name in ("created_growth_pct", "ordered_qty_growth_pct", "created_unit_growth_pct"):
            self.assertIsNone(cc[name])
        update(rows(data, "day", DayKey=20261213, Кабинет="cab-a")[0], Created=None, RawCreated=None,
               CreatedRows=None, PairedRows=None, BlankCreatedRows=1)
        update(rows(data, "total")[0], CreatedRows=13, PairedRows=13, BlankCreatedRows=1)
        cc = self.run_case(data, market="OZON")["created_by_scheme"]["C&C"]
        self.assertEqual(cc["source_counts"], [1]*6 + [0] + [1]*7)
        self.assertEqual(cc["ordered_qty"], [None, 35])
        self.assertIsNone(cc["created_contribution_pp"])
        self.assertIsNone(cc["daily_created_contribution_pp"][6])

    def test_inconsistent_ordered_units_or_intersection_blocks_before_output(self):
        for kind, change in (("day", dict(RawOrderedQty=9654321)), ("day", dict(OrderedQty=None)),
                             ("day", dict(PairedRows=0)), ("day", dict(OrderedRows=2)),
                             ("total", dict(OrderedQty=83, RawOrderedQty=83)),
                             ("total", dict(OrderedRows=13, PairedRows=13))):
            data = ordered_funnels(fixture())
            update(rows(data, kind)[0], **change)
            result = self.run_case(data, market="OZON")
            self.assertEqual(result["status"], "BLOCKED")
            self.assertFalse({"created_by_scheme", "totals", "macro", "rows"} & result.keys())
            self.assertNotIn("9654321", json.dumps(result))

    def test_cl_other_markets_allow_multiple_cabinets_per_scheme(self):
        for market in ("OZON", "WB"):
            data = fixture()
            for r in data["rows"]:
                r[2] = market
                if r[4] in ("cab-c", "cab-d"):
                    r[3] = "C&C"
            update(rows(data, "day", Кабинет="cab-a")[0], Created=105, RawCreated=105)
            update(rows(data, "day", Кабинет="cab-c")[0], Created=20, RawCreated=20, FunnelRows=1, CreatedRows=1)
            update(rows(data, "total")[0], FunnelRows=8, CreatedRows=8)
            result = self.run_case(data, market=market)
            self.assertEqual(result["status"], "PRELIMINARY", result)
            self.assertEqual(result["scope"]["created_cabinets_by_scheme"], {"C&C":[2,1], "DBS":[0,0]})
            self.assertEqual(result["totals"]["created_revenue_growth_pct"], 20)
            for r in rows(data, "scope", Кабинет="cab-c") + rows(data, "day", Кабинет="cab-c"):
                r[3] = "DBS"
            result = self.run_case(data, market=market)
            self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
            self.assertEqual(result["scope"]["created_cabinets_by_scheme"], {"C&C":[1,1], "DBS":[1,0]})
            self.assertEqual(result["totals"]["created_revenue_growth_pct"], 20)

    def test_opposite_cent_errors_must_not_accumulate_within_macros(self):
        for field in ("GP", "Revenue"):
            data = fixture()
            for r in rows(data, "macro")[:6]:
                if r[6] in ("A", "B"):
                    r[COLUMNS.index(field)] += .01 if r[6] == "A" else -.01
            self.assert_blocked(data)

    def test_largest_gp_loss_need_not_drive_the_growth_gap(self):
        from decimal import Decimal as D
        from .weekly_market import profiles

        def part(rev, gp):
            return dict(Revenue=D(rev), GP=D(gp))

        # A loses 20 pp of market GP growth and 20 pp of revenue growth.
        # B gains 25 pp and 30 pp respectively: all of the gap comes from B.
        pair = [part(100, 20), part(110, 21)]
        items = {"A": [part(40, 10), part(20, 6)], "B": [part(60, 10), part(90, 15)]}
        a, b = profiles(pair, items, False)["profiles"]
        self.assertTrue(a["in_loss_selection"])
        self.assertEqual(a["growth_gap_contribution_pp"], 0)
        self.assertFalse(b["in_loss_selection"])
        self.assertEqual(b["growth_gap_contribution_pp"], -5)
        for field in ("GP", "Revenue"):
            for value in (0, -1):
                base = part(100, 20) | {field: D(value)}
                p = profiles([base, pair[1]], {"A": [base, pair[1]]}, False)
                self.assertIsNone(p["profiles"][0]["growth_gap_contribution_pp"])

    def test_macro_bridge_separates_declines_from_gap_and_selected_subset(self):
        from decimal import Decimal as D
        from .weekly_market import profiles

        def part(rev, gp):
            return dict(Revenue=D(rev), GP=D(gp))

        # A and B both fall. C grows more slowly than its revenue. D improves
        # from a negative base, so its growth rate cannot classify the change.
        pair = [part(1000, 100), part(1000, 97)]
        codes = {"A": [part(300, 30), part(240, 21)], "B": [part(200, 20), part(190, 19)],
                 "C": [part(400, 55), part(470, 59)], "D": [part(100, -5), part(100, -2)]}
        result = profiles(pair, codes, False)
        a, b, c, d = result["profiles"]
        self.assertEqual(a["delta_gp_sign"], -1)
        self.assertFalse(b["in_loss_selection"])
        self.assertEqual((c["delta_gp_sign"], c["growth_gap_contribution_pp"]), (1, -3))
        self.assertIsNone(d["gp_growth_pct"])
        self.assertEqual(result["gp_bridge"], dict(declines_pp=-10, selected_pp=-9, offsets_pp=7))
        self.assertEqual(result["share"], .9)
        for start in (0, -1):
            series = [part(100, start), part(100, 2)]
            self.assertIsNone(profiles(series, {"A": series}, False)["gp_bridge"])

    def test_slower_decline_within_macro_can_still_widen_market_gap(self):
        from decimal import Decimal as D
        from .weekly_market import profiles
        # A initially contributes 10% of turnover and 20% of profit.
        def part(rev, gp):
            return dict(Revenue=D(rev), GP=D(gp))
        pair = [part(1000, 100), part(950, 92)]
        codes = {"A": [part(100, 20), part(50, 12)], "B": [part(900, 80), part(900, 80)]}
        a = profiles(pair, codes, False)["profiles"][0]
        self.assertEqual(a["growth_gap_contribution_pp"], -3)
        self.assertEqual(a.get("gp_minus_revenue_growth_pp"), 10)

    def test_growth_gap_uses_unrounded_contributions_and_has_its_own_control(self):
        from decimal import Decimal as D
        from .weekly import Discrepancy
        from .weekly_market import profiles
        base = dict(Revenue=D(100), GP=D(100))
        current = dict(Revenue=D("99.996"), GP=D("100.004"))
        detail = {"A": [base, current]}
        a = profiles([base, current], detail, False)["profiles"][0]
        self.assertEqual((a["revenue_growth_contribution_pp"], a["gp_growth_contribution_pp"]), (0, 0))
        self.assertEqual(a["growth_gap_contribution_pp"], .01)
        # Each measure is within tolerance, the gap is off by 0.016 pp.
        with self.assertRaises(Discrepancy):
            profiles([base, dict(Revenue=D("100.004"), GP=D("99.996"))], detail, False)

    def test_subcent_declines_and_precision_across_the_tolerance_boundary(self):
        from decimal import Decimal as D
        from .weekly_market import profiles
        base = dict(Revenue=D(50), GP=D(10))
        current = dict(Revenue=D(50), GP=D("9.996"))
        detail = {k: [base, current] for k in "CAB"}
        total = [dict(Revenue=D(150), GP=D(30)), dict(Revenue=D(150), GP=D("29.988"))]
        m = profiles(total, detail, False)
        self.assertEqual(m["selected"], 3)
        self.assertEqual(m["share"], 1)
        self.assertEqual(m["gp_bridge"], dict(declines_pp=-.04, selected_pp=-.04, offsets_pp=0))
        self.assertEqual([p["delta_gp_sign"] for p in m["profiles"]], [-1, -1, -1])
        a = dict(Revenue=D(300), GP=D("100.0041"))
        control = dict(Revenue=D(300), GP=D("100.0131"))
        m = profiles([control, control], {"A": [a, a]}, False)
        self.assertIsNone(m["share"])
        self.assertEqual(m["selected"], 0)
        self.assertEqual(m["gp_bridge"], dict(declines_pp=0, selected_pp=0, offsets_pp=0))

    def test_many_categories_stay_complete_or_fail_without_partial_output(self):
        data = fixture()
        for r in rows(data, "macro"):
            for _ in range(5):
                other = r.copy()
                other[6] = f"M{len(data['rows'])}"
                update(other, Revenue=0, RawRevenue=0, GP=0, RawGP=0)
                data["rows"].append(other)
        data["row_count"] = len(data["rows"])
        for r in rows(data, "day", Кабинет="cab-a"):
            update(r, FactRows=17, CompleteRows=17)
        for r in rows(data, "total"):
            update(r, FactRows=126, CompleteRows=126)
        for mode in ("full", "percent_only"):
            result = self.run_case(data, output_mode=mode)
            self.assertEqual(result["status"], "PRELIMINARY")
            m = result["macro"]
            self.assertEqual(len(m["profiles"]), 214)
            decoded = [dict(zip(m["profile_fields"], row, strict=True)) for row in m["profiles"]]
            self.assertEqual(len({p["key"] for p in decoded}), m["count"])
            self.assertEqual("gp" in decoded[0], mode == "full")
            self.assertEqual("name" in decoded[0], mode == "full")
            self.assertEqual(next(p for p in decoded if p["key"] == "A")["gp_growth_pct"], -60)
            self.assertEqual(next(p for p in decoded if p["key"] == "A")["growth_gap_contribution_pp"], -90)
        for r in rows(data, "macro"):
            if r[6]:
                r[6] = "猫"*140 + r[6]
        self.assert_blocked(data)
