"""Reconcile a whole marketplace in memory, then release only the weekly overview."""
from collections import defaultdict
from decimal import Decimal
import json
import re
import sys

import knowledge
from . import p1
from .market_dax import COLUMNS, DAY_KEY, FIELDS, LIMIT, SALES, TOTAL_FIELDS, parameters, query
from .scope import DataVersionError, check_version, valid_name
from .weekly import (Block, Discrepancy, check, exchange,
                     macro_code, numeric_cell, rounded, send, table_rows)
from .weekly_dax import DIMS, MACRO, MONEY_TOLERANCE
from .weekly_output import MAX_BYTES


COUNTS = ("FactRows", "CompleteRows", "FunnelRows", "CreatedRows")
ADDITIVE = (*SALES, "Created", "FactRows", "FunnelRows")
BRIDGE = ("Revenue", "GP", "FactRows")
RATIOS = {"Buyout": ("Revenue", "Created"), "Markup": ("GP", "Cost"), "Price": ("Revenue", "Qty")}


def match(actual, expected, key, tolerance=MONEY_TOLERANCE):
    if key in (*COUNTS, "Qty"):
        tolerance = 0
    if abs(actual - expected) > tolerance:
        raise Discrepancy(key, actual - expected)


def validate_facts(row, kind):
    sales, funnel = row["FactRows"], row["FunnelRows"]
    if kind == "macro":
        check(sales and sales > 0 and all(row[k] is not None for k in FIELDS[kind]), "Неполный факт МАКРО")
    else:
        for count, complete, fields, source in ((sales, row["CompleteRows"], SALES, "продаж"),
                                                (funnel, row["CreatedRows"], ("Created",), "воронки")):
            if count is None:
                check(kind == "day" and complete is None and all(row[k] is None for k in fields),
                      f"Нет подтверждения строк {source} в части {kind}")
            else:
                check(count > 0 and count == complete and all(row[k] is not None for k in fields),
                      f"Неполные строки {source} в части {kind}")
        check(sales or funnel, "Нет строк источника за день")
    if kind != "day":
        for key in (("Revenue", "GP") if kind == "macro" else (*SALES, "Created")):
            raw = row["Raw" + key]
            check(raw is not None, "Нет контроля " + key)
            match(row[key], raw, key)
    if kind == "total":
        for key, (numer, denom) in RATIOS.items():
            if not row[denom]:
                check(row[key] is None, "Ожидался пустой результат " + key)
            else:
                check(row[key] is not None, "Нет меры " + key)
                # The cube returns fractions, not display percentages (0.01 pp).
                match(row[key], row[numer] / row[denom], key,
                      MONEY_TOLERANCE if key == "Price" else Decimal("0.0001"))


def split(data, scope, days, counts):
    channel, market, schemes = scope
    groups = {k: {} for k in FIELDS}
    calendar = {day.strftime("%Y%m%d"): day for day in days}
    for row in table_rows(data, set(COLUMNS), LIMIT):
        kind = row["Kind"]
        check(kind in groups, "Неизвестная часть ответа")
        check((row[DIMS[0]], row[DIMS[1]]) == (channel, market), "Изменился канал или маркетплейс")
        scheme, cabinet = row[DIMS[2]], row[DIMS[3]]
        if kind in ("scope", "day"):
            check(scheme in schemes and valid_name(cabinet), "Неверная схема или кабинет")
        else:
            check(scheme is None and cabinet is None, "Лишний фильтр кабинета или схемы")
        if kind != "macro":
            check(row[MACRO] is None, "Лишний фильтр МАКРО")
        value = row[DAY_KEY]
        if kind == "scope":
            check(value is None, "Лишний DayKey в части scope")
            key = (scheme, cabinet)
        else:
            check(value is not None, f"Пустой DayKey в части {kind}: проверьте дату и время в календаре")
            day_key = str(value) if type(value) is int else value
            check(isinstance(day_key, str) and re.fullmatch(r"[0-9]{8}", day_key),
                  f"Неверный формат DayKey в части {kind} ({type(value).__name__})")
            day = calendar.get(day_key)
            check(day is not None, f"DayKey вне заданных недель в части {kind}")
            if kind == "total":
                key = day
            elif kind == "macro":
                key = (day, macro_code(row))
            else:
                key = (day, scheme, cabinet)
        check(key not in groups[kind], "Дубликат в части " + kind)
        for name in TOTAL_FIELDS:
            if name not in FIELDS[kind]:
                check(row[name] is None, "Лишнее значение в части " + kind)
            elif row[name] is not None:
                value, fmt = numeric_cell(row[name], name in COUNTS)
                check(value is not None, f"Неверное поле {name} ({fmt})")
                row[name] = value if name in COUNTS else Decimal(str(value))
        groups[kind][key] = row
        counts[kind] += 1
        if kind != "scope":
            validate_facts(row, kind)
    return groups


