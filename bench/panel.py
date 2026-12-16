"""Blind, deduplicated action review. Only the examiner keeps the run and its mapping."""
from collections import defaultdict
import json
from statistics import mean, pstdev

from investigation import digest
import proof


RUBRIC = {"localization":10,"alternatives":10,"action":15,"presentation":5}


def samples(report,render_card):
    seen = {}
    mapping = defaultdict(list)
    for arm,data in report["result"]["arms"].items():
        for card in report["cards"]:
            ref = card["id"]
            a = data["answers"][ref]
            decision = a["decision"]
            if not card["channel"] or not decision:
                continue
            action = proof.ACTIONS[a.get("management_action",decision["action"])][1]
            text = (render_card(card,a,anonymous=True) if a["eligible"] else
                    proof.RULES[decision["cause"]][0]+". "+action)
            sample = dict(scope=card["label"],observations=card["views"],summary=text,
                          experiment=a["draft"] or action)
            # Hide the arm and ordering. One rating per unique response to a given case.
            key = digest([report["blind_salt"],ref,sample])
            seen[key] = sample
            mapping[key].append((arm,ref))
    return [dict(id=k,**seen[k]) for k in sorted(seen)],mapping


def export(report,path,render_card):
    items,_ = samples(report,render_card)
    form = dict(maxima=RUBRIC,items=[item | {"points":dict.fromkeys(RUBRIC),"critical":None}
                                    for item in items])
    with path.open("x",encoding="utf-8") as f:
        json.dump(form,f,indent=2,ensure_ascii=False)


def evaluate(report,path,render_card,gold):
    """Score the delivered system, including fallbacks. No synthetic expert grades."""
    items,mapping = samples(report,render_card)
    form = json.loads(path.read_text(encoding="utf-8"))
    if form["maxima"]!=RUBRIC or len(form["items"])!=len(items):
        raise ValueError("Неполный комплект рецензий")
    points = {}
    for expected,row in zip(items,sorted(form["items"],key=lambda r:r["id"]),strict=True):
        marks,critical = row.pop("points"),row.pop("critical")
        if expected!=row or type(critical) is not bool or marks.keys()!=RUBRIC.keys() or any(
                type(v) is not int or not 0<=v<=RUBRIC[k] for k,v in marks.items()):
            raise ValueError("Изменено задание или не заполнена шкала: "+expected["id"])
        for key in mapping[row["id"]]:
            points[key] = (sum(marks.values()),marks["action"],critical)
    scores = {}
    for arm,data in report["result"]["arms"].items():
        totals,actions = [],[]
        failures = rejected = 0
        for card in report["cards"]:
            if not card["channel"]:
                continue
            i = card["id"]
            a = data["answers"][i]["decision"]
            if not a:
                totals.append(0)
                rejected += 1
                continue
            expert,action,critical = points[arm,i]
            actions.append(action)
            failures += critical
            # Shared calculator (10) and validated proof (10) for admitted cards.
            machine = 20 + 10*(a["problem"]==gold[i]["problem"]) + 20*(a["cause"]==gold[i]["cause"])
            machine += 10*((a["status"]=="block") == (gold[i]["delta"] is None))
            totals.append(0 if critical else machine+expert)
        scores[arm] = dict(n=len(totals),mean=round(mean(totals),2),sd=round(pstdev(totals),2),
                           action_mean=round(mean(actions),2) if actions else None,
                           reviewed=len(actions),critical=failures,rejected=rejected)
    return scores
