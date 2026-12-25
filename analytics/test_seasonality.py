"""Holiday transition: calendar and weekday controls overlap but do not coincide."""
from datetime import date, timedelta
import json
import unittest

from .test_market import COLUMNS, REQUEST, fixture, rows, update
from .test_market_items import item_fixture


END = date(2027, 1, 10)


def holiday():
    data = fixture(END)
    # This year turnover and profit halve, but both weeks are twice last year's calendar levels.
    for kind in ("total", "day", "macro"):
        for r in rows(data, kind):
            rev, gp = (200, 60) if r[5] < 20270104 else (100, 30)
            if kind == "total":
                qty, cost = (r[COLUMNS.index(k)] for k in ("Qty", "Cost"))
                update(r, Revenue=7*rev, RawRevenue=7*rev, GP=7*gp, RawGP=7*gp,
                       Markup=7*gp/cost, Price=7*rev/qty)
            elif kind == "day" and r[4] == "cab-a":
                update(r, Revenue=rev-20, GP=gp-5)
            elif kind == "macro" and r[6] in ("A", "B"):
                a = r[6] == "A"
                v, g = (rev-40, gp-10) if a else (25, 5)
                update(r, Revenue=v, RawRevenue=v, GP=g, RawGP=g)
    return with_history(data)


