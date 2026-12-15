"""Ground open answers in saved observations. No model calls, no canonical hypothesis list."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path

from blind import packet, save


GAPS = {
    "availability":"Не видны доступность и остатки в дни без продаж.",
    "unit_economics":"Не разделены цена и себестоимость на единицу.",
    "return_origin":"Не видны дата и исходная продажа для возвратов.",
    "attribution":"Не видны атрибуция рекламы и контрольный трафик.",
    "incomplete":"Несопоставимые периоды: не все дни загружены.",
}


def direction(pair):
    if not all(type(v) in (float,int,bool) and math.isfinite(v) for v in pair):
        return None
    a,b = pair
    return "up" if b>a else "down" if b<a else "flat"


def cite(record,key):
    """Resolve both values against immutable snapshots, not model-provided row indices."""
    cells = []
    for source,index,col in record["refs"][key]:
        data = record["raw"][source]
        cells.append(dict(tool=data["tool"],args=data["args"],row=index,column=col,
                          value=data["rows"][index][col]))
    return cells


def resolve(key,pairs):
    """Only allow exact keys, verified pair annotations and simple observed ratios."""
    if not isinstance(key,str):
        return None
    name,sep,annotation = key.partition("=")
    name = name.strip()
    if name not in pairs and name.count("/")==1:
        num,den = (part.strip() for part in name.split("/"))
        if num in pairs and den in pairs and num!=den:
            values = list(zip(pairs[num],pairs[den]))
            if all(type(a) in (int,float) and type(b) in (int,float) and b for a,b in values):
                name = num+"/"+den
                pairs[name] = [a/b for a,b in values]
    if name not in pairs:
        return None
    if sep:
        try:
            given = json.loads(annotation)
        except ValueError:
            return None
        if (given!=pairs[name] or any(isinstance(a,bool)!=isinstance(b,bool)
                                      for a,b in zip(given,pairs[name]))):
            return None
    return name


def provenance(record,name):
    return [cell for key in name.split("/") for cell in cite(record,key)]


def check(record,answer):
    pairs = packet(record)["pairs"]
    basis = answer.get("basis")
    if isinstance(basis,list):
        basis = [resolve(k,pairs) for k in basis]
    valid = (isinstance(basis,list) and 1<=len(basis)<=2
             and all(isinstance(k,str) and k in pairs for k in basis)
             and len(set(basis))==len(basis))
    sources = {k:provenance(record,k) for k in basis} if valid else {}
    metric = resolve(answer.get("metric"),pairs)
    expected,observed = answer.get("expected"),answer.get("observed")
    hypothesis = answer.get("alternative")
    if not isinstance(hypothesis,str) or not hypothesis.strip() or hypothesis==answer.get("diagnosis"):
        verdict = "no_hypothesis"
    elif answer.get("metric") is None and expected is None and observed is None:
        verdict = "unverified"
    elif not isinstance(metric,str) or metric not in pairs:
        verdict = "unknown_metric"
    elif metric in sources or metric=="all.gp":
        verdict = "circular"
    else:
        actual = direction(pairs[metric])
        sources[metric] = provenance(record,metric)
        if actual is None:
            verdict = "missing_data"
        elif observed!=actual:
            verdict = "false_observation"
        elif expected not in ("up","down","flat"):
            verdict = "no_prediction"
        else:
            verdict = "consistent" if expected==actual else "contradicted"
    # A missing hypothesis is not evidence against it. Logical relevance needs a reader.
    needs_gap = record["cause"] in GAPS
    abstained = answer.get("insufficient") is True
    missing = answer.get("missing")
    explained = isinstance(missing,str) and bool(missing.strip())
    delta = answer.get("delta")
    financial = ("delta" in answer and delta==record["delta"]
                 and (delta is None or type(delta) in (int,float)))
    return dict(problem_match=answer.get("problem") is record["problem"],
                delta_match=financial,insufficient_expected=needs_gap,abstained=abstained,
                gap_explained=abstained and explained,
                basis_resolved=valid,alternative_result=verdict,
                numeric_test_valid=verdict in ("consistent","contradicted"),
                sources=sources,delta_sources=cite(record,"all.gp"),
                expected_gap=GAPS.get(record["cause"]),semantic_review_required=True)


def score(report):
    if not report["complete"]:
        raise ValueError("Неполный прогон")
    summary = {}
    results = {}
    for role in ("analyst","critic"):
        grades = {}
        for r in report["records"]:
            key = r["id"]
            grades[key] = check(r,report["answers"][key][role])
        results[role] = grades
        gaps = [v for v in grades.values() if v["insufficient_expected"]]
        normal = [v for v in grades.values() if not v["insufficient_expected"]]
        summary[role] = dict(cases=len(grades),gaps=len(gaps),
                             gaps_flagged=sum(v["abstained"] for v in gaps),
                             gaps_explained=sum(v["gap_explained"] for v in gaps),
                             other_abstentions=sum(v["abstained"] for v in normal),
                             test_status=Counter(v["alternative_result"] for v in grades.values()))
        for metric in ("problem_match","delta_match","basis_resolved","numeric_test_valid"):
            summary[role][metric] = sum(v[metric] for v in grades.values())
    return dict(seed=report["seed"],model=report["model"],summary=summary,
                tokens=sum(m["tokens"] for m in report["metrics"]),
                seconds=round(sum(m["seconds"] for m in report["metrics"]),1),results=results)


def render(report,result):
    lines = [f"# Слепой экзамен, seed {report['seed']}", "01–07 → 08–14 июня 2026. Только синтетика."]
    for r in report["records"]:
        key = r["id"]
        lines += [f"## {key} · контроль: {r['cause']}",f"Эталон ΔВП: {r['delta']}"]
        for role in ("analyst","critic"):
            answer = report["answers"][key][role]
            grade = result["results"][role][key]
            lines += [f"### {role} · ΔВП {answer.get('delta')}",
                      str(answer.get("diagnosis")),f"Ограничение: {answer.get('missing')}",
                      f"Альтернатива: {answer.get('alternative')} · {grade['alternative_result']}",
                      f"Действие: {answer.get('action')}"]
            for name,cells in grade["sources"].items():
                links = []
                for cell in cells:
                    args = json.dumps(cell["args"],ensure_ascii=False,separators=(",",":"))
                    links.append(f"`{cell['tool']}{args}[{cell['row']}].{cell['column']}` = {cell['value']}")
                lines.append(f"- {name}: "+" → ".join(links[:2])+
                             (" / "+" → ".join(links[2:]) if len(links)>2 else ""))
    return "\n\n".join(lines)


if __name__=="__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("reports",type=Path,nargs="+")
    for path in cli.parse_args().reports:
        data = json.loads(path.read_text())
        result = score(data)
        save(path.with_suffix(".scored.json"),result)
        path.with_suffix(".md").write_text(render(data,result),encoding="utf-8")
        print(result["seed"],result["tokens"],result["seconds"],result["summary"])
