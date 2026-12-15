"""Adversarial grading checks against the generated lab; no provider required."""
import json
from pathlib import Path
import tempfile
import unittest

import exam
import rubric


class ExamTests(unittest.TestCase):
    def setUp(self):
        _,answers = exam.keys()
        g = next(int(i) for i,a in answers.items() if a["cause"]=="multiple")
        self.gold = exam.gold_for(g,answers)
        self.trace = [dict(args=dict(g=g,view="summary"),status="completed")]
        self.answer = dict(g=g,cause="multiple",sku=g*10,problem=True,delta=-13650,
                           factors=dict(volume=-6300,price=-2450,cost=-4900,returns=0),
                           proof=["summary",0,1,"unit_cost",800],test=["summary",0,1,"refunds",0],
                           alternative="returns",action_code="margin_audit",owner="Категорийный менеджер",
                           evidence="Снизились продажи и цена, себестоимость выросла. Возвратов нет.",
                           action="Сверить закупочные цены и скидки",follow_up="На следующей неделе сверить ВП")

    def grade(self):
        return rubric.grade(self.answer,self.gold,self.trace)

    def test_correct_total_hides_wrong_factors(self):
        self.assertEqual(self.grade()["auto"],90)
        self.answer["factors"].update(price=-4900,cost=-2450)
        result = self.grade()
        self.assertEqual(set(result["critical"]),{"factor:price","factor:cost"})
        self.assertFalse(result["complete"])

    def test_nested_totals_and_other_observed_fields(self):
        totals = self.answer["factors"]
        self.answer.update(factors=dict(total=totals,offers={"a":totals.copy()}),
                           proof=["summary",0,1,"price",950],alternative="stock",
                           test=["summary",0,1,"empty_days",0])
        self.assertEqual(self.grade()["auto"],90)
        self.answer["factors"]["offers"]["a"]["price"] = 0
        self.assertIn("offer_totals",self.grade()["critical"])
        self.answer["test"][1] = self.gold["sku"]
        self.assertIn("test:unobserved",self.grade()["flags"])

    def test_fabricated_or_unobserved(self):
        self.answer["proof"][-1] = 900
        self.assertIn("proof",self.grade()["critical"])
        self.answer["proof"][-1] = 800
        self.trace[0]["status"] = "error"
        result = self.grade()
        self.assertEqual(result["points"]["evidence"],0)
        self.assertEqual(result["points"]["alternative"],0)
        self.assertFalse(result["complete"])

    def test_incomplete(self):
        _,answers = exam.keys()
        g = next(int(i) for i,a in answers.items() if a["cause"]=="incomplete")
        self.gold = exam.gold_for(g,answers)
        self.answer["delta"] = 0
        self.assertIn("delta",self.grade()["critical"])
        self.assertIn("incomplete_period",self.grade()["critical"])

    def test_manual_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"trial.json"
            g = self.gold["g"]
            result = dict(answer=self.answer,grade=self.grade())
            exam.dump(path,dict(cases=[dict(g=g,analyst=result,critic=result)],metrics=[]))
            form = {f"{g}:{role}":dict(hash=exam.digest(self.answer),recommendation=5,report=5,
                                       unsupported_claim=role=="analyst",comment="Проверено")
                    for role in ("analyst","critic")}
            exam.dump(path.with_suffix(".review.json"),form)
            exam.review(path)
            summary = json.loads(path.with_suffix(".graded.json").read_text())["summary"]
            self.assertEqual(summary["analyst"]["accepted"],0)
            self.assertEqual(summary["critic"]["accepted"],1)
            form[f"{g}:critic"]["hash"] = "changed"
            exam.dump(path.with_suffix(".review.json"),form)
            with self.assertRaises(ValueError):
                exam.review(path)


if __name__=="__main__":
    unittest.main()
