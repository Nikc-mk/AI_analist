"""Synthetic market and item controls, one common fact per day across all schemes."""
from datetime import date
from fractions import Fraction
import json
from random import Random
import unittest
from unittest.mock import patch

from .test_market import COLUMNS, REQUEST, fixture, independent_funnels, ordered_funnels, rows, update


def item_fixture(codes=("A", "B"), end=date(2026, 12, 20)):
    data = fixture(end)
    data["columns"].append("[Товар_Но]")
    for r in data["rows"]:
        r.append(None)
    # A has a repeat item and two non-overlapping items. B is entirely comparable.
    # The first week of A is 420 / 140, the second 770 / 56 (turnover / profit).
    for i, macro in enumerate(rows(data, "macro")):
        code = macro[6]
        if code not in codes:
            continue
        current = i >= 21
        item = ("repeat" if i % 21 < 12 else ("in" if current else "out")) if code == "A" else "id-" + code
        qty = 1 + int(code == "A" and current)
        cost = (80 if current else 50) if code == "A" else 10
        control = macro.copy()
        control[0] = "detail"
        update(control, **{"МАКРО название": None})
        update(control, Qty=qty, RawQty=qty, Cost=cost, RawCost=cost, CompleteRows=1)
        part = control.copy()
        part[0], part[-1] = "item", item
        data["rows"].extend((control, part))
    data["row_count"] = len(data["rows"])
    return data


def traced_fixture():
    """All A sales move from C&C to DBS. Both sources have ordered units."""
    data = ordered_funnels(item_fixture())
    for r in rows(data, "day"):
        day = r[5]
        # 3 operations/day; keep both cabinets in the market throughout.
        if day <= 20261213:
            if r[3] == "DBS":
                update(r, Revenue=15, GP=5, Qty=0, Cost=15)
            else:
                update(r, Revenue=85, GP=25, Qty=2, Cost=60)
        else:
            if r[3] == "DBS":
                update(r, Revenue=110, GP=8, Qty=2, Cost=80)
            else:
                update(r, Revenue=40, GP=25, Qty=1, Cost=30)
        used = rows(data, "item", DayKey=day, **{"МАКРО код": "A"})[0]
        part = r.copy()
        part[0], part[6], part[-1] = "trace", "A", used[-1]
        if (day > 20261213) == (r[3] == "DBS"):
            update(part, **{k: used[COLUMNS.index(k)] for k in ("Revenue", "GP", "Qty", "Cost")},
                   FactRows=1, CompleteRows=1)
        else:
            update(part, Revenue=None, GP=None, Qty=None, Cost=None, FactRows=None, CompleteRows=None)
        # One filled row per cabinet in this example. Keep the controls consistent.
        data["rows"].append(part)
        if r[3] == "C&C":
            control = part.copy()
            control[0] = "trace_total"
            qty, amount = (12, 125) if day <= 20261213 else (9, 150)
            update(control, **{"Схема работы": None, "Кабинет": None}, CabinetBlank=None, SchemeBlank=None,
                   Revenue=None, GP=None, Qty=None, Cost=None, FactRows=None, CompleteRows=None,
                   Created=amount, RawCreated=amount, OrderedQty=qty, RawOrderedQty=qty,
                   OrderedRows=2, PairedRows=2, CreatedRows=2, FunnelRows=2)
            data["rows"].append(control)
    data["row_count"] = len(data["rows"])
    return data


def shared_yd_fixture(other="FBO"):
    """Only the exact pair shares the first funnel. A third cabinet owns the second."""
    data = traced_fixture()
    extra = f"YD ECOM {other} EXTRA"
    for r in data["rows"]:
        r[1:3] = ["ЕКОМ", "YD"]
        if r[4]:
            r[3] = "FBO" if r[3] == "C&C" else "FBS"
            r[4] = "YD ECOM " + r[3]
    for scheme, cabinet in [(other, extra), ("FBP", "cab-p"), ("DBS", "cab-d")]:
        r = rows(data, "scope")[0].copy()
        r[3:5] = [scheme, cabinet]
        data["rows"].append(r)
    for kind in ("day", "trace"):
        for r in rows(data, kind, Кабинет="YD ECOM FBS"):
            part = r.copy()
            part[3:5] = [other, extra]
            if r[5] == 20261220 or not r[12]:
                data["rows"].remove(r)
            else:
                update(part, Revenue=None, GP=None, Qty=None, Cost=None, FactRows=None, CompleteRows=None)
                update(r, Created=None, RawCreated=None, OrderedQty=None, RawOrderedQty=None,
                       OrderedRows=None, PairedRows=None, CreatedRows=None, FunnelRows=None)
            data["rows"].append(part)
    data["row_count"] = len(data["rows"])
    return data


def extra_items(data, moves):
    """Split one A day in each week without changing any financial total."""
    for w, day in enumerate((20261213, 20261220)):
        base = rows(data, "item", DayKey=day, **{"МАКРО код": "A"})[0]
        for i, delta in enumerate(moves):
            part = base.copy()
            part[-1] = f"item-{i:03}"
            gp = delta * w
            update(part, Revenue=0, RawRevenue=0, GP=gp, RawGP=gp, Qty=0, RawQty=0, Cost=0, RawCost=0)
            data["rows"].append(part)
        value = base[COLUMNS.index("GP")] - w * sum(moves)
        update(base, GP=value, RawGP=value)
        for kind in ("detail", "macro", "day", "total"):
            r = rows(data, kind, DayKey=day)[0]
            count = r[COLUMNS.index("FactRows")] + len(moves)
            update(r, FactRows=count)
            if kind != "macro":
                update(r, CompleteRows=count)
    data["row_count"] = len(data["rows"])
    return data


