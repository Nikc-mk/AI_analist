"""Open-response benchmark: isolated model sessions over Python-prepared MCP observations."""
import argparse
import asyncio
import json
from pathlib import Path
import time

import blind_data
from bim_names import METRICS, field
import run

PROMPT = f"""
Ключи пар — технические ссылки. sku = {field('sku')}, cab = {field('cab')};
составной ключ предложения = {field('market')} / {field('scheme')} / {field('sku')}.
Имена мер BIM: {json.dumps(METRICS,ensure_ascii=False)}.
promo = {field('promo')}. Остальные показатели — расчёты стенда, не меры BIM.
""" + """
Разбери каждый независимый учебный портфель. Каждая пара = [01–07,08–14 июня] 2026 г.
all.gp — суммарная ВП в ₽; prior_year — аналогичные недели годом ранее. SKU и кабинеты —
детали, не прибавляй их к итогу. Цена и удельная себестоимость — на конец недели.
units до возвратов, ads отдельно от ВП, capital стоимость запасов. days — число загруженных дней.
Установи наиболее конкретный наблюдаемый механизм изменения, а не только величину.
Для сопоставимых недель delta=изменение all.gp, иначе null. insufficient=true, если данных
недостаточно отличить объяснения наблюдаемого отклонения; укажи недостающие данные в missing.
Для стабильного портфеля без отклонений insufficient=false.
Верни только JSON-массив, по объекту на каждый id. Диагноз и альтернативу формулируй свободно.
{"id":"...","delta":0,"problem":false,"insufficient":false,"diagnosis":"кратко","missing":"",
"basis":["точный ключ пары"],"alternative":"другое объяснение","metric":"другой точный ключ",
"expected":"up|down|flat","observed":"up|down|flat","action":"действие и контроль"}
basis: один-два ключа, обосновывающих вывод. Для иной гипотезы выбери отдельную измеримую
метрику, expected — какое направление ожидаешь при этой гипотезе, observed — что реально.
Если проверить нельзя, укажи metric, expected и observed равными null и объясни пробел.
problem — есть ли управленческая проблема (не техническая ошибка данных). Не придумывай значения.
"""


def packet(record):
    facts = blind_data.Facts()
    facts.raw, facts.refs = record["raw"],record["refs"]
    return {"id":record["id"],"pairs":facts.export()}


def save(path,report):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2))
    tmp.replace(path)


def execute(seed,model,batch,resume=None):
    skill = (run.ROOT/"blind_skill.md").read_text()
    if resume:
        path = resume.resolve()
        if path.parent!=run.PRIVATE or not path.name.startswith("blind-"):
            raise ValueError("Нужен исходный отчёт из bench/private")
        report = json.loads(path.read_text())
        if report["complete"] or report["model"]!=model or report.get("batch",5)!=batch:
            raise ValueError("Для продолжения нужны незавершённый отчёт, исходная модель и размер пакета")
        if report.get("instruction",skill+PROMPT)!=skill+PROMPT:
            raise ValueError("Инструкции изменились: требуется новый прогон")
        records = report["records"]
    else:
        records = asyncio.run(blind_data.prepare(seed))
        path = run.PRIVATE/f"blind-{seed}-{time.time_ns()}.json"
        report = dict(seed=seed,model=model,complete=False,records=records,metrics=[],answers={})
    path.parent.mkdir(exist_ok=True)
    report.update(instruction=skill+PROMPT,batch=batch)
    print(path,flush=True)
    try:
        for i in range(0,len(records),batch):
            payload = [packet(r) for r in records[i:i+batch]]
            prompt = skill+PROMPT+json.dumps(payload,separators=(",",":"),ensure_ascii=False)
            for role in ("analyst","critic"):
                done = [report["answers"].get(p["id"],{}).get(role) for p in payload]
                if all(done):
                    if role=="analyst":
                        prompt += "\nОтветы аналитика: "+json.dumps(done,ensure_ascii=False,separators=(",",":"))
                    continue
                instruction = ("Ты аналитик." if role=="analyst" else
                               "Ты критик. Самостоятельно проверь исходные пары и исправь ответы аналитика. "
                               "Верни полный массив того же формата.")
                result = run.ask("blind",instruction+prompt,model,report["metrics"],False)
                report["metrics"][-1].update(role=role,batch=i//batch)
                if sorted(a["id"] for a in result)!=sorted(a["id"] for a in payload):
                    raise ValueError("Нарушена идентичность портфелей")
                for a in result:
                    report["answers"].setdefault(a["id"],{})[role] = a
                save(path,report)
                prompt += "\nОтветы аналитика: "+json.dumps(result,ensure_ascii=False,separators=(",",":"))
        report["complete"] = True
    finally:
        save(path,report)
    print("Completed",path,flush=True)


if __name__=="__main__":
    cli = argparse.ArgumentParser()
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--seed",type=int)
    mode.add_argument("--resume",type=Path)
    cli.add_argument("--model",default=run.DEFAULT_MODEL)
    cli.add_argument("--batch",type=int,choices=range(1,6),default=5)
    args = cli.parse_args()
    execute(args.seed,args.model,args.batch,args.resume)
