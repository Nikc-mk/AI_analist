"""Reconcile a whole marketplace in memory, then release only the weekly overview."""
from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
import json
import re
import sys

import knowledge
from . import p1
from .market_dax import (COLUMNS, DAY_KEY, DEFAULT_MODE, DRILL_FIELDS, FIELDS, KEY_FLAGS, LIMIT, MACRO_NAME,
                         ORDER_FIELDS, SALES, TOTAL_FIELDS, TRACE_FIELDS, comparison_windows, parameters, query)
from .seasonality import compare, growth
from .scope import UNAVAILABLE_FUNNEL, DataVersionError, blank_cabinet, check_version, is_b2b, valid_name
from .weekly import (Block, Discrepancy, check, economics, exchange,
                     macro_code, numeric_cell, rounded, send, table_rows)
from .weekly_dax import DIMS, ITEM, MACRO, MONEY_TOLERANCE
from .weekly_output import MAX_BYTES


COUNTS = ("FactRows", "CompleteRows", "FunnelRows", "CreatedRows", "BlankCreatedRows", "QtyWithoutAmountRows",
          "OrderedRows", "PairedRows")
FUNNEL = ("Created", "RawCreated", "FunnelRows", "CreatedRows")
ADDITIVE = (*SALES, "FactRows", *FUNNEL)
BRIDGE = ("Revenue", "GP", "FactRows")
RATIOS = {"Markup": ("GP", "Cost"), "Price": ("Revenue", "Qty")}
# CL-YD-001: C&C covers C&C, DBS and FBS together; express has its own funnel.
CL_YD_FUNNEL = ("C&C", "express")
ECOM_YD = ("ЕКОМ", "YD")
# ECOM-YD-001: match the two cabinet identifiers, never the schemes as a whole.
ECOM_YD_MEMBERS = {"YD ECOM FBO": "FBO", "YD ECOM FBS": "FBS"}
SHARED_SOURCE = "FBO+FBS"


class FunnelBlock(Block):
    """Source coverage failed after the response keys and scope were verified."""


def match(actual, expected, key, tolerance=MONEY_TOLERANCE):
    if key in (*COUNTS, "Qty", "RawQty", *ORDER_FIELDS):
        tolerance = 0
    if abs(actual - expected) > tolerance:
        if key in FUNNEL or key in ORDER_FIELDS:
            raise FunnelBlock(f"Невязка {key}: детализация расходится с контролем")
        raise Discrepancy(key, actual - expected)


def validate_funnel(row, kind):
    if kind == "total" and row["FunnelEmpty"] is None:
        raise FunnelBlock("Нет результата ISEMPTY для воронки в части total")
    if kind == "total" and row["FunnelEmpty"]:
        raise FunnelBlock("Воронка общая МП: ISEMPTY сообщает о пустом срезе в части total")
    funnel = row["FunnelRows"]
    filled, blanks = row["CreatedRows"], row["BlankCreatedRows"]
    created, raw = row["Created"], row["RawCreated"]
    if funnel is None:
        if kind not in ("day", "trace") or any(row[k] is not None for k in (*FUNNEL, "BlankCreatedRows", *ORDER_FIELDS)):
            raise FunnelBlock(f"Воронка общая МП: отсутствует счётчик FunnelRows в части {kind}")
        return
    # COUNT and COUNTBLANK partition the same rows. Only an empty count can
    # contribute zero here; neither of the monetary values is coalesced.
    if not funnel or funnel != (filled or 0) + (blanks or 0):
        raise FunnelBlock(f"Воронка общая МП: не сходятся FunnelRows, CreatedRows и BlankCreatedRows в части {kind}")
    if kind == "total" and row["QtyWithoutAmountRows"] != 0:
        raise FunnelBlock("Проверьте QtyWithoutAmountRows: нужен нулевой счётчик строк со штуками без суммы")
    ordered, paired = row["OrderedRows"] or 0, row["PairedRows"] or 0
    if not (ordered + (filled or 0) - funnel <= paired <= min(ordered, filled or 0)):
        raise FunnelBlock(f"Не сходятся OrderedRows, PairedRows и CreatedRows в части {kind}")
    qty, raw_qty = row["OrderedQty"], row["RawOrderedQty"]
    if bool(ordered) != (qty is not None) or qty != raw_qty:
        raise FunnelBlock(f"Не сходятся OrderedQty, RawOrderedQty и OrderedRows в части {kind}")
    if qty and not paired:
        raise FunnelBlock(f"Заказанные штуки без совместно заполненной суммы в части {kind}")
    if not filled:
        if kind == "total" or created is not None or raw is not None:
            raise FunnelBlock(f"Нет заполненных сумм для Created и RawCreated в части {kind}")
        return
    if created is None or raw is None:
        raise FunnelBlock(f"При заполненном CreatedRows нужны Created и RawCreated в части {kind}")
    match(created, raw, "Created")


