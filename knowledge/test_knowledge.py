"""Contracts for the knowledge shared by the reader and the CLI."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from knowledge import ROOT, index, load, select
from knowledge.catalog import catalog


class Coverage(unittest.TestCase):
    def test_unknown_business_meaning_is_not_a_required_field(self):
        cards = load()
        self.assertEqual(cards["DAX-001"].status, "detected")
        self.assertEqual(cards["TMZ-01"].status, "confirmed")

    def test_non_fbo_must_get_the_coverage_warning(self):
        cards = load()
        for channel, market, scheme in [("CL", "WB", "DBS"), ("ЕКОМ", "YD", "FBS"),
                                        ("ЕКОМ", "OZON", "FBP")]:
            ids = [c.id for c in select(cards, channel, market, ["inventory"], scheme)]
            self.assertIn("TMZ-01", ids)
            self.assertNotIn("FBO-01", ids)
        for scheme in ("", "FBO"):
            ids = [c.id for c in select(cards, "ЕКОМ", "OZON", ["inventory"], scheme)]
            self.assertTrue({"TMZ-01", "FBO-01"} <= set(ids))

    def test_sales_scope_and_followup(self):
        cards = load()
        for topic in ("sales", "funnel", "advertising"):
            for channel, market in (("CL", "YD"), ("ЕКОМ", "YD"), ("ЕКОМ", "OZON")):
                ids = {c.id for c in select(cards, channel, market, [topic], "FBS")}
                self.assertEqual("ECOM-YD-001" in ids, (channel, market) == ("ЕКОМ", "YD"))
        for channel, market in [("CL", "WB"), ("ЕКОМ", "YD")]:
            ids = [c.id for c in select(cards, channel, market, ["advertising"])]
            self.assertNotIn("CL-YD-001", ids)
        ids = [c.id for c in select(cards, "CL", "YD", ["buyout", "advertising"], "DBS")]
        self.assertEqual(ids.count("CL-YD-001"), 1)
        self.assertNotIn("DAX-001", ids)
        ids = [c.id for c in select(cards, "CL", "YD", ["funnel"], "FBS")]
        self.assertIn("DAX-001", ids)
        self.assertIn("CL-YD-001", ids)

    def test_weekly_restriction_is_visible_when_asking_about_buyout_directly(self):
        cards = load()
        for channel, market in (("CL", "YD"), ("ЕКОМ", "WB"), ("ЕКОМ", "OZON")):
            for topics in (["buyout"], ["funnel"], ["sales", "funnel"]):
                selected = select(cards, channel, market, topics)
                self.assertIn(cards["WEEK-01"], selected)
                self.assertIn(cards["FUN-01"], selected)

    def test_api_history_applies_to_sales_and_metrics_using_actual_sales(self):
        cards = load()
        for channel, market, scheme in [("CL", "YD", "DBS"), ("ЕКОМ", "WB", "FBO"),
                                        ("ЕКОМ", "OZON", "FBS")]:
            for topic in ("sales", "profit", "planning", "buyout", "advertising"):
                selected = select(cards, channel, market, [topic], scheme)
                self.assertIn("SALES-01", {c.id for c in selected if c.status == "confirmed"})
        self.assertNotIn("SALES-01", {c.id for c in select(cards, "ЕКОМ", "WB", ["inventory"])})

    def test_no_silent_fallback(self):
        cards = load()
        for channel, market, topic, scheme in [("CL", "YD", "sales", "FBO"),
                                              ("ECOM", "OZON", "sales", ""),
                                              ("CL", "WB", "inventorry", "")]:
            with self.assertRaises(ValueError):
                select(cards, channel, market, [topic], scheme)

    def test_inactive_cards_are_absent_from_both_interfaces(self):
        cards = load()
        for key, status in [("CL-YD-001", "obsolete"), ("ADS-01", "hypothesis")]:
            cards[key] = replace(cards[key], status=status)
        selected = select(cards, "CL", "YD", ["advertising"])
        self.assertIn("MP-01", {c.id for c in selected})
        for key in ("CL-YD-001", "ADS-01"):
            self.assertNotIn(key, {c.id for c in selected})
            self.assertNotIn(key, index(cards))

    def test_bad_metadata_cannot_broaden_scope(self):
        text = (ROOT/"cards/CL-YD-001.md").read_text()
        with TemporaryDirectory() as folder:
            path = Path(folder)/"CL-YD-001.md"
            for invalid in ['chanel = "CL"', 'channel = ""', 'channel = "ECOM"']:
                path.write_text(text.replace('channel = "CL"', invalid))
                with self.assertRaises(ValueError, msg=invalid):
                    load(path.parent)

    def test_browser_index_matches_cards(self):
        self.assertEqual((ROOT/"INDEX.md").read_text(), index(load()))

    def test_only_explicit_owner_definitions_are_indexed(self):
        cards = load()
        self.assertTrue({"Прибыль валовая факт API, руб", "Оборот факт API, руб",
                         "Себестоимость факт API, руб"} <= set(cards["GP-01"].defines))
        for channel, market, scheme in [("CL", "YD", "DBS"), ("ЕКОМ", "WB", "FBO")]:
            for topic in ("sales", "profit", "planning"):
                self.assertIn(cards["GP-01"], select(cards, channel, market, [topic], scheme))
        self.assertFalse(cards["DAX-001"].defines)
        self.assertFalse(cards["ADS-01"].defines)


class TechnicalCatalog(unittest.TestCase):
    def test_redacted_source_and_comments_do_not_become_dependencies(self):
        text = '''{"model":{"dataSources": [REDACTED],
        "tables": [{"name": "T", "measures": [
          {"name": "A", "expression": "1"},
          {"name": "B", "expression": "2 // [A]"},
          {"name": "C", "expression": "/* [B] */ [A]"}
        ]}]}}'''
        rows = catalog(load(), text)["measures"]
        self.assertEqual(rows["B"]["references"], [])
        self.assertEqual(rows["C"]["references"], ["A"])

    def test_projection_and_version_comparison(self):
        gp = "Прибыль валовая факт API, руб"

        def model(base, extra):
            return json.dumps({"model": {
                "dataSources": [{"name": "PRIVATE"}],
                "tables": [{"name": "Меры", "partitions": [{"source": "PRIVATE"}], "measures": [
                    {"name": gp, "expression": "[Источник] + 1", "description": "PRIVATE"},
                    {"name": extra, "expression": "42"},
                ]}, {"name": "Помощники", "measures": [
                    {"name": "Источник", "expression": [base, "// PRIVATE"], "isHidden": True}
                ]}],
            }}, ensure_ascii=False)

        result = catalog(load(), model("3", "Новая"), model("1", "Прежняя"))
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(result["added"], ["Новая"])
        self.assertEqual(result["removed"], ["Прежняя"])
        self.assertEqual(result["changed"], ["Источник"])
        self.assertTrue(result["measures"]["Источник"]["hidden"])
        self.assertEqual(result["measures"]["Новая"]["definitions"], [])
        self.assertIn("GP-01", result["review"])
        self.assertIn("Оборот план, руб", result["missing_in_model"])
