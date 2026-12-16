"""Financial and evidence boundaries of the hybrid synthetic lab."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import hybrid
import run
from hybrid import letter, manager_card, run_stage, screening, validate
from hybrid_data import calculate, dispatch, replay


class HybridTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.answer = dict(id="H01",problem=True,status="fact",source="initial",
                           finding="ВП снизилась",alternative="Неизвестны остатки",
                           action="Сверить доступность")
        self.case = dict(id="H01",label="Выгрузка",channel="CL",g=None,sku=0,refs=[0],slices={},choices=[],
                         hints={},finance=calculate([80,50],[7,7]),critic=self.answer)
        self.events = [dict(tool="masked_extract",channel="CL",args={"scale":6},rows=[dict(days=7,gp=x) for x in (80,50)])]
        self.task = dict(id="H01",owner="Категорийный менеджер",action="Сверить остатки",
                         follow_up="Завтра проверить доступность")

    def test_bridge_and_completeness(self):
        rows = [dict(units0=10,units1=7,margin0=30,dp=-5,dc=10,refunds=0)]
        self.assertEqual(calculate([300,105],[7,7],rows)["factors"],
                         dict(volume=-90,price=-35,cost=-70,returns=0))
        with self.assertRaises(ValueError):
            calculate([300,104],[7,7],rows)
        self.assertIsNone(calculate([300,104],[7,5],rows)["delta"])

    async def test_masked_source(self):
        call = AsyncMock()
        with self.assertRaises(ValueError):
            await dispatch(call,[],self.case,["inventory"])
        call.assert_not_awaited()
        await replay(self.case,self.events)
        self.case["finance"]["delta"] = -400
        with self.assertRaises(ValueError):
            await replay(self.case,self.events)

    def test_critic_contract(self):
        self.assertFalse(validate(self.case,self.answer))
        for change in (dict(status="accept"),dict(delta=20),dict(source="terms"),
                       dict(finding="Потери 900 ₽"),dict(problem="да")):
            self.assertTrue(validate(self.case,self.answer|change))

    def test_manager_contract(self):
        self.assertIn("-30 ₽",letter([self.case],[self.task]))
        for selection in ([self.task,self.task],[self.task|dict(id="H99")],
                          [self.task|dict(action="Получить 500 рублей")]):
            with self.assertRaises(ValueError):
                letter([self.case],selection)
        self.answer["source"] = "ads"
        with self.assertRaises(ValueError):
            letter([self.case],[self.task])

    def test_separate_letters(self):
        other = self.case|dict(id="H02",channel="ECOM",critic=self.answer|dict(id="H02"))
        decisions = [self.task,self.task|dict(id="H02")]
        cl,ecom = letter([self.case,other],decisions).split("\n---\n")
        self.assertIn("Тема: CL",cl)
        self.assertNotIn("H02",cl)
        self.assertIn("Тема: ECOM",ecom)
        self.assertNotIn("H01",ecom)
        for channel in (None,"OTHER"):
            with self.assertRaises(ValueError):
                letter([self.case,other|dict(channel=channel)],decisions)

    def test_manager_sees_plan_gap_despite_flat_week(self):
        case = self.case|dict(g=5,finance=calculate([400000,400000],[7,7]),hints=dict(gap_mtd=200000))
        card = manager_card(case)
        self.assertEqual(card["priority_metric"]["amount_rub"],200000)
        self.assertEqual(card["mtd"]["Прибыль валовая ВП, %"],0.8)
        text = letter([case],[self.task])
        self.assertIn("Отставание от плана ВП за 1–14 июня +200 000 ₽",text)
        self.assertIn("по всем кабинетам указанного ПЛАН кода",text)
        self.assertIn("план 1 000 000 ₽, факт 800 000 ₽",text)
        self.assertIn("выполнение 80,0%",text)
        case["hints"]["worst_offer_gp"] = -8000
        self.assertEqual(manager_card(case)["priority_metric"]["amount_rub"],-8000)
        case["hints"] = dict(capital0=10000,capital1=30000)
        self.assertIn("Рост стоимости свободного запаса +20 000 ₽",letter([case],[self.task]))
        self.assertNotIn("mtd",manager_card(case))

    def test_batch_identity(self):
        responses = iter([["H01","H01"],["H02","H01"]])
        def fake(role,prompt,model,metrics,enhanced):
            metrics.append({})
            return [dict(id=i,views=[]) for i in next(responses)]
        report = dict(metrics=[],model="mock")
        batch = [self.case|dict(id=i) for i in ("H01","H02")]
        with patch("run.ask",side_effect=fake):
            run_stage(report,batch,"request")
        self.assertEqual(report["metrics"][0]["invalid_ids"],["H01","H01"])
        self.assertEqual([c["request"]["id"] for c in batch],["H01","H02"])

    def test_retry_only_invalid_request(self):
        batch = [dict(id=i,choices=choices,label=i,finance={},hints={})
                 for i,choices in (("H01",["year"]),("H02",[]))]
        replies = [{"H01":{"id":"H01","views":["offers"]},"H02":{"id":"H02","views":[]}},
                   {"H01":{"id":"H01","views":["year"]}}]
        with patch("hybrid.ask",side_effect=replies) as ask_mock:
            run_stage({"metrics":[{}]},batch,"request")
        self.assertEqual(ask_mock.call_args.args[-1],["H01"])
        self.assertEqual(batch[0]["request"]["views"],["year"])

    async def test_invalid_critic_does_not_stop_batch_or_reach_manager(self):
        bad = self.answer.copy()
        del bad["finding"]
        second = self.answer|dict(id="H02")
        cases = []
        for i,answer in enumerate((self.answer,second)):
            c = self.case|dict(id=answer["id"],refs=[i],request=dict(id=answer["id"],views=[]),
                               analyst=answer,analyst_errors=[],critic=bad,critic_errors=["schema"])
            hybrid.resume_case(c)
            self.assertNotIn("critic",c)
            self.assertIn("analyst",c)
            cases.append(c)
        report = dict(events=self.events*2,cases=cases,metrics=[],model="mock",offline=False)
        prompts = []
        replies = iter([[bad,second], [bad], [bad], run.InvalidResponse(), [self.task|dict(id="H02")]])
        def fake(role,prompt,model,metrics,enhanced):
            metrics.append({})
            prompts.append(prompt)
            result = next(replies)
            if isinstance(result,Exception):
                raise result
            return result
        with patch("run.ask",side_effect=fake),patch("hybrid.save"):
            await hybrid.investigate(report,None,AsyncMock())
        self.assertEqual(cases[0]["blocked"],"critic")
        self.assertNotIn("H02",prompts[1])
        self.assertNotIn("H01",prompts[3])
        self.assertEqual(json.loads(prompts[3][len(hybrid.MANAGE):])[0]["id"],"H02")
        self.assertEqual(report["selection"][0]["id"],"H02")
        self.assertIn("BLOCK: critic",hybrid.review(report))
        score = hybrid.evaluate(cases,{}, {})
        self.assertEqual(score["critic"],dict(problem_matches=1,rejected=["H01"]))
        self.assertEqual(score["analyst"]["problem_matches"],2)
        del cases[1]["hold"]
        with self.assertRaises(ValueError):
            await hybrid.check_cases(report)

    def test_json_retry_and_provider_failure(self):
        report = dict(metrics=[],model="mock")
        case = self.case.copy()
        replies = [run.InvalidResponse(),[self.answer]]
        with patch("run.ask",side_effect=replies):
            run_stage(report,[case],"analyst")
        self.assertEqual(case["analyst"],self.answer)
        self.assertNotIn("blocked",case)
        with patch("run.ask",side_effect=RuntimeError("provider unavailable")) as ask:
            with self.assertRaisesRegex(RuntimeError,"provider unavailable"):
                run_stage(report,[self.case],"analyst")
        ask.assert_called_once()

    async def test_reject_empty_completed_report(self):
        report = dict(seed=42,complete=True,offline=True,cases=[],events=[],
                      score=dict(cases=25,checks=21,delta_matches=21))
        with self.assertRaisesRegex(ValueError,"H01"):
            await hybrid.audit(report)

    async def test_recompute_saved_score_from_independent_controls(self):
        cases = [dict(id=f"H{i:02}",g=i if i<=21 else None,finance=calculate([80,50],[7,7]))
                 for i in range(1,26)]
        keys = {str(i):dict(delta=-10) for i in range(1,22)}
        scales = {i:3 for i in range(1,22)}
        report = dict(seed=42,complete=True,offline=True,cases=cases,events=self.events,
                      score=dict(cases=25,checks=21,delta_matches=21))
        with patch("hybrid.scout",return_value=cases),patch("hybrid.exercise"):
            self.assertEqual(await hybrid.restore(report,None,keys,scales,self.events),report["score"])
            report["score"]["delta_matches"] = 25
            with self.assertRaisesRegex(ValueError,"оценка"):
                await hybrid.restore(report,None,keys,scales,self.events)
            report["score"]["delta_matches"] = 21
            keys["1"]["delta"] = -20
            with self.assertRaisesRegex(ValueError,"контрольной суммы"):
                await hybrid.restore(report,None,keys,scales,self.events)

    def test_comparable_year(self):
        case = self.case|dict(year_check=0,g=7)
        row = dict(days0=7,days1=7,gp0=160,delta=-60)
        events = [dict(tool="detail",args=dict(g=7,view="year"),rows=[row])]
        self.assertTrue(screening(case,events))
        row["days1"] = 5
        self.assertIsNone(screening(case,events))
        events[0]["args"]["g"] = 8
        with self.assertRaises(ValueError):
            screening(case,events)


if __name__=="__main__":
    unittest.main()
