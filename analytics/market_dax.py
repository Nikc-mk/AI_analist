"""One read-only SSAS statement for both weeks and all market controls."""
from .scope import RETAIL_FILTER, allowed_schemes, valid_name
from .weekly_dax import DAY, DIMS, ITEM, MACRO, MEASURES, SOURCE_COLUMNS, period_days


LIMIT = 10000
SALES = ("Revenue", "GP", "Qty", "Cost")
MACRO_FIELDS = ("Revenue", "GP", "FactRows", "RawRevenue", "RawGP")
DAY_FIELDS = (*SALES, "Created", "FactRows", "CompleteRows", "FunnelRows", "CreatedRows",
              "RawCreated", "BlankCreatedRows")
TOTAL_FIELDS = (*DAY_FIELDS, *("Raw" + k for k in SALES), "Markup", "Price",
                "FunnelEmpty", "QtyWithoutAmountRows")
FIELDS = {"scope": (), "total": TOTAL_FIELDS, "day": DAY_FIELDS, "macro": MACRO_FIELDS}
DETAIL_FIELDS = (*SALES, "FactRows", "CompleteRows", *("Raw" + k for k in SALES))
DRILL_FIELDS = {**FIELDS, "detail": DETAIL_FIELDS, "item": DETAIL_FIELDS}
DAY_KEY = "DayKey"
KEY_FLAGS = ("SchemeBlank", "CabinetBlank")
COLUMNS = ("Kind", *DIMS, DAY_KEY, MACRO, *TOTAL_FIELDS, *KEY_FLAGS)


def parameters(request, *, drill=False):
    required = {"channel", "market", "end_date"}
    optional = {"output_mode"}
    if drill:
        required.add("inspect_macros")
        optional.add("item_offset")
    if not isinstance(request, dict) or not required <= request.keys() <= required | optional:
        raise ValueError
    if drill:
        codes, offset = request["inspect_macros"], request.get("item_offset", 0)
        if (not isinstance(codes, list) or not 1 <= len(codes) <= 3 or not all(map(valid_name, codes))
                or len(set(codes)) != len(codes) or type(offset) is not int or not 0 <= offset < LIMIT):
            raise ValueError
    if request.get("output_mode", "percent_only") not in ("percent_only", "full"):
        raise ValueError
    channel, market = request["channel"], request["market"]
    return (channel, market, allowed_schemes(channel, market)), period_days(request["end_date"])