def validate_facts(row, kind):
    sales = row["FactRows"]
    if kind == "macro":
        check(sales and sales > 0 and all(row[k] is not None for k in FIELDS[kind]), "Неполный факт МАКРО")
    else:
        if sales is None:
            check(kind in ("day", "trace") and row["CompleteRows"] is None and all(row[k] is None for k in SALES),
                  f"Нет подтверждения строк продаж FactRows в части {kind}")
        else:
            check(sales > 0 and sales == row["CompleteRows"],
                  f"Проверьте счётчики продаж FactRows и CompleteRows в части {kind}")
            check(all(row[k] is not None for k in SALES), f"Неполные меры продаж в части {kind}")
        check(sales or row["FunnelRows"], "Нет строк источника за день")
    if kind not in ("day", "trace"):
        for key in (("Revenue", "GP") if kind == "macro" else SALES):
            raw = row["Raw" + key]
            check(raw is not None, "Нет контроля " + key)
            match(row[key], raw, key)
    if kind == "total":
        for key, (numer, denom) in RATIOS.items():
            if bool(row[denom]) != (row[key] is not None):
                raise Block(("Нет меры " if row[denom] else "Ожидался пустой результат ") + key)
            if row[denom]:
                # The cube returns fractions, not display percentages (0.01 pp).
                match(row[key], row[numer] / row[denom], key,
                      MONEY_TOLERANCE if key == "Price" else Decimal("0.0001"))


def key_issue(value, blank_flag, schemes=None):
    """Classify without repairing or echoing an unknown dimension value."""
    blank, _ = numeric_cell(blank_flag, True)
    if blank not in (0, 1):
        return "invalid_flag"
    if blank:
        return "dax_blank" if value in (None, "") else "dax_conflict"
    if value is None:
        return "wire_null"
    if not isinstance(value, str):
        return "non_text"
    if not value.strip():
        return "empty"
    if value != value.strip():
        return "edge_space"
    if not value.isprintable():
        return "non_printable"
    if not valid_name(value):
        return "too_long"
    if schemes is None:
        return "b2b" if is_b2b(value) else None
    if value not in schemes:
        return "case" if value.casefold() in {s.casefold() for s in schemes} else "outside_matrix"


def scope_checks(rows, scope):
    channel, market, schemes = scope
    checks = {}
    roster = set()
    for kind in ("scope", "day"):
        scheme_errors, cabinet_errors = Counter(), Counter()
        seen_schemes, cabinets = set(), set()
        count = 0
        for row in rows:
            if row["Kind"] != kind:
                continue
            check((row[DIMS[0]], row[DIMS[1]]) == (channel, market), "Изменился канал или маркетплейс")
            count += 1
            scheme, cabinet = row[DIMS[2]], row[DIMS[3]]
            issue = key_issue(scheme, row["SchemeBlank"], schemes)
            if issue:
                scheme_errors[issue] += 1
            else:
                seen_schemes.add(scheme)
            issue = key_issue(cabinet, row["CabinetBlank"])
            if issue:
                cabinet_errors[issue] += 1
            else:
                cabinets.add(cabinet)
                if kind == "scope" and isinstance(scheme, str):
                    roster.add((scheme, cabinet))
        checks[kind] = dict(rows_scanned=count, schemes=sorted(seen_schemes), cabinets=len(cabinets),
                            scheme_errors=dict(scheme_errors), cabinet_errors=dict(cabinet_errors))
    # MP-01 excludes empty names. A null contradicting the source flag is
    # still a transport error, not evidence that the cabinet was unnamed.
    rejected = []
    for part, detail in checks.items():
        if detail["scheme_errors"]:
            rejected.append(f"схема ({part})")
        if detail["cabinet_errors"].keys() - {"dax_blank", "empty"}:
            rejected.append(f"кабинет ({part})")
    if rejected:
        return checks, "Отклонены ключи: " + ", ".join(rejected)
    if {s for s, _ in roster} != set(schemes):
        return checks, "Не подтверждены все схемы площадки с непустыми кабинетами"
    if (channel, market) == ("CL", "YD") and (len(roster) != 4 or checks["scope"]["cabinets"] != 4):
        return checks, "Для CL YD не подтверждены четыре разных кабинета по одному на схему"
    return checks, None


