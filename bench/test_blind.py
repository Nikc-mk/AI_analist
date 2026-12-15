"""Contract checks for blind grading. No connection or model needed."""
import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile
import json

from blind import packet,execute,save
from blind_score import check


class BlindChecks(unittest.TestCase):
    def setUp(self):
        self.record = {
            "id":"C05","cause":"availability","problem":True,"delta":-30,
            "raw":{"summary":{"tool":"detail","args":{"g":8,"view":"summary"},
                              "rows":[dict(gp0=30,gp1=0,units0=1,units1=0,
                                           shows0=80,shows1=80,stock0=0,stock1=None)]}},
            "refs":{"all."+key:[["summary",0,key+"0"],["summary",0,key+"1"]]
                    for key in ("gp","units","shows","stock")},
        }
        self.answer = dict(problem=True,delta=-30,insufficient=True,missing="снимки остатков",
                           diagnosis="Падение продаж",basis=["all.units"],
                           alternative="Упал трафик",metric="all.shows",expected="down",observed="flat")

    def test_isolation_and_citations(self):
        visible = packet(self.record)
        self.assertEqual(set(visible),{"id","pairs"})
        self.assertEqual(visible["pairs"]["all.stock"],[0,None])
        grade = check(self.record,self.answer)
        self.assertEqual(grade["alternative_result"],"contradicted")
        self.assertTrue(grade["gap_explained"])
        self.assertEqual(grade["sources"]["all.units"][1],
                         dict(tool="detail",args={"g":8,"view":"summary"},row=0,column="units1",value=0))

    def test_alternative_is_not_a_fixed_code(self):
        self.answer.update(alternative="Ухудшение конверсии при прежнем трафике",expected="flat")
        self.assertEqual(check(self.record,self.answer)["alternative_result"],"consistent")
        self.answer.update(observed="down")
        self.assertEqual(check(self.record,self.answer)["alternative_result"],"false_observation")

    def test_invalid_claims(self):
        for metric,verdict in [("all.stock","missing_data"),("all.units","circular"),
                               ("all.gp","circular"),("not_real","unknown_metric")]:
            self.answer["metric"] = metric
            self.assertEqual(check(self.record,self.answer)["alternative_result"],verdict)
        self.answer.update(basis=["invented"],delta=0)
        grade = check(self.record,self.answer)
        self.assertFalse(grade["basis_resolved"])
        self.assertFalse(grade["delta_match"])

    def test_missing_is_not_zero(self):
        self.record.update(cause="incomplete",delta=None)
        self.answer.update(delta=0,metric=None,expected=None,observed=None)
        grade = check(self.record,self.answer)
        self.assertFalse(grade["delta_match"])
        self.assertEqual(grade["alternative_result"],"unverified")
        self.answer.update(delta=None)
        self.assertTrue(check(self.record,self.answer)["delta_match"])

    def test_strict_annotation_and_ratio(self):
        self.answer.update(basis=["all.units=[1,0]"],metric="all.units/all.shows",observed="down")
        result = check(self.record,self.answer)
        self.assertTrue(result["basis_resolved"])
        self.assertEqual(len(result["sources"]["all.units/all.shows"]),4)
        self.assertEqual(result["alternative_result"],"consistent")
        self.answer.update(basis=["all.units=[1,1]"],metric="all.shows/all.units")
        result = check(self.record,self.answer)
        self.assertFalse(result["basis_resolved"])
        self.assertFalse(result["numeric_test_valid"])

    def test_resume_only_missing_critic(self):
        with tempfile.TemporaryDirectory() as tmp, patch("run.PRIVATE",Path(tmp)),patch("run.ask") as ask:
            path = Path(tmp)/"blind-check.json"
            save(path,dict(model="mock",seed=42,complete=False,records=[self.record],metrics=[],
                           answers={"C05":{"analyst":dict(self.answer,id="C05")}}))
            def reply(role,prompt,model,metrics,enhanced):
                self.assertIn("Ответы аналитика",prompt)
                self.assertNotIn("availability",prompt)
                self.assertNotIn("original_sale",prompt)
                metrics.append({})
                return [dict(self.answer,id="C05")]
            ask.side_effect = reply
            execute(None,"mock",5,path)
            self.assertEqual(ask.call_count,1)
            self.assertTrue(json.loads(path.read_text())["complete"])


if __name__=="__main__":
    unittest.main()