def with_history(data):
    roster = [(r[3], r[4]) for r in rows(data, "scope")]
    for first, length in ((date(2025, 12, 28), 15), (date(2026, 11, 30), 28)):
        for i in range(length):
            day = first + timedelta(days=i)
            rev, gp = (100, 30) if day < date(2026, 1, 4) else (50, 15)
            if day.year == 2026 and day.month >= 11:
                # Four weekly levels 80, 120, 100, 200; median 110, not their mean.
                rev = [80, 120, 100, 200][i//7]
                gp = [20, 40, 30, 60][i//7]

            def add(kind, r, g, count=1, **keys):
                fields = dict(Kind=kind, Канал="CL", Маркетплейс="YD", DayKey=int(day.strftime("%Y%m%d")),
                              Revenue=r, GP=g, RawRevenue=r, RawGP=g, FactRows=count, CompleteRows=count, **keys)
                data["rows"].append([fields.get(k) for k in COLUMNS] + [None]*(len(data["columns"])-len(COLUMNS)))
            add("hist_total", rev, gp, count=2)
            for j, (s, c) in enumerate((roster[0], roster[1+i%3])):
                v, g = (rev-10, gp-5) if not j else (10, 5)
                add("hist_day", v, g, **{"Схема работы": s}, Кабинет=c, SchemeBlank=0, CabinetBlank=0)
                add("hist_macro", v, g, **{"МАКРО код": "B" if j else "A"})
    data["row_count"] = len(data["rows"])
    return data


class Seasonality(unittest.TestCase):
    def run_case(self, data, end=END, **options):
        from .weekly_market import investigate
        self.calls = []

        def fetch(step, query, limit):
            self.calls.append(query)
            return data

        return investigate(REQUEST | dict(end_date=end.isoformat()) | options, fetch)

    def test_post_holiday_drop_and_year_over_year_growth_are_different_questions(self):
        result = self.run_case(holiday())
        self.assertEqual(result["status"], "PRELIMINARY", result)
        self.assertEqual(result["totals"]["gp_growth_pct"], -50)
        self.assertIn("seasonality", result.keys())
        context = result["seasonality"]
        calendar, weekdays = context["calendar"], context["weekdays"]
        self.assertEqual(calendar["periods"], [["2025-12-28", "2026-01-03"], ["2026-01-04", "2026-01-10"]])
        self.assertEqual(weekdays["periods"], [["2025-12-29", "2026-01-04"], ["2026-01-05", "2026-01-11"]])
        for metric in ("revenue", "gp"):
            self.assertEqual(calendar["status"], "observed")
            self.assertEqual(calendar[f"{metric}_prior_growth_pct"], -50)
            self.assertEqual(calendar[f"{metric}_diff_pp"], 0)
            self.assertEqual(calendar[f"{metric}_yoy_pct"], [100, 100])
            self.assertEqual(weekdays[f"{metric}_prior_growth_pct"], -46.15)
            self.assertEqual(weekdays[f"{metric}_diff_pp"], -3.85)
            self.assertEqual(weekdays[f"{metric}_yoy_pct"], [115.38, 100])
        trend = context["trend"]
        self.assertEqual(trend["days"], [7]*4)
        self.assertEqual(trend["revenue_vs_median_pct"], [81.82, -9.09])
        self.assertEqual(trend["gp_vs_median_pct"], [71.43, -14.29])
        self.assertEqual(trend["gp_prior_vs_median_pct"], [-42.86, 14.29, -14.29, 71.43])
        self.assertEqual(trend["revenue_vs_last_prebase_pct"], [0, -50])
        self.assertEqual(trend["gp_vs_last_prebase_pct"], [0, -50])
        self.assertEqual(result["row_counts"]["hist_total"], 43)
        self.assertEqual(result["row_counts"]["hist_day"], 86)
        self.assertEqual(len(self.calls), 1)

    def test_report_above_median_can_be_below_last_prebase_week(self):
        data = with_history(fixture(END))
        trend = self.run_case(data)["seasonality"]["trend"]
        self.assertGreater(trend["revenue_vs_median_pct"][1], 0)
        self.assertEqual(trend["revenue_vs_last_prebase_pct"], [-50, -25])
        self.assertEqual(trend["gp_vs_last_prebase_pct"], [-50, -45])
        for kind in ("hist_total", "hist_day", "hist_macro"):
            for r in rows(data, kind):
                if r[5] >= 20261221:
                    update(r, GP=0, RawGP=0)
        trend = self.run_case(data)["seasonality"]["trend"]
        self.assertEqual(trend["gp_vs_last_prebase_pct"], [None, None])
        self.assertEqual(trend["revenue_vs_last_prebase_pct"], [-50, -25])

    def test_market_seasonality_cannot_be_assigned_to_a_macro_without_history(self):
        result = self.run_case(holiday())
        by_code = {p["key"]: p for p in result["macro"]["profiles"]}
        self.assertEqual(by_code["A"].get("calendar_gp_prior_growth_pct"), -60)
        self.assertEqual(by_code["A"]["calendar_gp_diff_pp"], 0)
        self.assertEqual(by_code["A"]["calendar_gp_yoy_pct"], [100, 100])
        self.assertEqual(by_code["B"]["calendar_gp_prior_growth_pct"], 0)
        self.assertIsNone(by_code["new"]["calendar_gp_diff_pp"])
        self.assertEqual(by_code["new"]["calendar_revenue_yoy_pct"], [None, None])

    def test_selective_underperformance_despite_matching_market_transition(self):
        data = holiday()
        for r in rows(data, "hist_macro"):
            if 20260104 <= r[5] <= 20260110:
                # The same market decline, but A held up better last year; B took the losses.
                value = 14 if r[6] == "A" else 1
                update(r, GP=value, RawGP=value)
        result = self.run_case(data)
        self.assertEqual(result["seasonality"]["calendar"]["gp_diff_pp"], 0)
        by_code = {p["key"]: p for p in result["macro"]["profiles"]}
        self.assertEqual(by_code["A"]["calendar_gp_prior_growth_pct"], -44)
        self.assertEqual(by_code["A"]["calendar_gp_diff_pp"], -16)
        self.assertEqual(by_code["B"]["calendar_gp_diff_pp"], 80)

    def test_windows_are_independent_and_missing_days_are_not_zero(self):
        data = holiday()
        data["rows"] = [r for r in data["rows"] if r[5] not in (20251228, 20261201)]
        data["row_count"] = len(data["rows"])
        result = self.run_case(data)
        context = result["seasonality"]
        self.assertEqual(context["calendar"]["days"], [6, 7])
        self.assertEqual(context["trend"]["days"], [6, 7, 7, 7])
        for label in ("calendar", "trend"):
            self.assertEqual(context[label]["status"], "incomplete")
            self.assertEqual(set(context[label]), {"status", "days", "periods"})
        self.assertEqual(context["weekdays"]["gp_diff_pp"], -3.85)
        self.assertNotIn("calendar_gp_diff_pp", result["macro"]["profiles"][1])
        no_history = self.run_case(fixture(END))
        self.assertEqual(no_history["status"], "PRELIMINARY")
        for v in no_history["seasonality"].values():
            self.assertEqual(v["status"], "incomplete")
            self.assertFalse(any(v["days"]))

    def test_calendar_leap_day_cannot_be_dropped_or_double_counted(self):
        for end in (date(2024, 3, 10), date(2025, 3, 9)):
            result = self.run_case(fixture(end), end)
            self.assertEqual(result["seasonality"]["calendar"],
                             dict(status="calendar_mismatch", periods=[], days=[]))
            self.assertEqual(result["seasonality"]["weekdays"]["days"], [0, 0])
        end = date(2024, 3, 14)
        context = self.run_case(fixture(end), end)["seasonality"]
        self.assertEqual(context["calendar"]["periods"][0], ["2023-03-01", "2023-03-07"])
        self.assertEqual(context["weekdays"]["periods"][0], ["2023-03-03", "2023-03-09"])

    def test_earliest_supported_pair_never_requests_an_unsupported_dax_date(self):
        end = date(1900, 3, 14)
        result = self.run_case(fixture(end), end)
        self.assertEqual(result["status"], "PRELIMINARY")
        self.assertNotRegex(self.calls[0], r"DATE\((1899|1900, [12],)")
        self.assertTrue(all(not v["periods"] for v in result["seasonality"].values()))

    def test_changed_selling_scope_is_visible_even_with_complete_weeks(self):
        data = holiday()
        for r in rows(data, "hist_day", Кабинет="cab-d"):
            if r[5] < 20260112:
                update(r, Кабинет="cab-b", **{"Схема работы": "DBS"})
        context = self.run_case(data)["seasonality"]
        self.assertEqual(context["calendar"]["status"], "scope_changed")
        self.assertEqual(context["weekdays"]["status"], "scope_changed")
        self.assertEqual(context["trend"]["status"], "observed")
        self.assertNotIn("cab-", json.dumps(context))

    def test_both_breakdowns_losing_the_same_operation_still_fails(self):
        data = holiday()
        for kind in ("hist_day", "hist_macro"):
            data["rows"].remove(rows(data, kind)[0])
        data["row_count"] -= 2
        result = self.run_case(data)
        self.assertEqual((result["status"], result["step"]), ("BLOCKED", "history"))
        self.assertFalse({"totals", "seasonality", "macro"} & result.keys())

    def test_equal_and_opposite_daily_tolerances_accumulate_inside_a_category(self):
        data = holiday()
        for day in (20251229, 20251230):
            for r in rows(data, "hist_macro", DayKey=day):
                update(r, GP=25.01 if r[6] == "A" else 4.99)
        result = self.run_case(data)
        self.assertEqual((result["status"], result["step"]), ("BLOCKED", "history"))
        self.assertIn("GP", result["reason"])

    def test_blank_history_cabinet_cannot_make_a_day_complete(self):
        data = holiday()
        expected = self.run_case(data)
        extra = rows(data, "hist_day")[0].copy()
        update(extra, Кабинет=None, CabinetBlank=1, GP=9654321)
        data["rows"].append(extra)
        data["row_count"] += 1
        self.assertEqual(self.run_case(data), expected)
        data["rows"] = [r for r in data["rows"] if r[5] != 20251228 or r is extra]
        data["row_count"] = len(data["rows"])
        self.assertEqual(self.run_case(data)["seasonality"]["calendar"]["status"], "incomplete")

    def test_trend_needs_all_four_weekly_levels_for_the_same_macro(self):
        data = holiday()
        for r in rows(data, "hist_macro"):
            if 20261214 <= r[5] <= 20261220 and r[6] == "A":
                r[6] = "other"
        result = self.run_case(data)
        by_code = {p["key"]: p for p in result["macro"]["profiles"]}
        self.assertEqual(result["seasonality"]["trend"]["status"], "observed")
        self.assertEqual(by_code["A"]["trend_gp_vs_median_pct"], [None, None])
        self.assertEqual(by_code["B"]["trend_gp_vs_median_pct"], [0, 0])
        self.assertEqual(by_code["A"]["calendar_gp_diff_pp"], 0)
        self.assertNotIn("other", by_code)

    def test_invalid_history_never_supplies_a_partial_or_monetary_diagnostic(self):
        for kind, field, value in (("hist_total", "RawRevenue", 9654321), ("hist_day", "RawGP", None),
                                   ("hist_day", "CompleteRows", 0), ("hist_macro", "FactRows", 2),
                                   ("hist_macro", "DayKey", 20270104), ("hist_day", "Кабинет", "B2B-private"),
                                   ("hist_day", "Кабинет", None), ("hist_day", "Схема работы", "FBO"),
                                   ("hist_total", "Канал", "ЕКОМ"), ("hist_macro", "Кабинет", "private"),
                                   ("hist_total", "Created", 9654321)):
            with self.subTest(field=field, kind=kind):
                data = holiday()
                update(rows(data, kind)[0], **{field: value})
                result = self.run_case(data)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertNotRegex(json.dumps(result), '9654321|private|cab-|"(.+_pct|totals|seasonality|macro_key)":')
        data = holiday()
        data["rows"].append(rows(data, "hist_total")[0].copy())
        data["row_count"] += 1
        self.assertEqual(self.run_case(data)["status"], "BLOCKED")

    def test_null_nonpositive_denominators_and_zero_facts_are_distinct(self):
        for amount in (0, -5):
            data = holiday()
            for kind in ("hist_day", "hist_macro", "hist_total"):
                for r in rows(data, kind):
                    if r[5] <= 20260103 and (kind == "hist_total" or r[4] == "cab-a" or r[6] == "A"):
                        g = amount if kind == "hist_total" else amount - 5
                        update(r, GP=g, RawGP=g)
            cal = self.run_case(data)["seasonality"]["calendar"]
            self.assertEqual(cal["status"], "observed")
            self.assertEqual(cal["gp_yoy_pct"], [None, 100])
            self.assertIsNone(cal["gp_prior_growth_pct"])
            self.assertIsNone(cal["gp_diff_pp"])
            self.assertEqual(cal["revenue_diff_pp"], 0)

    def test_history_in_drill_keeps_the_same_market_and_no_item_history(self):
        from .market_items import investigate
        overview = self.run_case(with_history(fixture(END)), output_mode="percent_only")
        data = with_history(item_fixture(end=END))
        data["rows"].reverse()
        calls = []

        def fetch(step, query, limit):
            calls.append(query)
            return data

        drill = investigate(REQUEST | dict(end_date=END.isoformat(), inspect_macros=["A", "B"],
                                           output_mode="percent_only"), fetch)
        self.assertEqual(drill["status"], "PRELIMINARY", drill)
        for k in ("seasonality", "totals", "macro"):
            self.assertEqual(drill[k], overview[k])
        self.assertEqual(len(calls), 1)
        for q in (calls[0], self.calls[0]):
            self.assertEqual(q.count("EVALUATE"), 1)
            self.assertIn("DATE(2025, 12, 28), DATE(2026, 1, 11)", q)
            self.assertIn("DATE(2026, 11, 30), DATE(2026, 12, 27)", q)
            for part in ("hist_total", "hist_day", "hist_macro"):
                branch = q.split(f"VAR __{part}Rows = ")[1].split("\n)")[0]
                for key in ("__HistoryDates", "__ChannelFilter", "__MarketFilter", "__SchemeFilter",
                            "__CabinetFilter", "[sales_amount]", "[profit_amount]", '"Учтенный"'):
                    self.assertIn(key, branch)
                self.assertNotRegex(branch, "__Focus|Товар_Но|Воронка|cost_amount|sales_qty")
        self.assertNotRegex(json.dumps(drill), r'cab-|private-version|"(rows|revenue|gp|RawGP|cost|average_price)":')