def split(data, scope, days, counts, diagnostics, codes=(), ids=()):
    channel, market, _ = scope
    fields = TRACE_FIELDS if ids else DRILL_FIELDS if codes else FIELDS
    groups = {k: {} for k in fields}
    calendar = {day.strftime("%Y%m%d"): day for day in days}
    historical = {d.strftime("%Y%m%d"): d for period in comparison_windows(days).values() for d in period}
    columns = {*COLUMNS, ITEM} if codes else set(COLUMNS)
    rows = list(table_rows(data, columns, LIMIT))
    checks, issue = scope_checks(rows, scope)
    if issue:
        diagnostics["scope_checks"] = checks
    for row in rows:
        kind = row["Kind"]
        check(kind in groups, "Неизвестная часть ответа")
        if kind not in ("scope", "day"):
            check((row[DIMS[0]], row[DIMS[1]]) == (channel, market), "Изменился канал или маркетплейс")
            if kind in ("hist_day", "trace"):
                check(not key_issue(row[DIMS[2]], row["SchemeBlank"], scope[2]), "Неверная схема в части " + kind)
                check(key_issue(row[DIMS[3]], row["CabinetBlank"]) in (None, "dax_blank", "empty"),
                      "Неверный кабинет в части " + kind)
            else:
                check(all(row[k] is None for k in KEY_FLAGS), "Лишний признак ключа в части " + kind)
    if issue:
        # An invalid breakdown is never used for aggregation. Only the two
        # independent weekly ROWs can still supply technical observations.
        rows = [r for r in rows if r["Kind"] == "total"]
    for row in rows:
        kind = row["Kind"]
        scheme, cabinet = row[DIMS[2]], row[DIMS[3]]
        if kind not in ("scope", "day", "hist_day", "trace"):
            check(scheme is None and cabinet is None, "Лишний фильтр кабинета или схемы")
        if kind not in ("macro", "hist_macro", "detail", "item", "trace", "trace_total"):
            check(row[MACRO] is None, "Лишний фильтр МАКРО")
        if kind != "macro":
            check(row[MACRO_NAME] is None, "Лишнее название МАКРО")
        else:
            check(row[MACRO_NAME] is None or isinstance(row[MACRO_NAME], str), "Неверный тип названия МАКРО")
        if kind not in ("item", "trace", "trace_total"):
            check(row.get(ITEM) is None, "Лишний фильтр товара")
        value = row[DAY_KEY]
        if kind == "scope":
            check(value is None, "Лишний DayKey в части scope")
            key = (scheme, None if blank_cabinet(cabinet) else cabinet)
        else:
            check(value is not None, f"Пустой DayKey в части {kind}: проверьте дату и время в календаре")
            day_key = str(value) if type(value) is int else value
            check(isinstance(day_key, str) and re.fullmatch(r"[0-9]{8}", day_key),
                  f"Неверный формат DayKey в части {kind} ({type(value).__name__})")
            day = (historical if kind.startswith("hist_") else calendar).get(day_key)
            check(day is not None, f"DayKey вне заданных недель в части {kind}")
            if kind in ("total", "hist_total"):
                key = day
            elif kind in ("macro", "hist_macro", "detail", "item", "trace", "trace_total"):
                key = (day, macro_code(row))
                if kind in ("detail", "item", "trace", "trace_total"):
                    check(key[1] in codes, "В детализации есть незапрошенный МАКРО")
                if kind in ("item", "trace", "trace_total"):
                    sku = row[ITEM]
                    check(valid_name(sku) or (type(sku) is int and abs(sku) < 2**53), "Некорректный ключ товара")
                    key = (*key, str(sku))
                    if kind in ("trace", "trace_total"):
                        check(str(sku) in ids, "В разрезе схем есть незапрошенный товар")
                    if kind == "trace":
                        key = (*key, scheme, cabinet)
            else:
                key = (day, scheme, cabinet)
        check(key not in groups[kind], "Дубликат в части " + kind)
        for name in TOTAL_FIELDS:
            if name not in fields[kind]:
                check(row[name] is None, "Лишнее значение в части " + kind)
            elif row[name] is not None:
                integer = name in COUNTS or name == "FunnelEmpty"
                value, fmt = numeric_cell(row[name], integer)
                check(value is not None, f"Неверное поле {name} ({fmt})")
                if integer:
                    check(value >= 0 and (name != "FunnelEmpty" or value <= 1), f"Неверное поле {name}")
                row[name] = value if integer else Decimal(str(value))
        # Check the wire shape even for excluded rows, but never let them
        # supply a day of coverage, a funnel source or any contribution.
        if kind in ("day", "hist_day", "trace") and blank_cabinet(cabinet):
            continue
        groups[kind][key] = row
        counts[kind] += 1

    check(set(groups["total"]) == {days[6], days[13]}, "Нужны два итога с верными датами")
    if issue:
        diagnostics["funnel_checks"] = funnel_checks(groups, days, totals_only=True)
        raise Block(issue + ". По воронке доступны только признаки недельных итогов.")
    roster = groups["scope"]
    check(all((s, c) in roster for kind in ("day", "hist_day") for _, s, c in groups[kind]),
          "Кабинет вне справочника среза")
    return groups


def funnel_checks(groups, days, *, totals_only=False):
    """Technical observations only. Never copy a measure, cabinet or source row."""
    result = {}
    for label, start in (("base", 0), ("current", 7)):
        week = days[start:start+7]
        total = groups["total"][week[-1]]
        empty = total["FunnelEmpty"]
        result[label] = dict(
            empty=None if empty is None else bool(empty),
            funnel_rows=total["FunnelRows"], created_rows=total["CreatedRows"],
            blank_created_rows=total["BlankCreatedRows"], qty_without_amount_rows=total["QtyWithoutAmountRows"],
            ordered_rows=total["OrderedRows"], paired_rows=total["PairedRows"],
            ordered_present=total["OrderedQty"] is not None, raw_ordered_present=total["RawOrderedQty"] is not None,
            created_present=total["Created"] is not None, raw_created_present=total["RawCreated"] is not None,
            sales_rows_complete=bool(total["FactRows"]) and total["FactRows"] == total["CompleteRows"],
            sales_days=None, funnel_days=None, created_days=None,
        )
        daily = [] if totals_only else [(d, s, c, r) for (d, s, c), r in groups["day"].items() if d in week]
        for name, key in (("funnel", "FunnelRows"), ("amount", "CreatedRows"), ("created", "Created")):
            sources = {(s, c) for _, s, c, r in daily if r[key]}
            result[label][name + "_sources"] = None if totals_only else len(sources)
            result[label][name + "_schemes"] = None if totals_only else sorted({s for s, _ in sources})
        if not totals_only:
            result[label].update(
                sales_days=len({d for d, _, _, r in daily if r["FactRows"]}),
                funnel_days=len({d for d, _, _, r in daily if r["FunnelRows"]}),
                created_days=len({d for d, _, _, r in daily if r["Created"] is not None}),
            )
    return result


