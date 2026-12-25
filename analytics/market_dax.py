"""One read-only SSAS statement for both weeks and all market controls."""
from datetime import date, timedelta

from .scope import RETAIL_FILTER, allowed_schemes, valid_name
from .weekly_dax import DAY, DIMS, ITEM, MACRO, MEASURES, SOURCE_COLUMNS, period_days


LIMIT = 10000
DEFAULT_MODE = "full"
SALES = ("Revenue", "GP", "Qty", "Cost")
MACRO_FIELDS = ("Revenue", "GP", "FactRows", "RawRevenue", "RawGP")
ORDER_FIELDS = ("OrderedQty", "RawOrderedQty", "OrderedRows", "PairedRows")
FUNNEL_FIELDS = ("Created", "FunnelRows", "CreatedRows", "RawCreated", "BlankCreatedRows", *ORDER_FIELDS)
DAY_FIELDS = (*SALES, "Created", "FactRows", "CompleteRows", *FUNNEL_FIELDS[1:])
TOTAL_FIELDS = (*DAY_FIELDS, *("Raw" + k for k in SALES), "Markup", "Price",
                "FunnelEmpty", "QtyWithoutAmountRows")
HISTORY_FIELDS = (*MACRO_FIELDS, "CompleteRows")
FIELDS = {"scope": (), "total": TOTAL_FIELDS, "day": DAY_FIELDS, "macro": MACRO_FIELDS,
          "hist_total": HISTORY_FIELDS, "hist_day": HISTORY_FIELDS, "hist_macro": HISTORY_FIELDS}
DETAIL_FIELDS = (*SALES, "FactRows", "CompleteRows", *("Raw" + k for k in SALES))
DRILL_FIELDS = {**FIELDS, "detail": DETAIL_FIELDS, "item": DETAIL_FIELDS}
TRACE_FIELDS = {**DRILL_FIELDS, "trace_total": FUNNEL_FIELDS, "trace": DAY_FIELDS}
DAY_KEY = "DayKey"
KEY_FLAGS = ("SchemeBlank", "CabinetBlank")
MACRO_NAME = "МАКРО название"
COLUMNS = ("Kind", *DIMS, DAY_KEY, MACRO, *TOTAL_FIELDS, *KEY_FLAGS, MACRO_NAME)


def parameters(request, *, drill=False):
    required = {"channel", "market", "end_date"}
    optional = {"output_mode"}
    if drill:
        required.add("inspect_macros")
        optional.update(("item_offset", "inspect_items"))
    if not isinstance(request, dict) or not required <= request.keys() <= required | optional:
        raise ValueError
    if drill:
        codes, offset = request["inspect_macros"], request.get("item_offset", 0)
        if (not isinstance(codes, list) or not 1 <= len(codes) <= 3 or not all(map(valid_name, codes))
                or len(set(codes)) != len(codes) or type(offset) is not int or not 0 <= offset < LIMIT):
            raise ValueError
        if "inspect_items" in request:
            ids = request["inspect_items"]
            if (offset or not isinstance(ids, list) or not 1 <= len(ids) <= 3 or not all(map(valid_name, ids))
                    or len(set(ids)) != len(ids)):
                raise ValueError
    if request.get("output_mode", DEFAULT_MODE) not in ("percent_only", "full"):
        raise ValueError
    channel, market = request["channel"], request["market"]
    return (channel, market, allowed_schemes(channel, market)), period_days(request["end_date"])


def comparison_windows(days):
    """Same weekdays, same calendar dates, and four full weeks preceding the base."""
    weekdays = tuple(d - timedelta(weeks=52) for d in days)
    try:
        calendar = tuple(d.replace(year=d.year-1) for d in days)
    except ValueError:  # no February 29 on the other side
        calendar = ()
    if calendar and (calendar[-1] - calendar[0]).days != 13:
        calendar = ()  # leap day inserted in the historical interval
    trend = tuple(days[0] - timedelta(days=i) for i in range(28, 0, -1))
    # Same lower bound as period_days; DAX DATE also interprets years <1900 as offsets.
    return {k: dates if dates and dates[0] >= date(1900, 3, 1) else ()
            for k, dates in (("weekdays", weekdays), ("calendar", calendar), ("trend", trend))}


