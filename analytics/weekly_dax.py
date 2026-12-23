"""Fixed, read-only SSAS queries for the two-week cabinet pilot."""
from datetime import date, timedelta
import re


SCOPE = {"channel": "CL", "market": "YD", "scheme": "DBS"}
DIMS = ("Канал", "Маркетплейс", "Схема работы", "Кабинет")
MACRO, ITEM, DAY = "МАКРО код", "Товар_Но", "Дата"
MEASURES = {
    "Revenue": "Оборот факт API, руб",
    "Cost": "Себестоимость факт API, руб",
    "GP": "Прибыль валовая факт API, руб",
    "Qty": "Оборот факт API, шт",
}
LIMITS = {"Q6a": 2, "Q6b": 1000, "days": 15, "items": 10000}


def valid_name(value):
    return (isinstance(value, str) and 0 < len(value) <= 150 and value == value.strip()
            and value.isprintable())


def parameters(request):
    required = {*SCOPE, "cabinet", "end_date"}
    if not isinstance(request, dict) or not required <= request.keys() <= required | {"inspect_macros"}:
        raise ValueError
    if any(request[k] != v for k, v in SCOPE.items()) or not valid_name(request["cabinet"]):
        raise ValueError
    inspect = request.get("inspect_macros", [])
    if (not isinstance(inspect, list) or len(inspect) > 3 or not all(map(valid_name, inspect))
            or len(set(inspect)) != len(inspect)):
        raise ValueError
    text = request["end_date"]
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError
    end = date.fromisoformat(text)
    if end < date(1900, 3, 14):
        raise ValueError
    days = tuple(end - timedelta(days=i) for i in reversed(range(14)))
    return (*SCOPE.values(), request["cabinet"]), days, inspect


def queries(scope, days):
    """Q6a/Q6b match audit/first_checks.dax. The two daily controls use the same filters."""
    def window(i, j):
        def literal(d):
            return f"DATE({d.year}, {d.month}, {d.day})"
        return f"DATESBETWEEN('Календарь'[Дата], {literal(days[i])}, {literal(days[j])})"

    def call(name, *args):
        return name + "(\n    " + ",\n    ".join(args) + "\n)"

    dims = [f"'Справочник кабинеты'[{k}]" for k in DIMS]
    filters = ['TREATAS({"' + value.replace('"', '""') + '"}, ' + dim + ')'
               for dim, value in zip(dims, scope, strict=True)]
    macro = f"'Справочник товар'[{MACRO}]"
    weeks = (f"EVALUATE\nVAR BaseWeek = {window(0, 6)}\n"
             f"VAR ReportWeek = {window(7, 13)}\nRETURN\n")
    metrics = [f'"{key}{w}", CALCULATE([{measure}], {week})'
               for w, week in enumerate(("BaseWeek", "ReportWeek"))
               for key, measure in MEASURES.items()]
    metrics.append('''"DeltaGP",
        VAR BaseGP = CALCULATE([Прибыль валовая факт API, руб], BaseWeek)
        VAR ReportGP = CALCULATE([Прибыль валовая факт API, руб], ReportWeek)
        RETURN IF(NOT(ISBLANK(BaseGP) || ISBLANK(ReportGP)), ReportGP - BaseGP)''')
    identity = [f'"{k}", SELECTEDVALUE({d})' for k, d in zip(DIMS, dims)]
    row = call("ROW", *identity, *metrics)
    yield "Q6a", weeks + call("CALCULATETABLE", row, *filters)
    yield "Q6b", weeks + call("SUMMARIZECOLUMNS", *dims, macro, *filters, *metrics)

    daily = [f'"{key}", [{measure}]' for key, measure in MEASURES.items()]
    counted = '''KEEPFILTERS('Продажи'[order_type] = "Учтенный")'''
    populated = [f"KEEPFILTERS(NOT(ISBLANK('Продажи'[{key}])))"
                 for key in ("sales_amount", "cost_amount", "profit_amount", "sales_qty")]
    daily.append(f'''"FactRows", CALCULATE(COUNTROWS('Продажи'), {counted})''')
    daily.append('"CompleteRows", ' + call("CALCULATE", "COUNTROWS('Продажи')", counted, *populated))
    for step, detail in [("days", []), ("items", [macro, f"'Справочник товар'[{ITEM}]"])]:
        yield step, "EVALUATE\n" + call("SUMMARIZECOLUMNS", *dims, f"'Календарь'[{DAY}]",
                                        *detail, *filters, window(0, 13), *daily)