def cl_funnel_limits(market, schemes, checks):
    if market == "YD":
        expected = CL_YD_FUNNEL
        yield "CL / YD: воронка C&C общая для C&C, DBS и FBS. У express своя воронка."
    else:
        expected = schemes
        yield f"CL / {market}: воронки C&C и DBS независимы. В итог входят суммы обеих схем при наличии данных."
    for label, week in checks.items():
        missing = [s for s in expected if s not in week["amount_schemes"]]
        if missing:
            yield (f"{label}: нет заполненных order_amount на {', '.join(missing)}. "
                   "Полнота созданного оборота не подтверждена.")


def aggregate(rows, fields):
    return {k: sum((r[k] for r in rows if r[k] is not None), Decimal(0)) for k in fields}


def reconcile(rows, control, fields):
    for key, value in aggregate(rows, fields).items():
        match(value, control[key], key)


def sales_metrics(pair):
    return economics([tuple(r[k] for k in ("Revenue", "Cost", "GP", "Qty")) if r else None for r in pair])


def sales_source(batches, pair):
    """Fourteen days of sales for one scheme or exactly the shared funnel's members."""
    def contribution(a, b, key):
        if (a or b) and pair[0][key] > 0:
            delta = (b[key] if b else 0) - (a[key] if a else 0)
            return rounded(100 * delta / pair[0][key])

    observations = [aggregate(rows, SALES) if rows else None for rows in batches]
    weeks = [[r for r in week if r] for week in (observations[:7], observations[7:])]
    values = [aggregate(week, SALES) if week else None for week in weeks]
    rates = sales_metrics(values)
    return dict(
        source_counts=list(map(len, batches)),
        daily_qty=[float(r["Qty"]) if r else None for r in observations],
        daily_gp_contribution_pp=[contribution(a, b, "GP") for a, b in zip(observations[:7], observations[7:])],
        qty=[float(r["Qty"]) if r else None for r in values], qty_growth_pct=rates["qty_growth_pct"],
        revenue_growth_pct=rates["revenue_growth_pct"], gp_growth_pct=rates["gp_growth_pct"],
        average_price_growth_pct=rates["unit_revenue_growth_pct"], unit_gp_growth_pct=rates["unit_gp_growth_pct"],
        revenue_contribution_pp=contribution(*values, "Revenue"), gp_contribution_pp=contribution(*values, "GP"))


def created_by_scheme(daily, days, pair, scope, *, item_totals=None):
    """Compare recorded sources. A day without an amount is not a zero-order day."""
    channel, market, schemes = scope
    if (channel, market) == ("CL", "YD"):
        schemes = CL_YD_FUNNEL
    shared = (channel, market) == ECOM_YD
    if shared:
        schemes = (*schemes, SHARED_SOURCE)
    paired_sales = defaultdict(list)
    by_day, sources = defaultdict(list), Counter()
    for (day, scheme, cabinet), row in daily.items():
        if shared and cabinet in ECOM_YD_MEMBERS:
            check(scheme == ECOM_YD_MEMBERS[cabinet], "ЕКОМ YD: неверная схема участника общей воронки")
            if row["FactRows"]:
                paired_sales[day].append(row)
            if scheme == "FBS":
                if row["Created"] or row["RawCreated"] or row["OrderedQty"]:
                    raise FunnelBlock("ЕКОМ YD: ненулевая воронка на парном кабинете FBS. Проверьте привязку.")
                continue  # Zero placeholders are not a second source for this pair.
            scheme = SHARED_SOURCE
        if scheme not in schemes and row["Created"]:
            raise FunnelBlock(f"CL YD: ненулевой созданный оборот на {scheme}. Проверьте привязку воронки.")
        if scheme not in schemes and row["OrderedQty"]:
            raise FunnelBlock(f"CL YD: ненулевое количество заказанных штук на {scheme}. Проверьте привязку воронки.")
        if row["FunnelRows"]:
            sources[scheme, day] += 1
        if row["CreatedRows"]:
            by_day[scheme, day].append(row)

    if shared and item_totals is None and {day for _, day in by_day} != set(days):
        raise FunnelBlock("ЕКОМ YD: нулевая строка парного FBS не подтверждает день воронки.")

    def weekly(values):
        return [sum(week) if None not in week else None for week in (values[:7], values[7:])]

    def unit(amount, qty):
        if qty is not None and qty > 0:
            return Fraction(amount) / Fraction(qty)

    def contribution(a, b):
        if a is not None and b is not None and pair[0]["Created"] > 0:
            return 100 * (b - a) / pair[0]["Created"]

    result, contributions = {}, []
    for scheme in schemes:
        batches = [by_day[scheme, day] for day in days]
        amounts = [sum(r["Created"] for r in rows) if rows else None for rows in batches]
        # A quantity on another row cannot fill in a missing quantity on an amount row.
        quantities = [sum(r["OrderedQty"] for r in rows)
                      if rows and all(r["PairedRows"] == r["CreatedRows"] for r in rows) else None
                      for rows in batches]
        money, qty = weekly(amounts), weekly(quantities)
        units = [unit(a, q) for a, q in zip(money, qty)]
        comparisons = list(zip(amounts[:7], amounts[7:]))
        effect = contribution(*money)
        # A source with no amount on any day contributes no rows to the
        # control. A partially observed source still prevents a complete bridge.
        if not shared or any(batches):
            contributions.append(effect)
        result[scheme] = dict(
            source_counts=list(map(len, batches)),
            daily_ordered_qty=[float(q) if q is not None else None for q in quantities],
            ordered_qty=[float(q) if q is not None else None for q in qty],
            ordered_qty_growth_pct=rounded(growth(*qty)), created_unit_growth_pct=rounded(growth(*units)),
            created_growth_pct=rounded(growth(*money)), created_contribution_pp=rounded(effect),
            daily_created_growth_pct=[rounded(growth(a, b)) for a, b in comparisons],
            daily_created_contribution_pp=[rounded(contribution(a, b)) for a, b in comparisons])
        if item_totals is not None:
            result[scheme]["funnel_source_counts"] = [sources[scheme, day] for day in days]
        if scheme == SHARED_SOURCE:
            result[scheme]["paired_sales"] = sales_source([paired_sales[d] for d in days], pair)
    if contributions and None not in contributions:
        expected = (growth(pair[0]["Created"], pair[1]["Created"]) if item_totals is None
                    else contribution(*item_totals))
        if abs(sum(contributions) - expected) > Decimal("0.01"):
            raise FunnelBlock("Не сходятся вклады схем в изменение созданного оборота площадки")
    return result


