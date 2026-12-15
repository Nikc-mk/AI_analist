"""Financial and evidence boundaries of the hybrid synthetic lab."""
import unittest
from unittest.mock import AsyncMock, patch

from hybrid import ask, letter, plan_slices, screening, validate
from hybrid_data import calculate, dispatch, replay


class HybridTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.answer = dict(id="H01",problem=True,status="fact",source="initial",
                           finding="ВП снизилась",alternative="Неизвестны остатки",
                           action="Сверить доступность")
        self.case = dict(id="H01",label="Выгрузка",g=None,sku=0,refs=[0],slices={},choices=[],
                         hints={},finance=calculate([80,50],[7,7]),critic=self.answer)
        self.events = [dict(tool="masked_extract",rows=[dict(days=7,gp=x) for x in (80,50)])]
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

    def test_batch_identity(self):
        responses = iter([["H01","H01"],["H02","H01"]])
        def fake(role,prompt,model,metrics,enhanced):
            metrics.append({})
            return [dict(id=i) for i in next(responses)]
        report = dict(metrics=[],model="mock")
        with patch("run.ask",side_effect=fake):
            result = ask(report,"request","",["H01","H02"])
        self.assertEqual(report["metrics"][0]["invalid_ids"],["H01","H01"])
        self.assertEqual(result["H02"]["id"],"H02")

    def test_retry_only_invalid_request(self):
        batch = [dict(id=i,choices=choices,label=i,finance={},hints={})
                 for i,choices in (("H01",["year"]),("H02",[]))]
        replies = [{"H01":{"views":["offers"]},"H02":{"views":[]}},{"H01":{"views":["year"]}}]
        with patch("hybrid.ask",side_effect=replies) as ask_mock:
            plan_slices({"metrics":[{}]},batch)
        self.assertEqual(ask_mock.call_args.args[-1],["H01"])
        self.assertEqual(batch[0]["request"]["views"],["year"])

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
