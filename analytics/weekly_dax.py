"""Fixed, read-only SSAS queries for the two-week cabinet pilot."""
from datetime import date, timedelta
from decimal import Decimal
import re

from .scope import retail_cabinet, valid_name


SCOPE = {"channel": "CL", "market": "YD", "scheme": "DBS"}
DIMS = ("Канал", "Маркетплейс", "Схема работы", "Кабинет")
MACRO, ITEM, DAY = "МАКРО код", "Товар_Но", "Дата"
MEASURES = {
    "Revenue": "Оборот факт API, руб",
    "Cost": "Себестоимость факт API, руб",
    "GP": "Прибыль валовая факт API, руб",
    "Qty": "Оборот факт API, шт",
}
SOURCE_COLUMNS = {"Revenue": "sales_amount", "Cost": "cost_amount", "GP": "profit_amount", "Qty": "sales_qty"}
MONEY_TOLERANCE = Decimal("0.01")
LIMITS = {"Q6a": 2, "Q6b": 1000, "days": 15, "items": 10000}


def parameters(request):
    required = {*SCOPE, "cabinet", "end_date"}
    optional = {"inspect_macros", "inspect_items", "output_mode", "item_offset"}
    if not isinstance(request, dict) or not required <= request.keys() <= required | optional:
        raise ValueError
    if any(request[k] != v for k, v in SCOPE.items()) or not retail_cabinet(request["cabinet"]):
        raise ValueError
    if request.get("output_mode", "full") not in ("full", "percent_only"):
        raise ValueError
    offset = request.get("item_offset", 0)
    if type(offset) is not int or not 0 <= offset < LIMITS["items"]:
        raise ValueError
    for field, limit in (("inspect_macros", 3), ("inspect_items", 8)):
        values = request.get(field, [])
        if (not isinstance(values, list) or len(values) > limit or not all(map(valid_name, values))
                or len(set(values)) != len(values)):
            raise ValueError
    return (*SCOPE.values(), request["cabinet"]), period_days(request["end_date"]), request.get("inspect_macros", [])


def period_days(text):
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError
    end = date.fromisoformat(text)
    if end < date(1900, 3, 14):
        raise ValueError
    return tuple(end - timedelta(days=i) for i in reversed(range(14)))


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
    counted = '''KEEPFILTERS('Продажи'[order_type] = "Учтенный")'''
    populated = [f"KEEPFILTERS(NOT(ISBLANK('Продажи'[{key}])))"
                 for key in SOURCE_COLUMNS.values()]

    def counts(suffix="", *dates):
        def count(*extra):
            return call("CALCULATE", "COUNTROWS('Продажи')", *dates, counted, *extra)
        return [f'"FactRows{suffix}", ' + count(), f'"CompleteRows{suffix}", ' + count(*populated)]

    def guarded(names, expression):
        blank = " || ".join(f"ISBLANK({name})" for name in names)
        return f"IF(NOT({blank}), {expression})"

    # Bind every scalar inside CALCULATETABLE, after applying all four scope filters.
    # Compare the API measures to the recorded amounts; never substitute one for the other.
    variables, totals, checks = [], [], []
    for w, prefix in enumerate(("Base", "Report")):
        week = prefix + "Week"
        for key, measure in MEASURES.items():
            variables.append(f"VAR {prefix}{key} = CALCULATE([{measure}], {week})")
            totals.append(f'"{key}{w}", {prefix}{key}')
        for key, column in SOURCE_COLUMNS.items():
            variables.append(f"VAR {prefix}Raw{key} = CALCULATE(SUM('Продажи'[{column}]), {week}, {counted})")
        for key in SOURCE_COLUMNS:
            measure, raw = prefix + key, prefix + "Raw" + key
            tolerance = 0 if key == "Qty" else MONEY_TOLERANCE
            match = f"IF(ABS({measure} - {raw}) <= {tolerance}, 1, 0)"
            checks.append(f'"{key}Match{w}", ' + guarded([measure, raw], match))
        checks.extend(counts(w, week))
    totals.append('"DeltaGP", ' + guarded(["BaseGP", "ReportGP"], "ReportGP - BaseGP"))
    identity = [f'"{k}", SELECTEDVALUE({d})' for k, d in zip(DIMS, dims)]
    row = "\n    ".join([*variables, "RETURN", call("ROW", *identity, *totals, *checks)])
    yield "Q6a", weeks + call("CALCULATETABLE", row, *filters)

    metrics = [f'"{key}{w}", CALCULATE([{measure}], {week})'
               for w, week in enumerate(("BaseWeek", "ReportWeek"))
               for key, measure in MEASURES.items()]
    metrics.append('''"DeltaGP",
        VAR BaseGP = CALCULATE([Прибыль валовая факт API, руб], BaseWeek)
        VAR ReportGP = CALCULATE([Прибыль валовая факт API, руб], ReportWeek)
        RETURN IF(NOT(ISBLANK(BaseGP) || ISBLANK(ReportGP)), ReportGP - BaseGP)''')
    yield "Q6b", weeks + call("SUMMARIZECOLUMNS", *dims, macro, *filters, *metrics)

    daily = [f'"{key}", [{measure}]' for key, measure in MEASURES.items()]
    daily.extend(counts())
    for step, detail in [("days", []), ("items", [macro, f"'Справочник товар'[{ITEM}]"])]:
        yield step, "EVALUATE\n" + call("SUMMARIZECOLUMNS", *dims, f"'Календарь'[{DAY}]",
                                        *detail, *filters, window(0, 13), *daily)