def controls(groups, scope, days):
    channel, market, schemes = scope
    roster, totals = groups["scope"], groups["total"]
    cabinets = {c for _, c in roster if c is not None}

    daily, by_day, by_code = defaultdict(list), defaultdict(list), defaultdict(lambda: [[], []])
    sources = {key: {s: [set(), set()] for s in schemes} for key in ("FactRows", "FunnelRows", "Created")}
    for (day, scheme, cabinet), row in groups["day"].items():
        daily[day].append(row)
        for key, sources_by_scheme in sources.items():
            if row[key]:
                sources_by_scheme[scheme][int(day >= days[7])].add(cabinet)
    if (channel, market) != ECOM_YD:
        check(all(all(weeks) for weeks in sources["FactRows"].values()),
              "Нет подтверждения продаж по схеме за одну из недель")
    for (day, code), row in groups["macro"].items():
        by_day[day].append(row)
        by_code[code][int(day >= days[7])].append(row)
    check(daily.keys() == by_day.keys() == set(days), "Нужны все дни продаж и МАКРО")
    for day in days:
        control = aggregate(daily[day], ADDITIVE)
        check(control["FactRows"], "Не все дни продаж подтверждены")
        if not control["FunnelRows"]:
            raise FunnelBlock("Воронка общая МП: не все дни подтверждены по FunnelRows")
        if not control["CreatedRows"]:
            raise FunnelBlock("Воронка общая МП: не все дни подтверждены по CreatedRows")
        match(control["Created"], control["RawCreated"], "Created")
        reconcile(by_day[day], control, BRIDGE)

    pair = [totals[days[6]], totals[days[13]]]
    for w, total in enumerate(pair):
        week = days[7*w:7*w+7]
        week_rows = [r for d in week for r in daily[d]]
        reconcile(week_rows, total, ADDITIVE)
        # After the per-row null checks, only the additive control uses empty sums.
        for key, value in aggregate(week_rows, ORDER_FIELDS).items():
            match(value, total[key] or 0, key)
        reconcile([r for d in week for r in by_day[d]], total, FIELDS["macro"])
    macros = {key: [aggregate(rows, FIELDS["macro"]) if rows else None for rows in weeks]
              for key, weeks in by_code.items()}
    for weeks in macros.values():
        for week in weeks:
            if week:
                for key in ("Revenue", "GP"):
                    match(week[key], week["Raw" + key], "МАКРО " + key)

    def counts(key):
        return {s: [len(a), len(b)] for s, (a, b) in sources[key].items()}

    info = dict(channel=channel, market=market, schemes=list(schemes), cabinet_count=len(cabinets),
                unavailable_funnel_fields=list(UNAVAILABLE_FUNNEL[market]),
                blank_cabinet_groups=sum(c is None for _, c in roster),
                sales_cabinets_by_scheme=counts("FactRows"), funnel_cabinets_by_scheme=counts("FunnelRows"),
                created_cabinets_by_scheme=counts("Created"))
    return pair, macros, info