def aggregate(rows, fields):
    return {k: sum((r[k] for r in rows if r[k] is not None), Decimal(0)) for k in fields}


def reconcile(rows, control, fields):
    for key, value in aggregate(rows, fields).items():
        match(value, control[key], key)


def controls(groups, scope, days):
    channel, market, schemes = scope
    roster, totals = groups["scope"], groups["total"]
    check(set(totals) == {days[6], days[13]}, "Нужны два итога с верными датами")
    check({s for s, _ in roster} == set(schemes), "Не подтверждены все схемы площадки")
    cabinets = {c for _, c in roster}
    if (channel, market) == ("CL", "YD"):
        check(len(cabinets) == 4, "Для CL YD не подтверждены четыре кабинета")

    daily, by_day, by_code = defaultdict(list), defaultdict(list), defaultdict(lambda: [[], []])
    sales = {s: [set(), set()] for s in schemes}
    created_sources = set()
    for (day, scheme, cabinet), row in groups["day"].items():
        check((scheme, cabinet) in roster, "Кабинет вне справочника среза")
        daily[day].append(row)
        if row["FactRows"]:
            sales[scheme][int(day >= days[7])].add(cabinet)
        if row["Created"]:
            created_sources.add((scheme, cabinet))
    check(all(all(weeks) for weeks in sales.values()), "Нет подтверждения продаж по схеме за одну из недель")
    if (channel, market) == ("CL", "YD"):
        check(len(created_sources) <= 1, "Созданный оборот CL YD отражён в нескольких кабинетах или схемах")
    for (day, code), row in groups["macro"].items():
        by_day[day].append(row)
        by_code[code][int(day >= days[7])].append(row)
    check(daily.keys() == by_day.keys() == set(days), "Нужны все дни продаж и МАКРО")
    for day in days:
        control = aggregate(daily[day], ADDITIVE)
        check(control["FactRows"] and control["FunnelRows"], "Не все дни продаж и воронки подтверждены")
        reconcile(by_day[day], control, BRIDGE)

    pair = [totals[days[6]], totals[days[13]]]
    for w, total in enumerate(pair):
        week = days[7*w:7*w+7]
        reconcile([r for d in week for r in daily[d]], total, ADDITIVE)
        reconcile([r for d in week for r in by_day[d]], total, BRIDGE)
    macros = {key: [aggregate(rows, (*BRIDGE, "RawRevenue", "RawGP")) if rows else None for rows in weeks]
              for key, weeks in by_code.items()}
    for weeks in macros.values():
        for week in weeks:
            if week:
                for key in ("Revenue", "GP"):
                    match(week[key], week["Raw" + key], "МАКРО " + key)
    info = dict(channel=channel, market=market, schemes=list(schemes), cabinet_count=len(cabinets),
                sales_cabinets_by_scheme={s: list(map(len, sales[s])) for s in schemes})
    return pair, macros, info


def growth(a, b):
    if a is not None and a > 0 and b is not None:
        return 100 * (b - a) / a


def sign(value):
    return (value > 0) - (value < 0) if value is not None else None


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
    for key, name in (("Buyout", "buyout"), ("Markup", "markup")):
        a, b = [100 * v[key] if v[RATIOS[key][1]] > 0 else None for v in pair]
        result[name + "_pct"] = [rounded(a), rounded(b)]
        result[name + "_change_pp"] = rounded(b - a) if a is not None and b is not None else None
    r, g = rates["Revenue"], rates["GP"]
    result["gp_minus_revenue_growth_pp"] = rounded(g - r) if g is not None and r is not None else None
    return result


def profiles(pair, macros, full):
    # Each week was reconciled before rounding. Use the P1 selector at macro
    # grain, without treating categories as offers or rounding the control totals.
    raw = {code or "": p1.raw_change([r["GP"] if r else 0 for r in values]) for code, values in macros.items()}
    coverage = p1.loss_coverage(raw, include_subcent=True)
    selected = {p["key"] or None for p in coverage["positions"]}
    losses = covered = Decimal(0)
    changes = {"Revenue": Decimal(0), "GP": Decimal(0)}
    details = []
    for code in sorted(macros, key=lambda x: x or ""):
        values = macros[code]
        presence = "both" if all(values) else "only_base" if values[0] else "only_current"
        detail = dict(key=code, presence=presence, in_loss_selection=code in selected)
        for key, name in (("Revenue", "revenue"), ("GP", "gp")):
            a, b = [v[key] if v else None for v in values]
            delta = (b or 0) - (a or 0)
            changes[key] += delta
            detail[name + "_growth_pct"] = rounded(growth(a, b))
            detail["delta_" + name + "_sign"] = sign(delta)
            base = pair[0][key]
            detail[name + "_growth_contribution_pp"] = rounded(100 * delta / base) if base > 0 else None
            if full:
                detail[name] = [rounded(a), rounded(b)]
                detail["delta_" + name] = rounded(delta)
            if key == "GP" and delta < 0:
                losses -= delta
                if code in selected:
                    covered -= delta
        details.append(detail)
    for key, value in changes.items():
        expected = pair[1][key] - pair[0][key]
        match(value, expected, key)
        if pair[0][key] > 0:
            match(100 * value / pair[0][key], 100 * expected / pair[0][key], key + " pp")
    check(covered >= Decimal(str(p1.TARGET)) * losses, "Недостаточно покрытия снижений ВП")
    check(coverage["share"] == (float(covered / losses) if losses else None), "Неверная доля снижений ВП")
    return dict(count=len(details), selected=len(selected), share=coverage["share"], target=p1.TARGET,
                profiles=details)