class MarketItems(unittest.TestCase):
    def run_case(self, data=None, codes=("A", "B"), **options):
        from .market_items import investigate
        self.calls = []

        def fetch(step, query, limit):
            self.calls.append((step, query, limit))
            return data if data is not None else item_fixture(codes)

        return investigate(REQUEST | {"inspect_macros": list(codes)} | options, fetch)

    def test_ecom_yd_shared_funnel_is_by_exact_cabinet_not_by_scheme(self):
        opts = dict(channel="ЕКОМ", inspect_items=["repeat", "in", "out"])
        for other in ("FBO", "FBS"):
            data = shared_yd_fixture(other)
            result = self.run_case(data, **opts)
            self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
            self.assertEqual(result["output_mode"], "full")
            self.assertEqual(result["totals"]["created_revenue"], [875, 1050])
            self.assertEqual(result["totals"]["qty"], [14, 21])
            self.assertTrue(result["checks"]["item_sources"])
            sources = result["created_by_scheme"]
            self.assertEqual(sources["FBO+FBS"]["ordered_qty"], [70, 35])
            self.assertEqual(sources["FBO+FBS"]["paired_sales"]["qty"], [14, 19])
            self.assertEqual(sources[other]["ordered_qty"], [14, 28])
            self.assertEqual(sources["FBO+FBS"]["created_contribution_pp"], -16)
            self.assertEqual(sources[other]["created_contribution_pp"], 36)
            item = result["item_profiles"]["profiles"][0]
            paired = item["created_by_scheme"]["FBO+FBS"]
            self.assertEqual(paired["paired_sales"]["qty"], [4, 6])
            self.assertEqual(paired["paired_sales"]["daily_qty"], [None]*3+[1]*4+[None]*3+[2]*3+[None])
            self.assertEqual(paired["paired_sales"]["daily_gp_contribution_pp"], [None]*3+[-5.71]*3+[-9.52])
            self.assertEqual(sum(paired["source_counts"]), 8)
            self.assertEqual(item["sales_by_scheme"]["FBS"]["qty"], [None, 6 if other == "FBO" else 8])
            self.assertNotIn("name", item)
            # A distinct FBS can have its own funnel. A misplaced one on the member cannot.
            if other == "FBS":
                for row in rows(data, "day", DayKey=20261220, Кабинет="YD ECOM FBS EXTRA"):
                    row[4] = "YD ECOM FBS"
                blocked = self.run_case(data, **opts)
                self.assertEqual((blocked["status"], blocked["step"]), ("BLOCKED", "reconcile"))
                self.assertIn("FBS", blocked["reason"])
                self.assertNotIn("totals", blocked)

    def test_other_fbo_cannot_offset_repeated_errors_in_fully_covered_pair_sales(self):
        data = shared_yd_fixture()
        opts = dict(channel="ЕКОМ", inspect_items=["repeat", "in", "out"])
        for day in (20261218, 20261219):
            # Split the same item between the paired FBS and an independent FBO.
            for kind in ("day", "trace"):
                for cabinet in ("YD ECOM FBS", "YD ECOM FBO EXTRA"):
                    update(rows(data, kind, DayKey=day, Кабинет=cabinet)[0], Revenue=55, GP=4,
                           Qty=1, Cost=40, FactRows=1, CompleteRows=1)
            for kind in ("macro", "detail", "item"):
                r = rows(data, kind, DayKey=day, **{"МАКРО код": "A"})[0]
                update(r, FactRows=2)
                if kind != "macro":
                    update(r, CompleteRows=2)
        update(rows(data, "total")[1], FactRows=23, CompleteRows=23)
        result = self.run_case(data, **opts)
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        for day in (20261218, 20261219):
            update(rows(data, "trace", DayKey=day, Кабинет="YD ECOM FBS")[0], GP=4.01)
            update(rows(data, "trace", DayKey=day, Кабинет="YD ECOM FBO EXTRA")[0], GP=3.99)
        self.assertEqual(self.run_case(data, **opts)["status"], "BLOCKED")

    def test_orders_can_span_both_weeks_when_sales_do_not(self):
        data = traced_fixture()
        # All recorded orders are for "repeat", including days without a sale.
        for r in rows(data, "trace") + rows(data, "trace_total"):
            if r[-1] != "repeat":
                update(r, Revenue=None, GP=None, Qty=None, Cost=None, FactRows=None, CompleteRows=None)
            r[-1] = "repeat"
        opts = dict(market="OZON", inspect_items=["repeat"])
        result = self.run_case(data, **opts)
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        p = result["item_profiles"]["profiles"][0]
        self.assertEqual(p["active_days"], [4, 4])
        cc, dbs = [p["created_by_scheme"][s] for s in ("C&C", "DBS")]
        self.assertEqual(cc["ordered_qty"], [70, 35])
        self.assertEqual(dbs["ordered_qty"], [14, 28])
        self.assertEqual((cc["created_unit_growth_pct"], dbs["created_unit_growth_pct"]), (60, 40))
        self.assertEqual((cc["created_contribution_pp"], dbs["created_contribution_pp"]), (-16, 36))
        self.assertEqual(p["sales_by_scheme"]["C&C"]["daily_gp_contribution_pp"], [None]*3 + [-9.52]*4)
        self.assertEqual(p["sales_by_scheme"]["DBS"]["daily_gp_contribution_pp"], [None]*3 + [3.81]*4)
        self.assertEqual(cc["daily_created_contribution_pp"], [-2.29]*7)
        data["rows"].reverse()
        self.assertEqual(result, self.run_case(data, **opts))
        # Losing one quantity makes the week unavailable, not zero. Money still agrees.
        for kind in ("day", "trace"):
            update(rows(data, kind, DayKey=20261207, Кабинет="cab-a")[0],
                   OrderedQty=None, RawOrderedQty=None, OrderedRows=None, PairedRows=None)
        update(rows(data, "trace_total", DayKey=20261207)[0], OrderedQty=2, RawOrderedQty=2, OrderedRows=1, PairedRows=1)
        update(rows(data, "total", DayKey=20261213)[0], OrderedQty=74, RawOrderedQty=74, OrderedRows=13, PairedRows=13)
        cc = self.run_case(data, **opts)["item_profiles"]["profiles"][0]["created_by_scheme"]["C&C"]
        self.assertEqual(cc["ordered_qty"], [None, 35])
        self.assertIsNone(cc["created_unit_growth_pct"])
        self.assertEqual(cc["created_growth_pct"], -20)

    def test_yd_four_sales_schemes_two_funnel_sources_and_sparse_amounts(self):
        data = item_fixture()
        for r in rows(data, "day"):
            # B sells in the rotating cabinet; C&C records the shared funnel.
            current = r[5] > 20261213
            shared = r[3] == "C&C"
            if shared:
                update(r, Revenue=125 if current else 75, GP=13 if current else 25)
            else:
                update(r, Revenue=25, GP=20 if current else 5)
            part = r.copy()
            part[0], part[6], part[-1] = "trace", "B", "id-B"
            if shared:
                update(part, Revenue=None, GP=None, Qty=None, Cost=None, FactRows=None, CompleteRows=None)
                control = part.copy()
                control[0] = "trace_total"
                update(control, **{"Схема работы": None, "Кабинет": None}, CabinetBlank=None, SchemeBlank=None)
                data["rows"].append(control)
            data["rows"].append(part)
        # A recorded funnel event without an amount is distinct from no event.
        for kind in ("day", "trace"):
            update(rows(data, kind, Кабинет="cab-d")[0], FunnelRows=1, BlankCreatedRows=1)
        day = rows(data, "trace", Кабинет="cab-d")[0][5]
        update(rows(data, "trace_total", DayKey=day)[0], FunnelRows=2, BlankCreatedRows=1)
        update(rows(data, "total")[0], FunnelRows=8, BlankCreatedRows=1)
        data["row_count"] = len(data["rows"])
        result = self.run_case(data, inspect_items=["id-B"])
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        p = result["item_profiles"]["profiles"][0]
        self.assertEqual(set(p["sales_by_scheme"]), {"DBS", "C&C", "FBS", "express"})
        self.assertEqual(p["sales_by_scheme"]["C&C"]["qty"], [None, None])
        self.assertEqual(p["sales_by_scheme"]["FBS"]["qty"], [3, 3])
        self.assertEqual(set(p["created_by_scheme"]), {"C&C", "express"})
        self.assertEqual(p["created_by_scheme"]["C&C"]["created_contribution_pp"], 20)
        express = p["created_by_scheme"]["express"]
        self.assertEqual(sum(express["funnel_source_counts"]), 1)
        self.assertEqual(sum(express["source_counts"]), 0)
        self.assertIsNone(express["created_contribution_pp"])

    def test_pinned_ids_text_integer_budget_and_cabinet_subsets(self):
        data = traced_fixture()
        for r in data["rows"]:
            r[-1] = {"repeat": 123, "out": "00123", "in": 'id"1'}.get(r[-1], r[-1])
        ids = ["00123", 'id"1', "123"]
        opts = dict(market="OZON", inspect_items=ids)
        result = self.run_case(data, **opts)
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        self.assertIn('IN {"00123", "id""1", "123"}', self.calls[0][1])
        self.assertEqual([p["key"] for p in result["item_profiles"]["profiles"][:3]], ids)
        with patch("analytics.weekly_market.MAX_BYTES", 8192):
            small = self.run_case(data, **opts)
            self.assertEqual((small["status"], small["step"]), ("BLOCKED", "output"))
            self.assertNotIn("item_profiles", small)
        # A duplicated funnel event cannot pass by modifying its item control too.
        for kind in ("trace", "trace_total"):
            r = rows(data, kind)[0]
            update(r, FunnelRows=r[COLUMNS.index("FunnelRows")]+1, BlankCreatedRows=1)
        self.assertEqual(self.run_case(data, **opts)["status"], "BLOCKED")

    def test_pins_beyond_first_page_sales_without_orders_and_blank_cabinets(self):
        data = extra_items(traced_fixture(), [0]*100)
        data["rows"] = [r for r in data["rows"] if not r[0].startswith("trace") or r[-1] == "repeat"]
        for day in (20261213, 20261220):
            part = rows(data, "item", DayKey=day)[-1].copy()
            part[0] = "trace"
            update(part, **{"Схема работы": "C&C"}, Кабинет="cab-a", CabinetBlank=0, SchemeBlank=0,
                   RawQty=None, RawCost=None, RawGP=None, RawRevenue=None)
            extra = part.copy()
            update(extra, Кабинет=None, CabinetBlank=1, GP=9654321)
            data["rows"].extend((part, extra))
        data["row_count"] = len(data["rows"])
        result = self.run_case(data, market="OZON", inspect_items=["item-099", "repeat"])
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        page = result["item_profiles"]
        self.assertEqual(page["count"], 104)
        self.assertLess(page["shown"], 104)
        self.assertIsNone(page["next_offset"])
        self.assertEqual([p["key"] for p in page["profiles"][:2]], ["item-099", "repeat"])
        first = page["profiles"][0]
        self.assertEqual(first["sales_by_scheme"]["C&C"]["qty"], [0, 0])
        self.assertEqual(first["sales_by_scheme"]["C&C"]["gp_contribution_pp"], 0)
        self.assertEqual(first["created_by_scheme"]["C&C"]["daily_ordered_qty"], [None]*14)
        self.assertNotIn("9654321", json.dumps(result))

    def test_targeted_item_trace_retains_the_market_and_independent_funnel_days(self):
        data = traced_fixture()
        for mode in ("full", "percent_only"):
            result = self.run_case(data, market="OZON", output_mode=mode, inspect_items=["in", "repeat", "out"])
            self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
            self.assertEqual(len(self.calls), 1)
            query = self.calls[0][1]
            self.assertEqual(query.count("EVALUATE"), 1)
            self.assertEqual(query.count("__Products"), 3)
            for k in ("day", "macro", "hist_day", "detail", "item", "trace_total", "trace"):
                branch = query.split("VAR __"+k+"Rows = ")[1].split("\n)")[0]
                self.assertEqual("__Products" in branch, k.startswith("trace"))
                self.assertIn("__CabinetFilter", branch)
                if k.startswith("trace"):
                    self.assertIn("__Focus", branch)
                    self.assertIn("SUM('Воронка общая МП'[order_qty])", branch)
                    self.assertIn("SUM('Воронка общая МП'[order_amount])", branch)
            self.assertTrue(result["checks"]["item_sources"])
            self.assertEqual(result["totals"]["qty"], [14, 21])
            self.assertEqual(result["macro"]["count"], 4)
            self.assertEqual(result["item_profiles"]["count"], 4)
            new, repeat, out, other = result["item_profiles"]["profiles"]
            self.assertEqual([p["key"] for p in (new, repeat, out, other)], ["in", "repeat", "out", "id-B"])
            self.assertNotIn("sales_by_scheme", other)
            self.assertNotIn("created_by_scheme", other)
            cc, dbs = [repeat["sales_by_scheme"][s] for s in ("C&C", "DBS")]
            self.assertEqual(cc["qty"], [4, None])
            self.assertEqual(dbs["qty"], [None, 8])
            self.assertEqual(cc["daily_qty"], [None]*3+[1]*4+[None]*7)
            self.assertEqual((cc["gp_contribution_pp"], dbs["gp_contribution_pp"]), (-38.1, 15.24))
            self.assertEqual(repeat["created_by_scheme"]["C&C"]["daily_ordered_qty"], [None]*3+[10]*4+[None]*3+[5]*4)
            self.assertIsNone(repeat["created_by_scheme"]["DBS"]["ordered_qty_growth_pct"])
            self.assertNotRegex(json.dumps(result), 'cab-|private-version|"(trace_total|trace)": *\\[')
            if mode == "percent_only":
                self.assertNotRegex(json.dumps(result), '"(gp|revenue|unit_gp|created_revenue|rows)":')

    def test_trace_blocks_missing_days_unknown_items_bad_controls_and_wrong_scope(self):
        opts = dict(market="OZON", inspect_items=["in", "repeat", "out"])
        for kind, change in (("trace_total", dict(RawCreated=9654321)), ("trace", dict(Qty=99)),
                             ("trace", dict(Кабинет="unlisted")), ("trace", dict(Кабинет="B2B-private")),
                             ("trace", {"Схема работы":"express"}), ("trace", {"МАКРО код":"B"}),
                             ("trace", dict(OrderedQty=4, RawOrderedQty=4)), ("trace", None), ("trace_total", None)):
            data = traced_fixture()
            r = rows(data, kind)[0]
            if change is not None:
                update(r, **change)
            else:
                data["rows"].remove(r)
                data["row_count"] -= 1
            result = self.run_case(data, **opts)
            self.assertEqual(result["status"], "BLOCKED", (kind, change))
            self.assertFalse({"totals", "item_profiles", "macro", "created_by_scheme"} & result.keys())
            self.assertNotRegex(json.dumps(result), 'unlisted|private|9654321')
        self.assertEqual(self.run_case(traced_fixture(), market="OZON", inspect_items=["repeat"])["status"], "BLOCKED")
        for bad in ([], ["x"]*2, ["a", "b", "c", "d"], [1], [" "], ["a\nb"], None, "x"):
            self.assertEqual(self.run_case(inspect_items=bad)["step"], "input")
            self.assertFalse(self.calls)
        self.assertEqual(self.run_case(inspect_items=["x"], item_offset=1)["step"], "input")
        self.assertFalse(self.calls)

    def test_blank_funnel_event_does_not_hide_corrupted_complete_order_subsets(self):
        opts = dict(market="OZON", inspect_items=["repeat", "in", "out"])
        for field in ("OrderedQty", "Created"):
            data = traced_fixture()
            update(rows(data, "day")[0], FunnelRows=2, BlankCreatedRows=1)
            update(rows(data, "total")[0], FunnelRows=15, BlankCreatedRows=1)
            self.assertEqual(self.run_case(data, **opts)["status"], "PRELIMINARY")
            for kind in ("trace", "trace_total"):
                r = rows(data, kind)[0]
                value = r[COLUMNS.index(field)] + 1
                update(r, **{field: value, "Raw"+field: value})
            self.assertEqual(self.run_case(data, **opts)["status"], "BLOCKED", field)

    def test_trace_checks_deltas_and_unrounded_percentage_points(self):
        opts = dict(market="OZON", inspect_items=["repeat", "in", "out"])
        for small_base in (False, True):
            data = traced_fixture()
            if small_base:
                # The market base drops from 210 to 1. A cent is now one percentage point.
                update(rows(data, "total")[0], GP=1, RawGP=1, Markup=1/525)
                update(rows(data, "macro", DayKey=20261213)[2], GP=-204, RawGP=-204)
                update(rows(data, "day", DayKey=20261213, Кабинет="cab-a")[0], GP=-184)
            self.assertEqual(self.run_case(data, **opts)["status"], "PRELIMINARY")
            update(rows(data, "trace", DayKey=20261213, Кабинет="cab-a")[0], GP=19.99)
            if not small_base:
                update(rows(data, "trace", DayKey=20261220, Кабинет="cab-b")[0], GP=8.01)
            bad = self.run_case(data, **opts)
            self.assertEqual(bad["status"], "BLOCKED", small_base)
            self.assertNotIn("item_profiles", bad)

    def test_item_funnel_raw_control_tolerance_does_not_accumulate(self):
        data = traced_fixture()
        opts = dict(market="OZON", inspect_items=["repeat", "in", "out"])
        for day in (20261213, 20261212):
            update(rows(data, "trace", DayKey=day, Кабинет="cab-a")[0], Created=100.01)
            update(rows(data, "trace_total", DayKey=day)[0], Created=125.01)
            result = self.run_case(data, **opts)
            self.assertEqual(result["status"], "PRELIMINARY" if day == 20261213 else "BLOCKED")
        self.assertNotIn("item_profiles", result)

    def test_market_and_items_share_one_reconciled_run(self):
        result = self.run_case(output_mode="percent_only")
        self.assertEqual(result["status"], "PRELIMINARY", result)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(result["output_mode"], "percent_only")
        self.assertEqual(result["scope"]["schemes"], ["C&C", "DBS", "express", "FBS"])
        self.assertEqual(result["rules"]["SKU-01"], "detected")
        self.assertEqual(result["macro"]["count"], 4)
        self.assertEqual(result["row_counts"]["item"], 28)
        self.assertTrue(result["checks"]["item_totals"])
        page = result["item_profiles"]
        self.assertEqual((page["count"], page["shown"], page["next_offset"]), (4, 4, None))
        a, b = page["categories"]
        self.assertEqual((a["key"], a["count"], a["selected"], a["share"]), ("A", 3, 2, 1))
        self.assertEqual((b["key"], b["selected"], b["share"]), ("B", 0, None))
        self.assertEqual(a["presence"]["only_base"]["declines_share_pct"], 55.56)
        self.assertEqual(a["presence"]["both"]["declines_share_pct"], 44.44)
        self.assertEqual(a["presence"]["only_current"]["offsets_share_pct"], 100)
        self.assertEqual(a["gp_minus_revenue_growth_pp"], -143.33)
        by_item = {p["key"]: p for p in page["profiles"]}
        repeat = by_item["repeat"]
        self.assertEqual(repeat["qty"], [4, 8])
        self.assertEqual(repeat["active_days"], [4, 4])
        self.assertEqual(repeat["average_price_growth_pct"], -8.33)
        self.assertEqual(repeat["unit_gp_growth_pct"], -80)
        self.assertEqual(repeat["markup_pct"], [40, 10])
        self.assertEqual(repeat["margin_pct"], [33.33, 7.27])
        # -48 over a market baseline of 210; +200 over a baseline of 700.
        self.assertEqual(repeat["gp_growth_contribution_pp"], -22.86)
        self.assertEqual(repeat["revenue_growth_contribution_pp"], 28.57)
        self.assertEqual(repeat["growth_gap_contribution_pp"], -51.43)
        self.assertEqual(by_item["out"]["presence"], "only_base")
        self.assertEqual(by_item["in"]["presence"], "only_current")
        self.assertIsNone(by_item["out"]["gp_growth_pct"])
        self.assertEqual(by_item["out"]["gp_sign"], [1, None])
        self.assertEqual(by_item["in"]["delta_gp_sign"], 1)
        self.assertEqual(by_item["id-B"]["growth_gap_contribution_pp"], 50)
        self.assertNotRegex(json.dumps(result), r'"(?:revenue|gp|cost|average_price|unit_gp|delta_gp|RawGP|rows)":|cab-a|private-version')

    def test_item_drill_keeps_both_cl_ozon_funnels_in_market_control(self):
        end = date(2026, 1, 11)
        data = independent_funnels(item_fixture(end=end), "OZON")
        result = self.run_case(data, market="OZON", end_date=end.isoformat(), output_mode="percent_only")
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(result["checks"]["item_totals"])
        self.assertEqual(result["totals"]["created_revenue_growth_pct"], 20)
        self.assertEqual(result["scope"]["created_cabinets_by_scheme"], {"C&C": [1, 1], "DBS": [1, 1]})
        self.assertNotIn("created_revenue", result["totals"])

    def test_daily_item_profiles_align_dates_and_preserve_missing_operations(self):
        data = ordered_funnels(item_fixture())
        data["rows"].reverse()
        result = self.run_case(data, market="OZON")
        self.assertEqual(result["status"], "PRELIMINARY", result.get("reason"))
        self.assertEqual(result["created_by_scheme"]["DBS"]["ordered_qty"], [14, 28])
        self.assertEqual(len(self.calls), 1)
        series = {p["key"]: p["daily"] for p in result["item_profiles"]["profiles"]}
        repeat = series["repeat"]
        self.assertEqual(repeat["qty"], [None]*3 + [1]*4 + [None]*3 + [2]*4)
        for name, value in (("revenue_growth_pct", 83.33), ("gp_growth_pct", -60),
                            ("average_price_growth_pct", -8.33), ("unit_gp_growth_pct", -80),
                            ("gp_contribution_pp", -5.71)):
            self.assertEqual(repeat[name], [None]*3 + [value]*4)
        self.assertEqual(series["out"]["gp_contribution_pp"], [-9.52]*3 + [None]*4)
        self.assertEqual(series["in"]["gp_contribution_pp"], [3.81]*3 + [None]*4)
        self.assertEqual(series["out"]["gp_growth_pct"], [None]*7)
        self.assertEqual(series["in"]["unit_gp_growth_pct"], [None]*7)

    def test_unit_gp_bridge_compares_all_inspected_items_with_rest_of_market(self):
        # A: 7 -> 14 units, 20 -> 4 per unit. Other: 7 -> 7 units, 10 -> 25 per unit.
        # Reweighting the base by current volumes gives 50/3 vs 15, actual is 11.
        for mode in ("full", "percent_only"):
            result = self.run_case(codes=("A",), output_mode=mode)
            self.assertEqual(result["item_profiles"]["unit_gp_bridge"], dict(
                inspected_qty=[7, 14], other_qty=[7, 7], inspected_qty_share_pct=[50, 66.67],
                inspected_gp_share_pct=[66.67, 24.24], mix_pp=11.11, within_pp=-37.78))
            self.assertEqual(result["totals"]["unit_gp_growth_pct"], -26.67)
            self.assertEqual(len(self.calls), 1)
        # A+B leave zero net units in the other group; "new" has no base.
        for codes in (("A", "B"), ("new",)):
            self.assertIsNone(self.run_case(codes=codes)["item_profiles"]["unit_gp_bridge"])

    def test_unit_gp_bridge_is_symmetric_under_exchanging_groups(self):
        from .market_items import unit_gp_bridge
        rng = Random(485)
        for _ in range(100):
            def group():
                return [dict(Qty=rng.randint(1, 200), GP=rng.randint(-50, 150), FactRows=1) for _ in range(2)]
            a, b = group(), group()
            totals = [{k: left[k] + right[k] for k in left} for left, right in zip(a, b)]
            x, y = unit_gp_bridge(totals, a), unit_gp_bridge(totals, b)
            if totals[0]["GP"] <= 0:
                self.assertIsNone(x)
                self.assertIsNone(y)
                continue
            for k in ("mix_pp", "within_pp"):
                self.assertEqual(x[k], y[k])
            base, current = [Fraction(t["GP"], t["Qty"]) for t in totals]
            self.assertAlmostEqual(x["mix_pp"] + x["within_pp"], float(100 * (current/base - 1)), delta=.010001)
            if current <= 0:
                self.assertIsNone(x["inspected_gp_share_pct"][1])

    def test_missing_days_and_balancing_errors_do_not_pass(self):
        for field in ("Qty", "Cost", "GP", "Revenue"):
            data = item_fixture()
            one, two = rows(data, "item", **{"МАКРО код": "A"})[:2]
            for row, difference in ((one, 1), (two, -1)):
                value = row[COLUMNS.index(field)] + difference
                update(row, **{field: value, "Raw" + field: value})
            result = self.run_case(data)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertFalse({"totals", "macro", "item_profiles"} & result.keys())
        data = item_fixture()
        data["rows"].remove(rows(data, "item")[0])
        data["row_count"] -= 1
        self.assertEqual(self.run_case(data)["status"], "BLOCKED")

    def test_scoped_dax_for_six_markets_and_month_boundary(self):
        from .scope import MATRIX
        end = date(2027, 1, 4)
        for (channel, market), schemes in MATRIX.items():
            data = item_fixture(end=end)
            for r in data["rows"]:
                r[1:3] = [channel, market]
                if r[4]:
                    r[3] = schemes["abcd".index(r[4][-1]) % len(schemes)]
                if r[6] == "B":
                    r[6] = 'B"2'
            result = self.run_case(data, ("A", 'B"2'), channel=channel, market=market, end_date=end.isoformat())
            self.assertEqual(result["status"], "PRELIMINARY", result)
            self.assertEqual(result["periods"], [["2026-12-22", "2026-12-28"], ["2026-12-29", "2027-01-04"]])
            self.assertEqual(result["scope"]["schemes"], list(schemes))
            self.assertEqual(len(self.calls), 1)
            _, q, limit = self.calls[0]
            self.assertEqual(limit, 10000)
            self.assertEqual(q.count("EVALUATE"), 1)
            self.assertIn('TREATAS({"A", "B""2"}, \'Справочник товар\'[МАКРО код])', q)
            self.assertIn("'Справочник товар'[Товар_Но]", q)
            self.assertEqual(q.count('"Товар_Но", BLANK()'), 9)
            self.assertNotRegex(q, "Выкупаемость|Рекламн|Остатки|TOPN|ПЛАН код")
            for kind in ("day", "macro", "detail", "item"):
                section = q.split(f"VAR __{kind}Rows = ")[1].split("\n)")[0]
                self.assertEqual("__Focus" in section, kind in ("detail", "item"))
                for key in ("Channel", "Market", "Scheme", "Cabinet"):
                    self.assertIn(f"__{key}Filter", section)
                self.assertIn("DATE(2026, 12, 22), DATE(2027, 1, 4)", section)

    def test_bad_arguments_are_rejected_before_fetch(self):
        for options in [dict(inspect_macros=v) for v in (None, "A", [], [False], [None], [" A"], ["A", "A"],
                                                       ["A", "B", "C", "D"], ["A\nB"], ["A"*151])] + [
                dict(item_offset=False), dict(item_offset=10000), dict(item_offset=-1), dict(scheme="DBS"),
                dict(item="id"), dict(cabinet="cab-a"), dict(output_mode="unknown"), dict(query="EVALUATE")]:
            with self.subTest(options=options):
                result = self.run_case(**options)
                self.assertEqual((result["status"], result["step"]), ("BLOCKED", "input"))
                self.assertFalse(self.calls)

    def test_corrupt_rows_cannot_supply_a_partial_answer_or_diagnostics_with_amounts(self):
        for kind, field, value in [
                ("detail", "RawGP", 9654321), ("detail", "Qty", None), ("item", "CompleteRows", 0),
                ("item", "RawCost", 9654321), ("item", "RawQty", 1.001), ("item", "FactRows", None),
                ("item", "Канал", "ЕКОМ"), ("item", "Кабинет", "private"), ("item", "DayKey", 20261221),
                ("item", "МАКРО код", "new"), ("item", "Created", 9654321), ("item", "Товар_Но", "id-B"),
                ("item", "Товар_Но", 2**53), ("item", "Товар_Но", None), ("item", "Товар_Но", " "),
                ("macro", "Товар_Но", "private"), ("day", "Кабинет", "B2B-private"),
                ("total", "QtyWithoutAmountRows", 1)]:
            data = item_fixture()
            rows(data, kind)[0][data["columns"].index("[" + field + "]")] = value
            result = self.run_case(data)
            self.assertEqual(result["status"], "BLOCKED", (kind, field, value))
            self.assertNotRegex(json.dumps(result), '9654321|private|cab-|"(totals|macro_key|item_profiles|rules)":')
        data = item_fixture()
        data["rows"].append(rows(data, "item")[0].copy())
        data["row_count"] += 1
        self.assertEqual(self.run_case(data)["status"], "BLOCKED")
        for data in [item_fixture(("A",)), item_fixture() | dict(truncated=True), fixture()]:
            self.assertEqual(self.run_case(data)["status"], "BLOCKED")
        self.assertEqual(self.run_case(codes=("missing",))["status"], "BLOCKED")

    def test_zero_and_negative_facts_do_not_mean_missing_and_a01_is_not_a_decline(self):
        data = extra_items(item_fixture(), [-10, 10])
        first = rows(data, "item", DayKey=20261213, **{"МАКРО код":"A"})
        update(first[-2], GP=-20, RawGP=-20)
        update(first[-1], GP=20, RawGP=20)
        result = self.run_case(data)
        page = result["item_profiles"]
        self.assertEqual(page["categories"][0]["a01_count"], 1)
        loss, gain = [next(p for p in page["profiles"] if p["key"] == k) for k in ("item-001", "item-000")]
        self.assertEqual(gain["presence"], "both")
        self.assertEqual(gain["qty"], [0, 0])
        self.assertEqual(gain["daily"]["qty"], ([None]*6 + [0])*2)
        self.assertEqual(gain["daily"]["unit_gp_growth_pct"], [None]*7)
        self.assertTrue(gain["a01"])
        self.assertEqual(gain["delta_gp_sign"], 1)
        self.assertIsNone(gain["gp_growth_pct"])
        self.assertIsNone(gain["unit_gp_growth_pct"])
        self.assertEqual(gain["markup_pct"], [None, None])
        self.assertFalse(loss["a01"])
        self.assertEqual(loss["delta_gp_sign"], -1)
        self.assertEqual(loss["margin_pct"], [None, None])

    def test_missing_week_and_full_mode_use_same_controls(self):
        codes = ("new", "A", "B")
        data = item_fixture(codes)
        data.pop("data_version")
        relative = self.run_case(data, codes, output_mode="percent_only")
        calls = self.calls
        full = self.run_case(data, codes, output_mode="full")
        self.assertEqual(calls, self.calls)
        self.assertFalse(full["version_checked"])
        self.assertEqual(full["checks"], relative["checks"])
        for p, q in zip(relative["item_profiles"]["profiles"], full["item_profiles"]["profiles"], strict=True):
            self.assertEqual(set(q) - set(p), {"revenue", "gp", "delta_gp", "delta_revenue", "average_price", "unit_gp"})
            self.assertEqual(p, {k: q[k] for k in p})
        new = full["item_profiles"]["profiles"][0]
        self.assertEqual(new["gp"], [None, 35])
        self.assertEqual(new["presence"], "only_current")
        self.assertEqual(new["growth_gap_contribution_pp"], 1.67)
        self.assertIsNone(new["gp_minus_revenue_growth_pp"])

    def test_paged_profiles_are_complete_stable_and_distinct_from_coverage(self):
        data = extra_items(item_fixture(), [-1] * 100 + [50, 50])
        # B has operations but zero net units. Its profit still contributes
        # to the inspected group, including on pages with no B profiles.
        for kind in ("detail", "item"):
            for row in rows(data, kind, **{"МАКРО код": "B"}):
                update(row, Qty=0, RawQty=0)
        for mode in ("full", "percent_only"):
            first = self.run_case(data, output_mode=mode)
            page = first["item_profiles"]
            self.assertEqual(page["unit_gp_bridge"]["inspected_gp_share_pct"], [83.33, 84.85])
            self.assertEqual(page["unit_gp_bridge"]["mix_pp"], 22.22)
            self.assertLess(page["shown"], page["categories"][0]["selected"])
            self.assertGreaterEqual(page["categories"][0]["share"], .8)
            self.assertLess(page["categories"][0]["shown_selected"], page["categories"][0]["selected"])
            self.assertEqual({p["macro_key"] for p in page["profiles"]}, {"A", "B"})
            self.assertTrue({"out", "repeat", "in", "item-100", "item-101"} <= {p["key"] for p in page["profiles"]})
            data["rows"].reverse()
            self.assertEqual(first, self.run_case(data, output_mode=mode))
            seen = set()
            while True:
                page = first["item_profiles"]
                self.assertLessEqual(len(json.dumps(first, ensure_ascii=False, separators=(",", ":")).encode()), 48640)
                self.assertEqual(page["offset"], len(seen))
                self.assertEqual(len(page["profiles"]), page["shown"])
                self.assertGreater(page["shown"], 0)
                self.assertLessEqual(page["shown"], 32)
                for category in page["categories"]:
                    shown = [p for p in page["profiles"] if p["macro_key"] == category["key"]]
                    self.assertEqual(category["shown"], len(shown))
                    self.assertEqual(category["shown_selected"], sum(p["in_loss_selection"] for p in shown))
                for p in page["profiles"]:
                    self.assertNotIn(p["key"], seen)
                    seen.add(p["key"])
                if page["next_offset"] is None:
                    break
                first = self.run_case(data, output_mode=mode, item_offset=page["next_offset"])
                self.assertEqual(first["item_profiles"]["unit_gp_bridge"], page["unit_gp_bridge"])
            self.assertEqual(len(seen), 106)
            self.assertEqual(self.run_case(data, output_mode=mode, item_offset=106)["status"], "BLOCKED")

    def test_random_partitions_against_exact_rational_controls(self):
        rng = Random(356)
        for _ in range(36):
            changes = [rng.randrange(-100, 101) for _ in range(rng.randrange(1, 14))]
            data = extra_items(item_fixture(), changes)
            rng.shuffle(data["rows"])
            page = self.run_case(data)["item_profiles"]
            # A: -60 from the disappearing item, +24 from the appearing one.
            expected = {"out": -60, "in": 24, "repeat": -48-sum(changes)}
            expected.update({f"item-{i:03}": v for i, v in enumerate(changes)})
            declines = -sum(min(0, v) for v in expected.values())
            selected = 0
            for p in page["profiles"]:
                if p["macro_key"] != "A":
                    continue
                delta = expected[p["key"]]
                revenue = {"out": -180, "in": 330, "repeat": 200}.get(p["key"], 0)
                gap = Fraction(100*delta, 210) - Fraction(100*revenue, 700)
                self.assertEqual(p["growth_gap_contribution_pp"], float(round(gap, 2)))
                if p["in_loss_selection"]:
                    self.assertLess(delta, 0)
                    selected -= delta
            self.assertGreaterEqual(5*selected, 4*declines)
            self.assertEqual(page["categories"][0]["share"], selected/declines)