def ecom_yd_limits(info, periods, roster):
    yield ("ЕКОМ YD: FBO+FBS — общий источник только двух кабинетов по ECOM-YD-001. "
           "Сравни с paired_sales, не прибавляй их к продажам. В created_by_scheme FBO и FBS — остальные кабинеты.")
    if not all((scheme, cabinet) in roster for cabinet, scheme in ECOM_YD_MEMBERS.items()):
        yield "Справочник не подтверждает оба кабинета общей воронки. Сопоставимость с paired_sales не установлена."
    for w, (start, end) in enumerate(periods):
        missing = [s for s, counts in info["sales_cabinets_by_scheme"].items() if not counts[w]]
        if missing:
            yield (f"ЕКОМ YD, {start}–{end}: нет учтённых операций по схемам: {', '.join(missing)}. "
                   "Итог по загруженному факту. Нулевые продажи не подтверждены, проверьте полноту загрузки.")


def sign(value):
    return (value > 0) - (value < 0) if value is not None else None


def growth_gap(rates):
    """Apply the same sign to market growth rates and additive contributions."""
    if rates["GP"] is not None and rates["Revenue"] is not None:
        return rates["GP"] - rates["Revenue"]


def overview(pair, full):
    result = {}
    rates = {}
    for key, name in (("Revenue", "revenue"), ("Created", "created_revenue"), ("GP", "gp"),
                      ("Qty", "qty"), ("Price", "average_price")):
        a, b = [v[key] if key != "Price" or v["Qty"] > 0 else None for v in pair]
        rates[key] = growth(a, b)
        result[name + "_growth_pct"] = rounded(rates[key])
        delta = b - a if a is not None and b is not None else None
        if key != "Qty":
            result["delta_" + name + "_sign"] = sign(delta)
        if full or key == "Qty":
            display = float if key == "Qty" else rounded
            result[name] = [display(a), display(b)]
            result["delta_" + name] = display(delta)
    a, b = [100 * v["Markup"] if v["Cost"] > 0 else None for v in pair]
    result["markup_pct"] = [rounded(a), rounded(b)]
    result["markup_change_pp"] = rounded(b - a) if a is not None and b is not None else None
    result["gp_minus_revenue_growth_pp"] = rounded(growth_gap(rates))
    # Use the same unrounded ratios and positive quantity checks as the item drill.
    metrics = economics([(r["Revenue"], r["Cost"], r["GP"], r["Qty"]) for r in pair])
    result["unit_gp_growth_pct"] = metrics["unit_gp_growth_pct"]
    return result


def macro_names(rows):
    """Keep the code as key; never choose an arbitrary label for a conflict."""
    names = {}
    for (_, code), row in rows.items():
        label = (row[MACRO_NAME] or "").strip()
        name = label if code and valid_name(label) else None
        if names.setdefault(code, name) != name:
            names[code] = None
    return names


def profiles(pair, parts, full, *, control=None):
    # Coverage is local to this partition. All contributions use the same
    # market denominators, even when the partition is a single macro's items.
    market_level = control is None
    if market_level:
        control = pair
    raw = {code or "": p1.raw_change([r["GP"] if r else 0 for r in values]) for code, values in parts.items()}
    coverage = p1.loss_coverage(raw, include_subcent=True)
    selected = {p["key"] or None for p in coverage["positions"]}
    losses = covered = Decimal(0)
    changes = {"Revenue": Decimal(0), "GP": Decimal(0)}
    gap_sum = Decimal(0)
    details = []
    for code in sorted(parts, key=lambda x: x or ""):
        values = parts[code]
        presence = "both" if all(values) else "only_base" if values[0] else "only_current"
        detail = dict(key=code, presence=presence, in_loss_selection=code in selected)
        contributions, rates = {}, {}
        for key, name in (("Revenue", "revenue"), ("GP", "gp")):
            a, b = [v[key] if v else None for v in values]
            delta = (b or 0) - (a or 0)
            changes[key] += delta
            rates[key] = growth(a, b)
            detail[name + "_growth_pct"] = rounded(rates[key])
            detail["delta_" + name + "_sign"] = sign(delta)
            base = pair[0][key]
            contributions[key] = 100 * delta / base if base > 0 else None
            detail[name + "_growth_contribution_pp"] = rounded(contributions[key])
            if full:
                detail[name] = [rounded(a), rounded(b)]
                detail["delta_" + name] = rounded(delta)
            if key == "GP" and delta < 0:
                losses -= delta
                if code in selected:
                    covered -= delta
        gap = growth_gap(contributions)
        detail["growth_gap_contribution_pp"] = rounded(gap)
        detail["gp_minus_revenue_growth_pp"] = rounded(growth_gap(rates))
        if gap is not None:
            gap_sum += gap
        details.append(detail)
    expected_rates = {}
    for key, value in changes.items():
        expected = p1.raw_change([r[key] if r else 0 for r in control])
        match(value, expected, key)
        expected_rates[key] = None
        if pair[0][key] > 0:
            expected_rates[key] = 100 * expected / pair[0][key]
            match(100 * value / pair[0][key], expected_rates[key], key + " pp")
    expected_gap = growth_gap(expected_rates)
    if expected_gap is not None:
        match(gap_sum, expected_gap, "МАКРО: разрыв темпов роста валовой прибыли и оборота")
    check(covered >= Decimal(str(p1.TARGET)) * losses, "Недостаточно покрытия снижений валовой прибыли")
    check(coverage["share"] == (float(covered / losses) if losses else None), "Неверная доля снижений валовой прибыли")
    result = dict(count=len(details), selected=len(selected), share=coverage["share"], target=p1.TARGET,
                  profiles=details)
    if market_level:
        # A macro's net change and the gross movements of its items are different partitions.
        base = pair[0]["GP"]
        result["gp_bridge"] = None
        if base > 0:
            gains = sum((d for d in raw.values() if d > 0), Decimal(0))
            match(100 * (gains - losses) / base, expected_rates["GP"], "GP pp")
            result["gp_bridge"] = dict(declines_pp=rounded(-100 * losses / base),
                                       selected_pp=rounded(-100 * covered / base),
                                       offsets_pp=rounded(100 * gains / base))
    return result


