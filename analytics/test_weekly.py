"""Contract examples for the Build cabinet pilot. No MCP or optional packages needed."""
from datetime import date, timedelta
import json
from pathlib import Path
import random
import unittest
from unittest.mock import patch

from . import weekly
from .weekly_dax import parameters, queries
from .weekly_output import present, relative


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


def negative_fixture():
    data = fixture()
    # One current-only loss and one continuing loss under a blank macro code.
    set_total(data, GP1=212, DeltaGP=-98)
    data["Q6b"]["rows"][1][11] = -2
    data["Q6b"]["rows"][2][11] = -3
    data["Q6b"]["rows"][2][13] = -23
    data["days"]["rows"][7][7] = 26
    for row in data["items"]["rows"]:
        if row[4].startswith("2027-01-01") and row[6] in ("new", "other"):
            row[9] = -2 if row[6] == "new" else -3
    return data


class Pilot(unittest.TestCase):
    def run_case(self, data, request=REQUEST):
        self.calls = []
        def fetch(step, query, max_rows):
            self.calls.append(step)
            return data[step]
        return weekly.investigate(request, fetch)

    def test_retail_cabinet_only_before_ssas(self):
        for name in ("b2b-private", "private B2B", "B2B", "B2Bshop", "shopb2B"):
            result = self.run_case(fixture(), REQUEST | dict(cabinet=name))
            self.assertEqual(self.calls, [])
            self.assertEqual(result["step"], "input")
            self.assertNotIn("private", str(result))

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

    def test_item_profiles_distinguish_local_and_cabinet_effects_without_priorities(self):
        r = self.run_case(fixture())
        block = r["item_profiles"]
        self.assertEqual(block["a01"]["count"], 0)
        items = {p["key"]:p for p in block["profiles"]}
        self.assertEqual(list(items), ["new", "old", "other", "same"])
        self.assertEqual(block["count"], len(items))
        p = items["same"]
        self.assertEqual((p["macro_key"], p["presence"], p["qty"]), ("A", "both", [7, 7]))
        self.assertEqual((p["gp"], p["delta_gp"], p["gp_growth_pct"]), ([210, 217], 7, 3.33))
        self.assertEqual((p["unit_revenue_growth_pct"], p["unit_gp_growth_pct"]), (50, 3.33))
        self.assertEqual(p["cabinet"]["margin_contribution_pp"], -9.1)
        self.assertEqual(p["macro"]["margin_contribution_pp"], -11.42)
        self.assertEqual(p["cabinet"]["gp_growth_contribution_pp"], 2.26)
        self.assertEqual(p["macro"]["gp_growth_contribution_pp"], 2.41)
        self.assertTrue({"cabinet_gain", "macro_gain", "cabinet_margin_drag"} <= set(p["reasons"]))
        self.assertEqual(items["old"]["presence"], "only_base")
        self.assertEqual(items["old"]["gp_sign"], [1, None])
        self.assertFalse(items["old"]["a01"])
        self.assertEqual(items["other"]["gp_sign"], [1, 0])
        self.assertIsNone(items["other"]["macro_key"])
        self.assertIsNone(items["new"]["macro"]["gp_growth_contribution_pp"])
        self.assertNotIn("priority", json.dumps(block))
        self.assertNotIn("score", json.dumps(block))

    def test_a01_uses_current_gp_not_delta_or_presence(self):
        r = self.run_case(negative_fixture())
        self.assertIn("A01", r["flags"])
        block = r["item_profiles"]
        negative = {p["key"]:p for p in block["profiles"] if p["a01"]}
        self.assertEqual(set(negative), {"other", "new"})
        self.assertEqual(negative["new"]["presence"], "only_current")
        self.assertEqual(negative["new"]["a01_share_pct"], 40)
        self.assertEqual(negative["other"]["a01_share_pct"], 60)
        a = block["a01"]
        self.assertEqual((a["count"], a["only_current"], a["both"], a["remaining_count"]), (2, 1, 1, 0))
        self.assertEqual(a["current_gp"], -5)
        self.assertEqual(r["totals"]["gp"], [310, 212])

    def test_percent_only_is_a_projection_of_the_same_verified_run(self):
        base = self.run_case(negative_fixture())
        r = self.run_case(negative_fixture(), REQUEST | dict(output_mode="percent_only"))
        self.assertEqual(r["status"], "PRELIMINARY", r)
        self.assertEqual(self.calls, ["Q6a", "Q6b", "days", "items"])
        self.assertEqual(r["output_mode"], "percent_only")
        self.assertEqual(r["checked_facts_count"], len(base["checked_facts"]))
        self.assertEqual(r["macro"]["profile_remainder"]["count"], 0)
        self.assertEqual(r["offers"]["presence"]["both"]["qty"], [8, 8])
        self.assertEqual(r["totals"]["gp_growth_pct"], base["totals"]["gp_growth_pct"])
        self.assertEqual(r["flags"], base["flags"])
        self.assertEqual(r["item_profiles"]["a01"]["count"], 2)
        self.assertEqual(r["item_profiles"]["profiles"][0]["gp_sign"], [None, -1])
        self.assertEqual(r["macro"]["largest_comparable_abs"]["delta_gp_sign"], -1)
        forbidden = {"gp", "cost", "revenue", "delta_gp", "unit_revenue", "unit_gp", "current_gp",
                     "delta_unit_gp", "delta_unit_revenue", "checked_facts", "declines", "offsets",
                     "covered", "remaining", "macro_declines", "macro_offsets"}
        def verify(value):
            if isinstance(value, dict):
                self.assertFalse(forbidden.intersection(value))
                for k, v in value.items():
                    if k != "numeric_formats":
                        verify(v)
            elif isinstance(value, list):
                for item in value:
                    verify(item)
        verify(r)
        self.assertNotIn("remaining", r["offers"])
        self.assertNotIn("remaining", r["details"][0]["offers"])
        self.assertIn("Валовая прибыль", base["checked_facts"][0])
        self.assertNotIn("ВП", " ".join(base["checked_facts"] + r["limits"]))
        for fact in base["checked_facts"]:
            self.assertNotIn(fact, json.dumps(r, ensure_ascii=False))

    def test_percent_only_is_invariant_to_scaling_all_amounts(self):
        request = REQUEST | dict(output_mode="percent_only")
        for sample in (fixture, negative_fixture):
            reference = self.run_case(sample(), request)
            self.assertEqual(reference["status"], "PRELIMINARY")
            for scale in (17, 10393):
                data = sample()
                for table in data.values():
                    for i, name in enumerate(table["columns"]):
                        if name.strip("[]01") in ("Revenue", "GP", "Cost", "DeltaGP"):
                            for row in table["rows"]:
                                if row[i] is not None:
                                    row[i] *= scale
                self.assertEqual(self.run_case(data, request), reference)

    def test_smaller_page_still_reports_the_completed_cabinet_check(self):
        request = REQUEST | dict(output_mode="percent_only")
        baseline = self.run_case(negative_fixture(), request)
        size = len(json.dumps(baseline, ensure_ascii=False, separators=(",", ":")).encode())
        # Only the last profile no longer fits. The ledger, P1 and A01 are unchanged.
        with patch("analytics.weekly_output.MAX_BYTES", size - 1):
            page = self.run_case(negative_fixture(), request)
        self.assertEqual(self.calls, ["Q6a", "Q6b", "days", "items"])
        self.assertEqual(page["status"], "PRELIMINARY")
        for field in ("totals", "offers", "macro", "checked_facts_count"):
            self.assertEqual(page[field], baseline[field])
        block = page["item_profiles"]
        self.assertEqual((block["shown"], block["count"], block["next_offset"]), (3, 4, 3))
        self.assertEqual(block["a01"]["count"], 2)
        self.assertIn("Предварительная сверка завершена", block["page_note"])
        self.assertIn("3 из 4", block["page_note"])
        self.assertNotIn("reason", page)

    def test_only_confirmed_size_failure_reports_an_output_limit(self):
        request = REQUEST | dict(output_mode="percent_only")
        with patch("analytics.weekly_output.MAX_BYTES", 1):
            oversized = self.run_case(fixture(), request)
        with patch.object(weekly, "present", side_effect=ValueError("PRIVATE")):
            invalid = self.run_case(fixture(), request)
        for result in (oversized, invalid):
            self.assertEqual((result["status"], result["step"]), ("BLOCKED", "output"))
            self.assertNotIn("item_profiles", result)
            self.assertNotIn("PRIVATE", str(result))
        self.assertIn("лимит", oversized["reason"])
        self.assertNotIn("лимит", invalid["reason"])

    def test_negative_current_gp_can_improve_and_a01_counts_include_omitted_profiles(self):
        scope, days, _ = parameters(REQUEST)
        pairs = {f"K{i:02}": ((20, 1, -3, 1), (20, 1, -1, 1)) for i in range(50)}
        pairs["flat"] = ((20, 1, 5, 1), (20, 1, 5, 1))
        total = [(1020, 51, -145, 51), (1020, 51, -45, 51)]
        offers = [dict(key=k, sku=k, channel="CL", rev=[20]*2, cost=[1]*2, gp=[a[2], b[2]], qty=[1]*2)
                  for k, (a, b) in pairs.items()]
        result = weekly.summary(scope, days, total, {"M":total}, offers, pairs, dict.fromkeys(pairs, "M"),
                                [], {"M":100}, ["K49", "flat"])
        block = present(result.copy(), "full")["item_profiles"]
        self.assertEqual(block["count"], 51)
        self.assertEqual(block["count"], block["shown"] + block["remaining_count"])
        self.assertGreater(block["remaining_count"], 0)
        items = {p["key"]:p for p in block["profiles"]}
        self.assertTrue(items["K49"]["a01"])
        self.assertEqual(items["K49"]["delta_gp"], 2)
        self.assertEqual(items["K49"]["a01_share_pct"], 2)
        self.assertEqual(items["flat"]["reasons"], ["requested"])
        a = block["a01"]
        self.assertEqual((a["count"], a["both"], a["current_gp"]), (50, 50, -50))
        self.assertEqual(a["shown"], len(items)-1)
        self.assertEqual(a["remaining_count"], 50-a["shown"])
        self.assertTrue(set(a["next_keys"]).isdisjoint(items))
        following = present(result.copy(), "full", block["next_offset"])["item_profiles"]
        next_ids = {p["key"] for p in following["profiles"]}
        self.assertTrue(next_ids.isdisjoint(items))
        self.assertEqual(next_ids | items.keys(), pairs.keys())
        self.assertIsNone(following["next_offset"])
        self.assertEqual(following["a01"]["count"], 50)

    def test_percent_only_blocks_without_numeric_gap_and_validates_input_before_fetch(self):
        data = fixture()
        data["items"]["rows"][0][9] = 7654321
        r = self.run_case(data, REQUEST | dict(output_mode="percent_only"))
        self.assertEqual((r["status"], r["step"]), ("BLOCKED", "items"))
        self.assertIn("GP", r["reason"])
        self.assertNotIn("7654291", json.dumps(r))
        self.assertNotIn("item_profiles", r)
        for invalid in [dict(output_mode=x) for x in ("", None, True, "unknown")] + [
                dict(item_offset=x) for x in (-1, 10000, "0", True)] + [
                dict(inspect_items=x) for x in (["a"]*2, "same", [3], [" "], list("123456789"))]:
            self.assertEqual(self.run_case({}, REQUEST | invalid)["step"], "input")
            self.assertFalse(self.calls)
        seen = self.run_case(fixture(), REQUEST | dict(inspect_items=["other", "not_found"]))
        self.assertEqual(seen["item_profiles"]["missing"], ["not_found"])
        self.assertIn("requested", next(p for p in seen["item_profiles"]["profiles"] if p["key"] == "other")["reasons"])
        late = self.run_case(fixture(), REQUEST | dict(output_mode="percent_only", item_offset=4))
        self.assertEqual((late["status"], late["step"]), ("BLOCKED", "output"))
        self.assertNotIn("item_profiles", late)

    def test_presence_bridges_profit_growth_and_margin_without_netting_offers(self):
        result = self.run_case(fixture())
        self.assertEqual(self.calls, ["Q6a", "Q6b", "days", "items"])
        totals = result["totals"]
        self.assertEqual(totals["unit_revenue_growth_pct"], 34.06)
        self.assertEqual(totals["unit_gp_growth_pct"], -11.06)
        cohorts = result["offers"]["presence"]
        self.assertEqual(set(cohorts), {"only_base", "both", "only_current"})
        old, both, new = (cohorts[k] for k in ("only_base", "both", "only_current"))
        self.assertEqual([x["count"] for x in (old, both, new)], [1, 2, 1])
        self.assertEqual([x["delta_gp"] for x in (old, both, new)], [-80, -13, 120])
        self.assertEqual([x["gp_growth_contribution_pp"] for x in (old, both, new)], [-25.81, -4.19, 38.71])
        self.assertEqual([x["margin_contribution_pp"] for x in (old, both, new)], [-3.14, -10.02, .58])
        self.assertEqual(both["gp"], [230, 217])
        self.assertEqual(both["revenue"], [730, 1060])
        self.assertEqual(both["qty"], [8, 8])
        self.assertEqual((both["declines"], both["offsets"]), (20, 7))
        self.assertEqual(both["declines_share_pct"], 20)
        self.assertEqual(both["offsets_share_pct"], 5.51)
        self.assertEqual(both["unit_revenue"], [91.25, 132.5])
        self.assertEqual(both["unit_revenue_growth_pct"], 45.21)
        self.assertEqual(both["unit_gp_growth_pct"], -5.65)
        self.assertEqual(both["margin_pct"], [31.51, 20.47])
        self.assertEqual(both["margin_change_pp"], -11.04)
        self.assertEqual(old["gp"], [80, None])
        self.assertEqual(new["qty"], [None, 3])
        self.assertEqual(new["unit_gp"], [None, 40])
        for one in (old, new):
            for name in ("gp_growth_pct", "qty_growth_pct", "margin_change_pp", "unit_gp_growth_pct"):
                self.assertIsNone(one[name])

    def test_macro_profiles_use_local_totals_and_an_independent_cabinet_bridge(self):
        result = self.run_case(fixture())
        macro = result["macro"]
        profiles = {p["key"]: p for p in macro["profiles"]}
        self.assertEqual(set(profiles), {"A", "B", None})
        self.assertEqual(macro["profiles_checked"], 3)
        self.assertEqual(macro["profile_remainder"]["count"], 0)
        a = profiles["A"]
        self.assertEqual(a["margin_change_pp"], -15.58)
        self.assertEqual(a["margin_contribution_pp"], -12.23)
        self.assertEqual(a["gp_growth_contribution_pp"], -23.55)
        self.assertTrue(a["in_loss_selection"])
        self.assertEqual(a["gp_vs_macro_declines_pct"], -78.49)
        self.assertFalse(profiles["B"]["in_loss_selection"])
        self.assertEqual(profiles["B"]["gp_vs_macro_declines_pct"], 129.03)
        self.assertEqual(a["unit_gp"], [36.25, 31])
        self.assertEqual(a["unit_gp_growth_pct"], -14.48)
        self.assertEqual(a["unit_revenue_growth_pct"], 50)
        self.assertEqual((a["count"], a["declines"], a["offsets"]), (2, 80, 7))
        self.assertEqual(a["presence"]["both"]["gp_growth_contribution_pp"], 2.41)
        self.assertEqual(a["presence"]["only_current"]["count"], 0)
        self.assertEqual(a["presence"]["only_current"]["gp"], [None, None])
        self.assertEqual(profiles[None]["presence"]["both"]["gp"], [20, 0])
        self.assertIsNone(profiles["B"]["presence"]["only_current"]["gp_growth_contribution_pp"])
        self.assertEqual(profiles["B"]["gp_growth_contribution_pp"], 38.71)
        self.assertEqual(result["offers"]["margin_drag_leaders"][0]["key"], "same")
        self.assertEqual(result["details"][0]["offers"]["margin_drag_leaders"][0]["key"], "same")
        self.assertNotIn("rows", json.dumps(macro["profiles"]))

    def test_return_only_weeks_are_not_inferred_from_sign_or_quantity(self):
        zero = (0, 0, 0, 0)
        pairs = [((-10, 200, -3, -1), None), (None, (-8, 1, -2, 0)), (zero, zero)]
        cohorts = weekly.presence(pairs, [(-10, 200, -3, -1), (-8, 1, -2, 0)])
        self.assertEqual(cohorts["only_base"]["offsets"], 3)
        self.assertEqual(cohorts["only_current"]["declines"], 2)
        self.assertEqual(cohorts["both"]["gp"], [0, 0])
        for group in cohorts.values():
            self.assertEqual(group["count"], 1)
            self.assertIsNone(group["gp_growth_contribution_pp"])
            self.assertIsNone(group["margin_contribution_pp"])
            for name in ("unit_gp", "unit_revenue", "margin_pct"):
                self.assertEqual(group[name], [None, None])
        flat = weekly.presence([(zero, zero)], [zero, zero])
        self.assertIsNone(flat["both"]["declines_share_pct"])
        self.assertIsNone(flat["only_current"]["offsets_share_pct"])

    def test_presence_checks_each_week_and_does_not_accumulate_tolerance(self):
        x = (100, 40, 30, 2)
        for bad in ([(100, 40, 31, 2)]*2, [(100, 40, 29.99, 2), (100, 40, 30.01, 2)],
                    [x, (100, 40, 30, 2.001)], [x, None]):
            with self.assertRaises(weekly.Block):
                weekly.presence([(x, x)], bad)
        with self.assertRaises(weekly.Block):
            weekly.presence([(None, None)], [None, None])
        # A cent within the money tolerance can distort the growth bridge by 100 pp.
        with self.assertRaisesRegex(weekly.Block, "п.п."):
            weekly.presence([((100, 10, .01, 1), (100, 10, 1, 1))],
                            [(100, 10, .01, 1), (100, 10, 1.01, 1)])
        with self.assertRaisesRegex(weekly.Block, "маржу"):
            weekly.presence([((1, 0, 1, 1), (1, 0, 1, 1))],
                            [(1, 0, 1, 1), (1.01, 0, 1, 1)])
        # A recurring base margin must not turn a discrepancy of exactly 0.01 pp into a block.
        base = (503, 0, 100, 1)
        accepted = weekly.presence([(base, (100, 0, 10, 1))], [base, (100, 0, 10.01, 1)])
        self.assertEqual(accepted["both"]["margin_contribution_pp"], -9.88)

    def test_percent_sign_uses_actual_movement_even_when_displayed_delta_is_zero(self):
        for value, sign in ((1.004, 1), (.996, -1), (1, 0)):
            pair = [(10, 4, 1, 1), (10, 4, value, 1)]
            self.assertEqual(relative(weekly.economics(pair))["delta_gp_sign"], sign)

    def test_absent_current_macro_and_half_cent_do_not_create_false_rates_or_conflicting_totals(self):
        pair = [(100, 5, 2.675, 1), None]
        old = weekly.presence([pair], pair)["only_base"]
        self.assertIsNone(old["gp_growth_contribution_pp"])
        self.assertEqual(old["delta_gp"], -2.68)
        coverage = weekly.p1.coverage([dict(key="a", gp=[2.675, 0])], [2.675, 0])
        ranked = weekly.ranked({"a": pair}, coverage, pair)
        self.assertEqual(ranked["only_base"]["delta_gp"], old["delta_gp"])
        # Half-even rounding must be applied to 0.105, not a binary sum just above it.
        split = [((1, 0, .1, 1), None), ((1, 0, .005, 1), None)]
        old = weekly.presence(split, [(2, 0, .105, 2), None])["only_base"]
        self.assertEqual(old["gp"], [.105, None])
        self.assertEqual(old["delta_gp"], -.10)
        self.assertEqual(old["declines"], .10)
        # 14 versus 64 / 3: -34.375%, even though the base unit GP is recurring.
        t = weekly.totals([(100, 5, 64, 3), (30, 5, 14, 1)])
        self.assertEqual(t["unit_gp_growth_pct"], -34.38)

    def test_profile_selection_includes_growing_margin_drag_and_reconciles_the_tail(self):
        scope, days, _ = parameters(REQUEST)
        before = (100, 55, 40, 1)
        pairs = {f"M{i:02}": (before, (100, 55, 39, 1)) for i in range(15)}
        pairs["grow"] = (before, (100, 55, 90, 1))
        pairs["drag"] = (before, (1000, 55, 45, 1))  # GP rises but margin contribution is negative
        offers = [dict(key=k, sku=k, channel="CL", rev=[100, b[0]], cost=[55, 55], gp=[40, b[2]], qty=[1, 1])
                  for k, (_, b) in pairs.items()]
        total = [(1700, 935, 680, 17), (2600, 935, 720, 17)]
        def run(inspect):
            return weekly.summary(scope, days, total, pairs, offers, pairs, {k:k for k in pairs}, inspect,
                                  {k: b[2]-40 for k, (_, b) in pairs.items()})

        wanted = ["M12", "M13", "M14"]
        result = run(wanted)
        baseline = run([])
        self.assertEqual(result["totals"], baseline["totals"])
        self.assertEqual(result["offers"], baseline["offers"])
        # Without extra disclosures only the 12 selected declines and two gains have profiles.
        note = present(baseline, "full")["item_profiles"]["page_note"]
        self.assertIn("Проверено товаров: 17", note)
        self.assertIn("14 из 14", note)
        macro = result["macro"]
        profiles = {p["key"]:p for p in macro["profiles"]}
        self.assertTrue({"M00", "grow", "drag", *wanted} <= profiles.keys())
        self.assertEqual(macro["margin_drag_leaders"][0]["key"], "drag")
        self.assertEqual(profiles["drag"]["delta_gp"], 5)
        self.assertAlmostEqual(profiles["drag"]["margin_contribution_pp"], -13.65)
        self.assertEqual(macro["profiles_checked"], 17)
        self.assertEqual(macro["selected"], 12)
        other = macro["profile_remainder"]
        self.assertEqual(len(profiles), weekly.PROFILE_LIMIT)
        self.assertEqual(other["count"] + len(profiles), 17)
        self.assertTrue(set(other["next_keys"]).isdisjoint(profiles))
        self.assertGreater(other["selected"], 0)
        self.assertEqual(sum(p["in_loss_selection"] for p in profiles.values()) + other["selected"], 12)
        self.assertEqual(sum(p["delta_gp"] for p in profiles.values()) + other["delta_gp"], 40)
        for field, control in [("margin_contribution_pp", "margin_change_pp"),
                               ("gp_growth_contribution_pp", "gp_growth_pct")]:
            self.assertAlmostEqual(sum(p[field] for p in profiles.values()) + other[field],
                                   result["totals"][control], delta=.05)

    def test_fractional_losses_meet_coverage_before_and_after_rounding(self):
        for losses, selected, share in [((.799, .201), 2, 1), ((.016, .004), 1, .8)]:
            with self.subTest(losses=losses):
                rows = [dict(key=str(i), sku=str(i), channel="CL", rev=[1, 1], cost=[0, 0],
                             gp=[loss, 0]) for i, loss in enumerate(losses)]
                gp = [sum(losses), 0]
                result = weekly.p1.financial("CL", gp, rows)
                pairs = {r["key"]: [(1, 0, r["gp"][0], 1), (1, 0, 0, 1)] for r in rows}
                ranked = weekly.ranked(pairs, result["coverage"], [(2, 0, gp[0], 2), (2, 0, 0, 2)])
                self.assertEqual((ranked["selected"], ranked["share"]), (selected, share))
                result["coverage"]["share"] = .9
                with self.assertRaises(ValueError):
                    weekly.p1.checked_facts(gp, rows, result)

    def test_macro_declines_cannot_exceed_item_declines_before_rounding(self):
        scope, days, _ = parameters(REQUEST)
        macros, items, offers = {}, {}, []
        for key, sign in zip("ABCD", (-1, -1, 1, 1)):
            base = (200, 60, 100, 1)
            macros[key] = (base, (200, 60, 100 + sign*1.004, 1))
            items[key] = (base, (200, 60, 100 + sign*.996, 1))
            offers.append(dict(key=key, sku=key, channel="CL", rev=[200]*2, cost=[60]*2,
                               gp=[100, items[key][1][2]], qty=[1, 1]))
        with self.assertRaisesRegex(weekly.Block, "превышает"):
            weekly.summary(scope, days, [(800, 240, 400, 4)]*2, macros, offers, items,
                           {k:k for k in items}, [], {})

    def test_tail_keeps_gross_item_movements_even_when_a_macro_nets_to_zero(self):
        scope, days, _ = parameters(REQUEST)
        base = (200, 60, 100, 1)
        pairs = {str(i): (base, (200, 60, 99, 1)) for i in range(8)}
        macros = {**pairs, "Z": [(400, 120, 200, 2)]*2}
        pairs.update(Z1=(base, (200, 60, 0, 1)), Z2=(base, (200, 60, 200, 1)))
        offers = [dict(key=k, sku=k, channel="CL", rev=[200]*2, cost=[60]*2, gp=[100, b[2]], qty=[1, 1])
                  for k, (_, b) in pairs.items()]
        total = [(2000, 600, 1000, 10), (2000, 600, 992, 10)]
        for inspect in ([], ["Z"]):
            macro = weekly.summary(scope, days, total, macros, offers, pairs, {k:k[0] for k in pairs}, inspect, {})["macro"]
            rest = macro["profile_remainder"]
            for name, amount in (("declines", 108), ("offsets", 100)):
                self.assertEqual(sum(p[name] for p in macro["profiles"]) + rest[name], amount)
            self.assertEqual(rest["macro_declines"], 1 if inspect else 0)
            self.assertEqual(rest["macro_offsets"], 0)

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
            weekly.ranked(pairs, cov, [(8, 8, 8, 8), (8, 8, 7, 8)])
        offers = [dict(key=k, sku=k, channel="CL", rev=[2, 2], cost=[1, 1], gp=[a[2], b[2]])
                  for k, (a, b) in pairs.items()]
        with self.assertRaisesRegex(ValueError, "покрытие"):
            weekly.p1.financial("CL", [8, 7], offers)


if __name__ == "__main__":
    unittest.main()