def bounded(result):
    """Keep every derived profile. Transmit repeated field names once if needed."""
    budget = MAX_BYTES - 512  # reserve the single audit entry and source added by the bridge

    def size():
        return len(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())

    if size() > budget:
        macro = result["macro"]
        keys = list(macro["profiles"][0])
        macro["profile_fields"] = keys
        macro["profiles"] = [[p[k] for k in keys] for p in macro["profiles"]]
        result["limits"].append("В каждом профиле МАКРО значения идут в порядке macro.profile_fields.")
        check(size() <= budget, "Размер сводки всех МАКРО превышает лимит инструмента.")
    return result


def investigate(request, fetch):
    step = "input"
    full = isinstance(request, dict) and request.get("output_mode") == "full"
    mode = "full" if full else "percent_only"
    counts = dict.fromkeys(FIELDS, 0)
    try:
        scope, days = parameters(request)
        step = "knowledge"
        cards = knowledge.load()
        check(knowledge.index(cards) == (knowledge.ROOT / "INDEX.md").read_text(encoding="utf-8"),
              "Указатель базы знаний устарел")
        # Curated prose may contain monetary examples. Only IDs and controlled
        # status labels belong to the external verification format.
        rules = {c.id: c.body if full else c.status for c in knowledge.select(cards, *scope[:2], ["sales", "buyout"])}
        required = {"MP-01", "WEEK-01", "SALES-01", "GP-01", "FUN-01", "TMZ-01"}
        if scope[:2] == ("CL", "YD"):
            required.add("CL-YD-001")
        if scope[0] == "ЕКОМ":
            required.add("ECOM-01")
        check(required <= rules.keys(), "Не хватает обязательных правил")
        step = "market"
        data = fetch(step, query(scope, days), LIMIT)
        check(isinstance(data, dict), "MCP: неверный формат ответа")
        check_version(set(), data.get("data_version"))
        groups = split(data, scope, days, counts)
        step = "reconcile"
        pair, macros, info = controls(groups, scope, days)
        step = "coverage"
        macro = profiles(pair, macros, full)
        step = "output"
        result = dict(status="PRELIMINARY", output_mode=mode, scope=info, row_counts=counts,
                      version_checked=data.get("data_version") is not None,
                      periods=[[str(days[i]), str(days[i+6])] for i in (0, 7)],
                      checks=dict(days=14, direct_measures=True, ratios=True, macro_totals=True),
                      totals=overview(pair, full), macro=macro, rules=rules,
                      limits=["Предварительная сверка. Закрытие периодов и финансовый допуск не подтверждены.",
                              "Обе недели в одном запросе. Не объединять результаты разных запусков.",
                              "Выкупаемость — отношение оборотов за период, не доля выкупленных заказов одной когорты.",
                              "ВП факт API до расходов на РК. Наценка зависит от оценочной себестоимости.",
                              "Проценты и средняя цена при неположительном знаменателе не интерпретируются.",
                              "Все МАКРО по коду. Приоритеты выбирает аналитик. Причины требуют проверки."])
        if "CL-YD-001" in rules:
            result["limits"].append("CL / YD: созданный оборот централизован. Выкупаемость только для всей пары.")
        return bounded(result)
    except Discrepancy as exc:
        reason = exc.safe_reason
    except (Block, DataVersionError) as exc:
        reason = str(exc)
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError):
        reason = {"input": "Проверьте канал, маркетплейс, дату и режим. Дополнительные фильтры запрещены.",
                  "knowledge": "Проверьте карточки и указатель.", "market": "Проверьте формат ответа MCP.",
                  "coverage": "Не сошлась сверка покрытия МАКРО."}.get(step, "Не удалось сверить обзор.")
    if not reason or not all(c.isalpha() or c in " ,.:()−-" for c in reason):
        reason = "Проверка не пройдена. См. этап сверки."
    return dict(status="BLOCKED", output_mode=mode, step=step, reason=reason, row_counts=counts)


if __name__ == "__main__":
    send(result=investigate(json.loads(sys.stdin.readline()), exchange))
