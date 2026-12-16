"""Compare synthetic views to local BIM metadata. Never read or print connection settings."""
import json
from pathlib import Path

import duckdb
from measures import GROUPS, PLAN
from bim_names import COMBINATIONS, DIMENSIONS, FIELDS, METRICS, field

ROOT = Path(__file__).resolve().parent


def quote(name):
    return '"' + name.replace('"','""') + '"'


def check(db, model):
    columns = {t["name"]:{c["name"] for c in t.get("columns",[])} for t in model["tables"]}
    measures = {m["name"] for t in model["tables"] for m in t.get("measures",[])}
    implemented = set(PLAN).union(*GROUPS.values())
    model_measures = {m["name"] for t in model["tables"] if t["name"]=="Меры" for m in t["measures"]}
    unknown = (implemented | set(METRICS.values()))-model_measures
    if unknown:
        raise ValueError(f"Меры вне таблицы Меры: {unknown}")
    for table,column in FIELDS.values():
        if column not in columns.get(table,set()):
            raise ValueError(f"Срез вне BIM: '{table}'[{column}]")
    total = 0
    for table in columns.keys()-{"Меры"}:
        fields = {r[0] for r in db.execute(f"DESCRIBE {quote(table)}").fetchall()}
        if fields-columns[table]:
            raise ValueError(f"{table}: нет в BIM {fields-columns[table]}")
        required = {col for k,(t,col) in FIELDS.items() if t==table and field(k) in DIMENSIONS}
        if required-fields:
            raise ValueError(f"Обнови стенд: {table} не содержит {required-fields}")
        total += len(fields)
    dimensions = set()
    for link in model["relationships"]:
        fact, fk, dim, pk = [quote(link[k]) for k in ("fromTable","fromColumn","toTable","toColumn")]
        if (dim,pk) not in dimensions:
            if db.execute(f"SELECT count(*)!=count(DISTINCT {pk}) FROM {dim}").fetchone()[0]:
                raise ValueError(f"Неуникальный или пустой ключ: {dim}.{pk}")
            dimensions.add((dim,pk))
        missing = db.execute(f"""SELECT {fk} FROM {fact} EXCEPT SELECT {pk} FROM {dim} LIMIT 1""").fetchone()
        if missing:
            raise ValueError(f"Нет соответствия {fact}.{fk} → {dim}.{pk}")
    print(f"Таблиц/представлений: {len(columns)-1}, столбцов: {total}, "
          f"связей: {len(model['relationships'])}, имён мер: {len(implemented)}/{len(measures)}")


def reconcile(db):
    observed = set(db.execute("""SELECT DISTINCT channel,market,scheme
        FROM segments WHERE channel!='OTHER'""").fetchall())
    if observed!=set(COMBINATIONS) or db.execute("""SELECT count(*) FROM sales JOIN segments USING(g)
            WHERE fulfillment IS DISTINCT FROM scheme""").fetchone()[0]:
        raise ValueError("Схемы продаж и планов не соответствуют матрице")
    if not set(db.execute("SELECT DISTINCT channel,market,scheme FROM experiments").fetchall())<=observed:
        raise ValueError("Недопустимое сочетание в сложном портфеле")
    # Full history, including signed returns. Never join two facts before aggregation.
    mismatch = db.execute("""
        WITH ledger AS (
            SELECT posting_date,mp_acc_key,item_no,sum(sales_qty) qty,sum(sales_amount) rev,
                   sum(cost_amount) cogs,sum(profit_amount) gp
            FROM "Продажи" WHERE order_type='Учтенный' GROUP BY ALL
        )
        SELECT count(*) FROM ledger FULL JOIN "Продажи учтенные" USING(posting_date,mp_acc_key,item_no)
        WHERE qty IS DISTINCT FROM sales_qty OR rev IS DISTINCT FROM sales_amount
           OR cogs IS DISTINCT FROM cost_amount OR gp IS DISTINCT FROM profit_amount OR gp!=rev-cogs
    """).fetchone()[0]
    if mismatch:
        raise ValueError(f"Расхождения по дню, кабинету и товару: {mismatch}")
    if db.execute("""SELECT count(*) FROM "Воронка общая МП"
        WHERE NOT (shows>=clicks AND clicks>=carts AND carts>=order_qty
        AND order_qty=delivered_qty+cancelation_qty AND delivered_qty>=0)""").fetchone()[0]:
        raise ValueError("Нарушена учебная последовательность воронки")
    # Check the public BIM joins too: a plan member must not fan out to individual cabinets.
    mismatch = db.execute("""
        WITH expected AS (
            SELECT d,channel,market,scheme,'P'||category AS code FROM calendar CROSS JOIN segments
        ), actual AS (
            SELECT p.report_date AS d,a."Канал" AS channel,a."Маркетплейс" AS market,
                   a."Схема работы" AS scheme,t."ПЛАН код" AS code, count(*) AS n,
                   count(p.sales_amount) AS rev, count(p.gross_profit) AS gp,
                   count(a."Кабинет")+count(t."Товар_Но") AS details
            FROM "План продажи МП" p
            LEFT JOIN "Справочник кабинеты" a ON a.dim_key=p.source_base_marketplace_name_sales_model_key
            LEFT JOIN "Справочник товар" t ON t.dim_key=p.plan_code
            GROUP BY ALL
        )
        SELECT count(*) FROM expected e FULL JOIN actual a USING(d,channel,market,scheme,code)
        WHERE e.d IS NULL OR a.n IS DISTINCT FROM 1 OR a.rev!=1 OR a.gp!=1 OR a.details!=0
    """).fetchone()[0]
    if mismatch:
        raise ValueError(f"Нарушена детализация плана: канал × маркетплейс × схема работы × ПЛАН код × дата: {mismatch}")
    print("Сверены продажи, возвраты, воронка и дневные планы за всю историю.")


if __name__=="__main__":
    with duckdb.connect(str(ROOT/"private/shop.duckdb"),read_only=True,
                        config={"threads":3,"memory_limit":"900MB","enable_external_access":False}) as db:
        reconcile(db)
        path = ROOT.parent/"model.bim"
        if path.exists():
            # The redacted export has invalid JSON before tables. Decode only the two arrays.
            text = path.read_text(encoding="utf-8-sig")
            model = {k:json.JSONDecoder().raw_decode(text.split(f'"{k}":',1)[1].lstrip())[0]
                     for k in ("tables","relationships")}
            check(db,model)
        else:
            print("Нет локального model.bim: сверка с BIM пропущена.")
