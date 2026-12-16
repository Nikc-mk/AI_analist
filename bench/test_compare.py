"""Financial and independent evidence boundaries; simulated calls never count as a model exam."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import compare
import holdout
import investigation as ai
import proof
import run
from analytics import p1


class Finance(unittest.TestCase):
    def test_denominator_before_offsets(self):
        rows = [dict(key=k,gp=[200,200+delta]) for k,delta in zip("abcd",(-70,-15,-15,105))]
        result = p1.coverage(rows,[800,805])
        self.assertEqual((result["declines"],result["offsets"],result["remaining"]),(100,105,15))
        self.assertEqual(result["share"],.85)
        with self.assertRaises(ValueError):
            p1.coverage(rows[:2],[800,805])

    def test_price_and_plan_assumptions(self):
        p = p1.plan_bridge(6201000,22208880,12402000,22208880)
        self.assertEqual((p["turnover_gap"],p["margin_gap"]),(0,6201000))
        self.assertNotIn("margin_gap",p1.plan_bridge(200,100,0,0))
        self.assertIsNone(p1.plan_bridge(-200,100,0,0)["gp"]["completion"])
        s = p1.scenario(854,1708,640500,256200,1708000)
        self.assertEqual((s["required_units"],s["price_step"]),(4270,225))
        self.assertEqual((s["required_unit_gp"],s["required_price"]),(375,1375))
        self.assertEqual(s["sensitivity"][0],dict(demand_pct=80,gp=512400))
        self.assertIsNone(p1.scenario(10,20,100,-30)["required_units"])

    def test_multistage_and_channels(self):
        rows = [dict(sku=i,gp=[500,400],shows=[200,200],clicks=clicks,carts=carts,orders=[10,5])
                for i,(clicks,carts) in enumerate([([50,20],[30,10]),([50,50],[30,10]),([50,50],[30,30])])]
        self.assertEqual(set(p1.breakdown(rows)),{"clicks","carts","orders"})
        with self.assertRaisesRegex(ValueError,"канал"):
            p1.financial("CL",[1,0],[dict(channel="ЕКОМ")])

    def test_scheme_shortfall_survives_marketplace_overperformance(self):
        rows = [dict(key=s,channel="ЕКОМ",market="WB",scheme=s,sku=i,units=[1,1],refunds=[0,0],
                     price=[200,200],unit_cost=[100,100],rev=[200,200],cost=[100,100],gp=[100,100])
                for i,s in enumerate(("FBO","FBP"))]
        case = dict(id="ЕКОМ-test",label="WB P4",channel="ЕКОМ",days=[7,7],rows=rows,gp=[200,200],
                    plan=[390,800],plan_by_scheme={"FBO":[230,400],"FBP":[160,400]})
        c, = compare.prepare([case])
        self.assertEqual(c["detail"]["plan"]["gp"]["gap"],-10)
        self.assertEqual(c["detail"]["scheme_shortfalls"],{"FBO":30})
        self.assertEqual(c["detail"]["flags"],["A04"])
        self.assertEqual(c["priority"],["gap_mtd:FBO",30])
        self.assertEqual(c["python"]["cause"],"scheme_plan")
        self.assertEqual(c["python"]["claims"]["plan.FBO_gp"],"снижение")
        denial = proof.baseline(c["id"],"normal",c["views"])
        self.assertTrue(proof.check(c["id"],c["views"],denial))
        bad = c["python"]|dict(claims={"plan.gp":"рост","plan.FBP_gp":"рост"})
        self.assertTrue(proof.check(c["id"],c["views"],bad))
        answer = compare.solution([c],"P1",{})[c["id"]]
        self.assertIn("FBO: план 230 ₽, факт 200 ₽",compare.report_card(c,answer))
        self.assertIn("FBO 30 ₽",compare.plan_alert(c))
        for update in ({"plan":[400,800]},{"plan_by_scheme":{"FBO":[390,800]}},{"plan_by_scheme":None}):
            with self.assertRaises(ValueError):
                compare.prepare([case|update])

    def test_selected_offer_must_match_source_even_if_total_is_right(self):
        rows = [dict(channel="CL",sku=k,key=k,gp=[100,v],rev=[200,100+v],cost=[100,100])
                for k,v in (("a",30),("b",90),("c",120))]
        result = p1.financial("CL",[300,240],rows)
        result["coverage"]["positions"][0]["key"] = "b"
        with self.assertRaises(ValueError):
            p1.checked_facts([300,240],rows,result)

    def test_ledger_separate_from_keys(self):
        cases,gold = holdout.generate(218)
        self.assertGreaterEqual(len(cases),100)
        for c in compare.prepare(cases):
            self.assertEqual(c["detail"]["delta"],gold[c["id"]]["delta"])
            self.assertNotIn("problem",c["views"]["base"])


class Evidence(unittest.TestCase):
    def test_text_conflicts_and_unseen_sources(self):
        v = {"base":{"days":[7,7],"gp":[100,40],"units":[70,49]},
             "funnel":{"clicks":[330,330],"carts":[165,48]}}
        a = proof.baseline("CL-1","volume",v)
        self.assertTrue(proof.statements("CL-1",v,a))
        for ref,text in (("base.units","рост"),("funnel.clicks","снижение"),
                         ("inventory.transit","снижение"),("base.gp","снижение на 900 ₽")):
            bad = a | {"claims":a["claims"] | {ref:text}}
            with self.assertRaises(ValueError):
                proof.statements("CL-1",v,bad)
        self.assertTrue(proof.check("ЕКОМ-1",v,a))
        self.assertTrue(proof.check("CL-1",v,a | {"finding":"продажи выросли"}))

    def test_mask_and_plan_guard(self):
        v = {"base":{"days":[7,7],"gp":[50,50]},"plan":{"gp":[200,100]}}
        self.assertTrue(proof.check("CL-1",v,proof.baseline("CL-1","normal",v)))
        v = {"base":{"days":[7,7],"gp":[510000,0]}}
        a = proof.baseline("MASK-1","limited",v)
        self.assertEqual(proof.check(a["id"],v,a),[])
        self.assertTrue(proof.check(a["id"],v,a | {"status":"accept"}))

    def test_critic_measures_introduced_and_fixed_defects(self):
        ok = dict(answer=dict(problem=True,cause="cost"),errors=[])
        bad = dict(answer=dict(problem=True,cause="price"),errors=["ложное утверждение"])
        trace = {"x":dict(analyst=bad,critic=ok),"y":dict(analyst=ok,critic=bad),
                 "z":dict(analyst=ok)}
        score = compare.critic_score(trace,{i:ok["answer"] for i in trace})
        self.assertEqual(score["counts"],dict(reviewed=2,fixed_cases=1,damaged_cases=1,
                                              fixed_errors=2,introduced_errors=2))

    def test_silent_plan_drop_cannot_remove_financial_alert(self):
        cases,gold = holdout.generate(218)
        case = next(c for c in cases if gold[c["id"]]["cause"]=="plan" and gold[c["id"]]["delta"]==0)
        c, = compare.prepare([case])
        ref = c["id"]
        denial = proof.baseline(ref,"normal",c["views"])
        trace = {ref:dict(analyst=ai.result(c,c["views"],denial))}
        answer = compare.solution([c],"H1",trace)[ref]
        self.assertTrue(answer["eligible"])
        self.assertEqual(answer["origin"],"P1_fallback")
        self.assertIn("план − факт",compare.report_card(c,answer))

    def test_panel_scores_original_cards_and_rejects_rewrites(self):
        cases,gold = holdout.generate(99)
        cards = compare.prepare(cases[:3])
        result = compare.evaluate(cards,{c["id"]:gold[c["id"]] for c in cards},{})
        report = dict(result=result,cards=cards,blind_salt="private")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"review.json"
            compare.panel.export(report,path,compare.report_card)
            form = json.loads(path.read_text())
            self.assertNotIn("источник решения",path.read_text())
            self.assertNotIn('"gold"',path.read_text())
            for item in form["items"]:
                item.update(points=form["maxima"],critical=True)
            path.write_text(json.dumps(form))
            grades = compare.panel.evaluate(report,path,compare.report_card,gold)
            self.assertEqual(grades["P1"]["mean"],0)
            form["items"][0]["summary"] = "Изменено"
            path.write_text(json.dumps(form))
            with self.assertRaises(ValueError):
                compare.panel.evaluate(report,path,compare.report_card,gold)


class Flow(unittest.TestCase):
    def test_follow_up_depends_on_actual_first_observation(self):
        class Fake:
            def call(self,arm,role,pack,task):
                card, = pack
                assert "p1" not in card and "analysis" not in card
                if role=="request":
                    view = ("funnel" if "funnel" not in card["views"] else
                            "rating" if card["views"]["funnel"]["clicks"]==[50,25] else None)
                    return [dict(id=card["id"],view=view,question="Как изменился рейтинг?")]
                return [proof.baseline(card["id"],"rating_drop",card["views"])]
        card = dict(id="CL-X",label="X",channel="CL",views=dict(base=dict(days=[7,7],gp=[10,5]),
                    funnel={"clicks":[50,25]},rating={"rating":[4.8,3.6]}))
        r = ai.investigate([card],"A1",Fake(),"off")["CL-X"]
        self.assertEqual([x["view"] for x in r["turns"]],["funnel","rating"])
        self.assertFalse(r["analyst"]["errors"])
        self.assertNotIn("critic",r)

    def test_split_timeout_and_skip_successful_ids(self):
        seen = []
        class Fake:
            def call(self,arm,role,pack,task):
                seen.append([r["id"] for r in pack])
                if len(pack)>2:
                    return "truncated"
                return [r for r in pack if r["id"]!="a"]
        r = ai.ask_batch(Fake(),"H1","analyst",[{"id":i} for i in "abcd"],"",lambda x,y:None)
        self.assertIn("failed",r["a"])
        self.assertEqual(seen,[list("abcd"),list("ab"),["a"],list("cd")])

    def test_blind_calls_resume_and_verify_without_provider(self):
        def fake(role,prompt,model,metrics,enhanced):
            self.assertEqual(model,ai.MODEL)
            self.assertNotIn('"expected"',prompt)
            self.assertNotIn('"gold"',prompt)
            rows = json.loads(prompt.splitlines()[-1])
            self.assertEqual(len({r["id"].split("-")[0] for r in rows}),1)
            metrics.append({"tokens":100})
            replies = []
            for r in rows:
                i = r["id"]
                if "options" in r:
                    replies.append(dict(id=i,action=next(iter(r["options"]))))
                elif "available" in r:
                    replies.append(dict(id=i,view=None,question="Достаточно?"))
                elif "p1" in r:
                    replies.append(r["p1"])
                elif "analyst" in r:
                    replies.append(r["analyst"])
                else:
                    cause = "normal" if "gp" in r["views"]["base"] else "incomplete"
                    replies.append(proof.baseline(i,cause,r["views"]))
            return replies
        with tempfile.TemporaryDirectory() as tmp, patch.object(run,"PRIVATE",Path(tmp)), \
                patch("builtins.print"),patch("sys.stderr"):
            with patch.object(run,"ask",side_effect=[RuntimeError("Response still truncated after two output token limit continuations"),
                                                     RuntimeError("offline")]):
                with self.assertRaises(SystemExit):
                    compare.main(["--suite","closed","--variant","all","--model",ai.MODEL])
            path, = Path(tmp).glob("compare-*.json")
            with patch.object(run,"ask",side_effect=AssertionError("budget exhausted")):
                with self.assertRaises(SystemExit):
                    compare.main(["--resume",str(path),"--max-calls","2","--model",ai.MODEL])
            with patch.object(run,"ask",side_effect=fake):
                compare.main(["--resume",str(path),"--model",ai.MODEL])
            with patch.object(run,"ask",side_effect=AssertionError("verify must be offline")):
                compare.main(["--verify",str(path)])
                report = json.loads(path.read_text())
                self.assertEqual(set(report["result"]["arms"]),{"P1","A1","A2","H1","H2"})
                self.assertTrue(0<report["result"]["critic"]["counts"]["reviewed"]<len(report["cards"]))
                self.assertEqual(report["calls"][0]["answer"],"truncated")
                path.with_suffix(".md").write_text("Самовольное изменение суммы")
                with self.assertRaises(SystemExit):
                    compare.main(["--verify",str(path)])
                compare.main(["--verify",str(path),"--render"])
                report["cards"].pop()
                path.write_text(json.dumps(report))
                with self.assertRaises(SystemExit):
                    compare.main(["--verify",str(path)])


if __name__=="__main__":
    unittest.main()