def query(scope, days, codes=(), ids=()):
    # Both weekly controls, daily facts and macros use the same named cabinets.
    channel, market, schemes = scope
    dims = {k: f"'Справочник кабинеты'[{k}]" for k in DIMS}
    dims.update({DAY: "'Календарь'[Дата]", MACRO: f"'Справочник товар'[{MACRO}]"})
    columns = (*COLUMNS, ITEM) if codes else COLUMNS
    parts = TRACE_FIELDS if ids else DRILL_FIELDS if codes else FIELDS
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
    if ids:
        # Item IDs can be text or integers on the wire. Preserve leading zeros in text.
        names = ", ".join('"' + sku.replace('"', '""') + '"' for sku in ids)
        variables.append(f'VAR __Products = FILTER(VALUES({dims[ITEM]}), ({dims[ITEM]} & "") IN {{{names}}})')

    def window(i, j, dates=days):
        def literal(d):
            return f"DATE({d.year}, {d.month}, {d.day})"
        return f"DATESBETWEEN({dims[DAY]}, {literal(dates[i])}, {literal(dates[j])})"

    periods = comparison_windows(days)
    # Both year-ago comparisons share most days. Fetch the union exactly once.
    prior = sorted(set(periods["calendar"]) | set(periods["weekdays"]))
    history = (window(0, -1, periods["trend"]) if periods["trend"]
               else f"FILTER(VALUES({dims[DAY]}), FALSE())")
    if prior:
        history = f"UNION({window(0, -1, prior)}, {history})"
    variables.append(f"VAR __HistoryDates = {history}")

    counted = '''KEEPFILTERS('Продажи'[order_type] = "Учтенный")'''

    def complete(keys):
        populated = ", ".join(f"KEEPFILTERS(NOT(ISBLANK('Продажи'[{SOURCE_COLUMNS[k]}])))" for k in keys)
        return f"CALCULATE(COUNTROWS('Продажи'), {counted}, {populated})"

    measures = {k: f"[{MEASURES[k]}]" for k in SALES}
    measures.update({f"Raw{k}": f"CALCULATE(SUM('Продажи'[{col}]), {counted})"
                     for k, col in SOURCE_COLUMNS.items()})
    measures.update(Created="[Оборот созданный API, руб]", RawCreated="SUM('Воронка общая МП'[order_amount])",
                    OrderedQty="[Оборот созданный API, шт]", RawOrderedQty="SUM('Воронка общая МП'[order_qty])",
                    OrderedRows="COUNT('Воронка общая МП'[order_qty])",
                    PairedRows="CALCULATE(COUNT('Воронка общая МП'[order_qty]), "
                               "KEEPFILTERS(NOT(ISBLANK('Воронка общая МП'[order_amount]))))",
                    Markup="[Наценка API, %]", Price="[Средняя цена]",
                    FactRows=f"CALCULATE(COUNTROWS('Продажи'), {counted})",
                    CompleteRows=complete(SALES),
                    FunnelRows="COUNTROWS('Воронка общая МП')", CreatedRows="COUNT('Воронка общая МП'[order_amount])",
                    BlankCreatedRows="COUNTBLANK('Воронка общая МП'[order_amount])",
                    # Totals only: a non-blank flag inside SUMMARIZECOLUMNS would create empty groups.
                    FunnelEmpty="IF(ISEMPTY('Воронка общая МП'), 1, 0)",
                    # Count exceptions before summing: another item's amount cannot mask a gap.
                    QtyWithoutAmountRows="0 + CALCULATE(COUNTROWS('Воронка общая МП'), "
                                         "KEEPFILTERS('Воронка общая МП'[order_qty] <> 0), "
                                         "KEEPFILTERS(ISBLANK('Воронка общая МП'[order_amount])))")
    # The historical reference needs only the two direct facts. A missing
    # historical cost or funnel must not change its sample of sales.
    historical = measures | {"CompleteRows": complete(("Revenue", "GP"))}

    def call(name, *args):
        return name + "(\n    " + ",\n    ".join(args) + "\n)"

    def project(kind, fields):
        # UNION matches by position. Keep a single ordered schema, with BLANK
        # placeholders outside SUMMARIZECOLUMNS so they cannot create empty groups.
        values = {"Kind": f'"{kind}"', **fields}
        if kind == "macro":
            # Context transition uses the already grouped code. A label must
            # neither split the fact nor populate otherwise empty groups.
            values[MACRO_NAME] = f"CALCULATE(SELECTEDVALUE('Справочник товар'[{MACRO_NAME}]))"
        if kind in ("scope", "day", "hist_day", "trace"):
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
    breakdowns = {"scope": DIMS, "day": (*DIMS, DAY), "macro": macro_keys,
                  "hist_total": (*DIMS[:2], DAY), "hist_day": (*DIMS, DAY), "hist_macro": macro_keys}
    if codes:
        breakdowns.update(detail=macro_keys, item=(*macro_keys, ITEM))
    if ids:
        breakdowns.update(trace_total=(*macro_keys, ITEM), trace=(*DIMS, DAY, MACRO, ITEM))
    for kind, keys in breakdowns.items():
        group = {k: dims[k] for k in keys}
        values = {k: f"[__{k}]" for k in parts[kind]}
        source = historical if kind.startswith("hist_") else measures
        expressions = [f'"__{k}", {source[k]}' for k in values]
        dates = [] if kind == "scope" else [window(0, 13)]
        if kind.startswith("hist_"):
            dates = ["__HistoryDates"]
        name = "__" + kind + "Rows"
        # No SUMMARIZECOLUMNS inside CALCULATETABLE: compatible with older 1600 engines.
        selected = roster_filters if kind == "scope" else filters
        if kind in ("detail", "item"):
            selected = [*filters, "__Focus"]
        if kind in ("trace", "trace_total"):
            selected = [*filters, "__Focus", "__Products"]
        variables.append(f"VAR {name} = " + call("SUMMARIZECOLUMNS", *group.values(), *selected, *dates, *expressions))
        branches.append(call("SELECTCOLUMNS", name, *project(kind, group | values)))
    return "EVALUATE\n" + "\n".join(variables) + "\nRETURN\n" + call("UNION", *branches)