def query(scope, days, codes=()):
    # Both weekly controls, daily facts and macros use the same named cabinets.
    channel, market, schemes = scope
    dims = {k: f"'Справочник кабинеты'[{k}]" for k in DIMS}
    dims.update({DAY: "'Календарь'[Дата]", MACRO: f"'Справочник товар'[{MACRO}]"})
    columns = (*COLUMNS, ITEM) if codes else COLUMNS
    parts = DRILL_FIELDS if codes else FIELDS
    variables = []
    filters = []
    for name, key, values in zip(("Channel", "Market", "Scheme"), DIMS[:3], ((channel,), (market,), schemes)):
        names = ", ".join(f'"{v}"' for v in values)
        var = "__" + name + "Filter"
        variables.append(f"VAR {var} = TREATAS({{{names}}}, {dims[key]})")
        filters.append(var)
    variables.append(f"VAR __CabinetFilter = {RETAIL_FILTER}")
    # Only the measure-free directory retains BLANK for blank_cabinet_groups.
    cabinet = dims[DIMS[3]]
    variables.append(f"VAR __RosterFilter = FILTER(VALUES({cabinet}), "
                     f"ISBLANK({cabinet}) || {cabinet} IN __CabinetFilter)")
    roster_filters = [*filters, "__RosterFilter"]
    filters.append("__CabinetFilter")
    if codes:
        dims[ITEM] = f"'Справочник товар'[{ITEM}]"
        names = ", ".join('"' + code.replace('"', '""') + '"' for code in codes)
        variables.append(f"VAR __Focus = TREATAS({{{names}}}, {dims[MACRO]})")

    def window(i, j):
        def literal(d):
            return f"DATE({d.year}, {d.month}, {d.day})"
        return f"DATESBETWEEN({dims[DAY]}, {literal(days[i])}, {literal(days[j])})"

    counted = '''KEEPFILTERS('Продажи'[order_type] = "Учтенный")'''
    populated = ", ".join(f"KEEPFILTERS(NOT(ISBLANK('Продажи'[{c}])))" for c in SOURCE_COLUMNS.values())
    measures = {k: f"[{MEASURES[k]}]" for k in SALES}
    measures.update({f"Raw{k}": f"CALCULATE(SUM('Продажи'[{col}]), {counted})"
                     for k, col in SOURCE_COLUMNS.items()})
    measures.update(Created="[Оборот созданный API, руб]", RawCreated="SUM('Воронка общая МП'[order_amount])",
                    Markup="[Наценка API, %]", Price="[Средняя цена]",
                    FactRows=f"CALCULATE(COUNTROWS('Продажи'), {counted})",
                    CompleteRows=f"CALCULATE(COUNTROWS('Продажи'), {counted}, {populated})",
                    FunnelRows="COUNTROWS('Воронка общая МП')", CreatedRows="COUNT('Воронка общая МП'[order_amount])",
                    BlankCreatedRows="COUNTBLANK('Воронка общая МП'[order_amount])",
                    # Totals only: a non-blank flag inside SUMMARIZECOLUMNS would create empty groups.
                    FunnelEmpty="IF(ISEMPTY('Воронка общая МП'), 1, 0)",
                    # Count exceptions before summing: another item's amount cannot mask a gap.
                    QtyWithoutAmountRows="0 + CALCULATE(COUNTROWS('Воронка общая МП'), "
                                         "KEEPFILTERS('Воронка общая МП'[order_qty] <> 0), "
                                         "KEEPFILTERS(ISBLANK('Воронка общая МП'[order_amount])))")

    def call(name, *args):
        return name + "(\n    " + ",\n    ".join(args) + "\n)"

    def project(kind, fields):
        # UNION matches by position. Keep a single ordered schema, with BLANK
        # placeholders outside SUMMARIZECOLUMNS so they cannot create empty groups.
        values = {"Kind": f'"{kind}"', **fields}
        if kind in ("scope", "day"):
            # Observe the actual dimension keys before UNION and serialization.
            for flag, key in zip(KEY_FLAGS, DIMS[2:], strict=True):
                values[flag] = f"IF(ISBLANK({fields[key]}), 1, 0)"
        if DAY in fields:
            # Encode the actual calendar value before UNION or the client can
            # coerce DateTime. Blank and non-midnight values must fail validation.
            values[DAY_KEY] = (
                f"VAR __d = {fields[DAY]}\n"
                "        RETURN IF(NOT(ISBLANK(__d)),\n"
                "            IF(__d = DATE(YEAR(__d), MONTH(__d), DAY(__d)),\n"
                "                YEAR(__d) * 10000 + MONTH(__d) * 100 + DAY(__d)))"
            )
        return [f'"{k}", ' + values.get(k, "BLANK()") for k in columns]

    identity = {k: f"SELECTEDVALUE({dims[k]})" for k in DIMS[:2]}
    row = call("ROW", *project("total", {**identity, DAY: f"MAX({dims[DAY]})", **measures}))
    branches = [call("CALCULATETABLE", row, *filters, window(i, i + 6)) for i in (0, 7)]
    macro_keys = (*DIMS[:2], DAY, MACRO)
    breakdowns = {"scope": DIMS, "day": (*DIMS, DAY), "macro": macro_keys}
    if codes:
        breakdowns.update(detail=macro_keys, item=(*macro_keys, ITEM))
    for kind, keys in breakdowns.items():
        group = {k: dims[k] for k in keys}
        values = {k: f"[__{k}]" for k in parts[kind]}
        expressions = [f'"__{k}", {measures[k]}' for k in values]
        dates = [] if kind == "scope" else [window(0, 13)]
        name = "__" + kind + "Rows"
        # No SUMMARIZECOLUMNS inside CALCULATETABLE: compatible with older 1600 engines.
        selected = roster_filters if kind == "scope" else filters
        if kind in ("detail", "item"):
            selected = [*filters, "__Focus"]
        variables.append(f"VAR {name} = " + call("SUMMARIZECOLUMNS", *group.values(), *selected, *dates, *expressions))
        branches.append(call("SELECTCOLUMNS", name, *project(kind, group | values)))
    return "EVALUATE\n" + "\n".join(variables) + "\nRETURN\n" + call("UNION", *branches)