def bounded(result, cards):
    """Keep every macro. Only the already verified item profiles can be paged."""
    budget = MAX_BYTES - 512  # reserve the single audit entry and source added by the bridge
    page = result.get("item_profiles")

    def fits():
        if page:
            page["shown"] = len(page["profiles"])
            end = page["offset"] + page["shown"]
            # Pinned products change the ordering. An offset in this view
            # cannot safely be reused in an ordinary page.
            page["next_offset"] = end if end < page["count"] and not result["checks"].get("item_sources") else None
            for category in page["categories"]:
                shown = [p for p in page["profiles"] if p["macro_key"] == category["key"]]
                category["shown"] = len(shown)
                category["shown_selected"] = sum(p["in_loss_selection"] for p in shown)
        return len(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()) <= budget

    if not fits():
        macro = result["macro"]
        keys = list(macro["profiles"][0])
        macro["profile_fields"] = keys
        macro["profiles"] = [[p[k] for k in keys] for p in macro["profiles"]]
        result["limits"].append("В каждом профиле МАКРО значения идут в порядке macro.profile_fields.")
        if result["output_mode"] == "full" and not fits():
            result["rules"] = {key: cards[key].status for key in result["rules"]}
            result["limits"].append("Тексты правил не поместились. Прочти карточки по ID в knowledge/cards.")
        while not fits():
            check(page and page["shown"] > 1 and "sales_by_scheme" not in page["profiles"][-1],
                  "Размер сводки всех МАКРО и запрошенных товаров превышает лимит инструмента.")
            page["profiles"].pop()
    return result


def investigate(request, fetch, *, item_analysis=None):
    step = "input"
    mode = "percent_only" if isinstance(request, dict) and request.get("output_mode") == "percent_only" else DEFAULT_MODE
    full = mode == "full"
    drill = item_analysis is not None
    trace = drill and isinstance(request, dict) and "inspect_items" in request
    counts = dict.fromkeys(TRACE_FIELDS if trace else DRILL_FIELDS if drill else FIELDS, 0)
    groups = None
    diagnostics = {}
    try:
        scope, days = parameters(request, drill=drill)
        codes = request["inspect_macros"] if drill else ()
        ids = request.get("inspect_items", ())
        step = "knowledge"
        cards = knowledge.load()
        check(knowledge.index(cards) == (knowledge.ROOT / "INDEX.md").read_text(encoding="utf-8"),
              "Указатель базы знаний устарел")
        # Curated prose may contain monetary examples. Only IDs and controlled
        # status labels belong to the external verification format.
        topics = ["sales", "funnel"]
        required = {"MP-01", "WEEK-01", "SALES-01", "GP-01", "FUN-01", "FUN-02", "TMZ-01"}
        if drill:
            topics.append("sku")
            required.add("SKU-01")
        rules = {c.id: c.body if full else c.status for c in knowledge.select(cards, *scope[:2], topics)}
        if scope[:2] == ("CL", "YD"):
            required.add("CL-YD-001")
        if scope[0] == "ЕКОМ":
            required.add("ECOM-01")
        if scope[:2] == ECOM_YD:
            required.add("ECOM-YD-001")
        check(required <= rules.keys(), "Не хватает обязательных правил")
        step = "market"
        data = fetch(step, query(scope, days, codes, ids), LIMIT)
        check(isinstance(data, dict), "MCP: неверный формат ответа")
        check_version(set(), data.get("data_version"))
        groups = split(data, scope, days, counts, diagnostics, codes, ids)
        # Do not let a sales error in the first returned row hide a missing
        # funnel in the other week. The two sources have independent controls.
        for kind in ("total", "day"):
            for key in sorted(groups[kind]):
                validate_funnel(groups[kind][key], kind)
        for kind in ("total", "day", "macro"):
            for row in groups[kind].values():
                validate_facts(row, kind)
        step = "reconcile"
        pair, macros, info = controls(groups, scope, days)
        created = created_by_scheme(groups["day"], days, pair, scope)
        step = "coverage"
        macro = profiles(pair, macros, full)
        if full:
            names = macro_names(groups["macro"])
            for profile in macro["profiles"]:
                profile["name"] = names[profile["key"]]
        step = "history"
        seasonality = compare(groups, days, pair, macros, macro["profiles"])
        step = "output"
        result = dict(status="PRELIMINARY", output_mode=mode, scope=info, row_counts=counts,
                      funnel_checks=funnel_checks(groups, days), created_by_scheme=created,
                      version_checked=data.get("data_version") is not None,
                      periods=[[str(days[i]), str(days[i+6])] for i in (0, 7)],
                      checks=dict(days=14, direct_measures=True, ratios=True, macro_totals=True),
                      totals=overview(pair, full), macro=macro, rules=rules, seasonality=seasonality,
                      limits=["Сверка предварительная. Закрытие недель и допуск не подтверждены.",
                              "Один запрос. Не смешивай запуски.",
                              p1.PROFIT_LABEL_NOTE,
                              "Доставка возможна после закрытия недели. Сравни обороты отдельно. Исключи выкупаемость из анализа и плана проверок.",
                              "created_by_scheme: источники записи, заказанные штуки и созданный оборот. Вклады к недельной базе созданного оборота площадки. null не ноль.",
                              "Валовая прибыль до расходов на РК. Не объясняй её динамику наценкой или оценочной себестоимостью.",
                              "Проверь каждый код по delta_gp_sign и delta_revenue_sign. В macro.gp_bridge потери declines_pp уже включают selected_pp, компенсации — offsets_pp.",
                              "Темп роста валовой прибыли минус темп оборота: gp_minus_revenue_growth_pp — свой разрыв, growth_gap_contribution_pp — вклад в разрыв площадки. Знаки могут отличаться.",
                              "Сравни недельный темп с прошлогодним (diff_pp), каждую неделю год к году (yoy_pct) и с медианой (trend). Для площадки проверь обе недели к последней перед базой (vs_last_prebase_pct).",
                              "weekdays — сдвиг на 52 недели, calendar — те же даты. scope_changed — менялся состав продающих кабинетов, incomplete — не все дни. Один аналог не доказывает норму.",
                              "detected — наблюдение, не ошибка.",
                              "Для отношений нужен положительный знаменатель.",
                              "Приоритеты выбирай сам. Проверь причины."])
        if full:
            result["limits"].append("МАКРО показывай как «Название (код)» по name и key. При name=null укажи код и «название не подтверждено». Товары — только Товар_Но.")
        result["limits"].append("Исключены кабинеты без названия и с B2B по краям.")
        if any(t["BlankCreatedRows"] for t in pair):
            result["limits"].append("Строки без order_amount допустимы. Среди них не найдено строк с ненулевым order_qty. Полнота загрузки не подтверждена.")
        if "shows" in info["unavailable_funnel_fields"]:
            result["limits"].append("WB: общие показы недоступны. CTR и конверсии от показов не рассчитывать.")
        if scope[0] == "CL":
            result["limits"].extend(cl_funnel_limits(scope[1], scope[2], result["funnel_checks"]))
        if scope[:2] == ECOM_YD:
            result["limits"].extend(ecom_yd_limits(info, result["periods"], groups["scope"]))
        if drill:
            step = "items"
            result["item_profiles"] = item_analysis(groups, days, pair, macros, codes, full,
                                                    request.get("item_offset", 0), scope, ids)
            result["checks"]["item_totals"] = True
            if ids:
                result["checks"]["item_sources"] = True
                result["limits"].append("Запрошенные товары показаны первыми, без продолжения страницы. sales_by_scheme — продажи, created_by_scheme — воронка товара. Вклады к недельным базам площадки по соответствующей мере. Не складывай итог с его частями.")
            result["limits"].extend([
                "Товары сверены целиком. Вклады в п.п. относятся к площадке. Доли потерь и роста — внутри МАКРО до компенсаций. share относится ко всему отбору selected, на странице из него показано shown_selected.",
                "daily у товара: qty за четырнадцать дней, темпы и вклад в изменение валовой прибыли площадки за семь пар одинаковых дней недели. Порядок дат — periods.",
                "unit_gp_bridge: выбранные МАКРО и остальные. В изменение валовой прибыли на единицу mix_pp — вклад сдвига долей в штуках при базовых средних, within_pp — изменения средних при отчётных долях.",
                "A01 — отрицательная валовая прибыль текущей недели. Проверь возвраты, корректировки и даты. Отсутствие операций не доказывает вывод товара или дефицит.",
            ])
            step = "output"
        return bounded(result, cards)
    except FunnelBlock as exc:
        reason = str(exc)
        if groups is not None:
            diagnostics["funnel_checks"] = funnel_checks(groups, days)
    except Discrepancy as exc:
        reason = exc.safe_reason
    except (Block, DataVersionError) as exc:
        reason = str(exc)
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError):
        reason = {"input": ("Проверьте срез, дату, режим, коды МАКРО и товаров. Для товаров по схемам нужно нулевое смещение." if drill else
                            "Проверьте канал, маркетплейс, дату и режим. Дополнительные фильтры запрещены."),
                  "knowledge": "Проверьте карточки и указатель.", "market": "Проверьте формат ответа MCP.",
                  "items": "Не сошлась сверка товаров.",
                  "history": "Не сошлась сверка истории.",
                  "coverage": "Не сошлась сверка покрытия МАКРО."}.get(step, "Не удалось сверить обзор.")
    reason = reason.replace("hist_", "hist ").replace("trace_total", "trace total")
    if not reason or not all(c.isalpha() or c in " ,.:()−-" for c in reason):
        reason = "Проверка не пройдена. См. этап сверки."
    return dict(status="BLOCKED", output_mode=mode, step=step, reason=reason, row_counts=counts, **diagnostics)


if __name__ == "__main__":
    send(result=investigate(json.loads(sys.stdin.readline()), exchange))
