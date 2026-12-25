"""Cabinet fact pilot. JSON lines over private pipes; no network, files of data or model calls."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
import json
from math import isfinite
import re
import sys

import knowledge
from . import p1
from .scope import DataVersionError, check_version, valid_name
from .weekly_dax import (DAY, DIMS, ITEM, LIMITS, MACRO, MEASURES, MONEY_TOLERANCE, SOURCE_COLUMNS,
                         parameters, queries)
from .weekly_output import SummaryTooLarge, present


class Block(Exception):
    """Only fixed messages, field names and numerical discrepancies may leave this process."""


class Discrepancy(Block):
    def __init__(self, field, gap):
        self.safe_reason = f"Невязка {field}: детализация расходится с контролем"
        super().__init__(f"Невязка {field}: детализация минус контроль = {gap:.6f}")


def check(ok, message):
    if not ok:
        raise Block(message)


def money_gap(left, right, control=0):
    # Subtract at the precision of the received decimals, including the 0.01 boundary.
    return Decimal(str(left)) - Decimal(str(right)) - Decimal(str(control))


def equal(actual, expected, field):
    if field in ("Qty", "FactRows"):
        matches = actual == expected
    else:
        matches = abs(money_gap(actual, expected)) <= MONEY_TOLERANCE
    if not matches:
        raise Discrepancy(field, money_gap(actual, expected))


WEEK_FIELDS = tuple(k + w for w in "01" for k in MEASURES) + ("DeltaGP",)
COUNTS = ("FactRows", "CompleteRows")
DAY_FIELDS = (*MEASURES, *COUNTS)
MATCHES = tuple(key + "Match" for key in SOURCE_COLUMNS)
TOTAL_FIELDS = WEEK_FIELDS + tuple(k + w for w in "01" for k in (*MATCHES, *COUNTS))
FIELDS = {"Q6a": TOTAL_FIELDS, "Q6b": WEEK_FIELDS, "days": DAY_FIELDS, "items": DAY_FIELDS}
INTEGER_FIELDS = {*COUNTS, *(k + w for w in "01" for k in (*COUNTS, *MATCHES))}


def numeric_cell(value, count):
    """Decode only unformatted numbers. Never echo a cell or infer grouping/scale."""
    if value is None:
        return None, "null"
    if type(value) is int:
        if abs(value) > 2**53 - 1:
            return None, "integer:precision"
        return value, "integer"
    if type(value) is float:
        if not isfinite(value):
            return None, "number:nonfinite"
        return (None if count else value), "float"
    if not isinstance(value, str):
        return None, {bool: "boolean", list: "array", dict: "object"}.get(type(value), "unknown")
    if not value.strip():
        return None, "string:empty"
    if len(value) > 64 or not re.fullmatch(r"[+-]?[0-9]+(?:[.,][0-9]+)?", value):
        return None, "string:invalid"
    if "." not in value and "," not in value:
        n = int(value)
        if abs(n) > 2**53 - 1:
            return None, "string:precision"
        return n, "string:integer"
    if count:
        return None, "string:not_integer"
    if re.fullmatch(r"[+-]?[1-9][0-9]{0,2}[.,][0-9]{3}", value):
        return None, "string:ambiguous"
    decimal = Decimal(value.replace(",", "."))
    n = float(decimal)
    if abs(n) > 2**53 - 1 or Decimal(str(n)) != decimal:
        return None, "string:precision"
    return (int(n) if n.is_integer() else n), "string:comma" if "," in value else "string:dot"


def normalize_facts(rows, step, formats):
    """Run after scope/schema validation; never convert IDs, dates or MCP metadata."""
    fields = FIELDS[step]
    kinds = {key: set() for key in fields}
    errors = set()
    for row in rows:
        # Q6b may lack a whole week. A malformed cell is never evidence of absence.
        nullable = set()
        if step == "Q6b":
            for w in "01":
                week = [k + w for k in MEASURES]
                if all(row[k] is None for k in week):
                    nullable.update([*week, "DeltaGP"])
        for key in fields:
            parsed, kind = numeric_cell(row[key], key in INTEGER_FIELDS)
            kinds[key].add(kind)
            if parsed is None and not (key in nullable and kind == "null"):
                errors.add(f"{key} ({kind})")
            row[key] = parsed
    formats[step] = {key: sorted(labels) for key, labels in kinds.items()}
    if errors:
        raise Block("Срез совпал. Недопустимый факт: " + ", ".join(sorted(errors)))


def cabinet_checks(row, days):
    """Each API measure is checked against its own source column, including estimated cost."""
    checks = []
    for w in "01":
        i = 7 * int(w)
        period = [str(days[i]), str(days[i+6])]
        invalid = [key + w for key in MATCHES if row[key + w] not in (0, 1)]
        if invalid:
            checks.append(dict(period=period, ok=False, invalid_fields=invalid))
            continue
        mismatches = [key for key in SOURCE_COLUMNS if not row[key + "Match" + w]]
        complete = row["FactRows" + w] > 0 and row["CompleteRows" + w] == row["FactRows" + w]
        checks.append(dict(period=period, measure_mismatches=mismatches, complete=complete,
                           ok=complete and not mismatches))
    return checks


def metrics(row, suffix=""):
    values = tuple(row[name + suffix] for name in MEASURES)
    if suffix and all(x is None for x in values):
        return None
    return values


def column_name(column):
    # ADOMD returns either a qualified group key or a bracketed alias.
    match = re.fullmatch(r"(?:'?(.*?)'?)?\[([^\[\]]+)\]", column)
    if not match:
        return column
    table, name = match.groups()
    if table:
        expected = ("Справочник кабинеты" if name in DIMS else "Календарь" if name == DAY
                    else "Справочник товар" if name in (ITEM, MACRO) else None)
        check(table == expected, "Неверная таблица измерения")
    return name


def table_rows(data, required, limit):
    check(isinstance(data, dict) and not data.get("error") and not data.get("isError"), "MCP: ошибка источника")
    check(data.get("truncated") is False,
          "MCP: ответ усечён или полнота неизвестна")
    check(data.get("environment", "PROD") == "PROD" and data.get("source", "SSAS") == "SSAS",
          "MCP: другой источник")
    rows = data.get("rows")
    check(isinstance(rows, list) and type(data.get("row_count")) is int
          and 0 < len(rows) == data["row_count"] <= limit, "MCP: нет строк или неверный row_count")
    check(isinstance(data.get("columns"), list), "MCP: нет заголовков")
    names = [column_name(c) for c in data["columns"]]
    check(len(names) == len(required) and set(names) == required, "MCP: неверная схема столбцов")
    for raw in rows:
        check(isinstance(raw, list) and len(raw) == len(names), "MCP: неверная ширина строки")
        yield dict(zip(names, raw))


def table(data, step, scope):
    required = {*DIMS, *FIELDS[step]}
    if step in ("Q6b", "items"):
        required.add(MACRO)
    if step in ("days", "items"):
        required.add(DAY)
        if step == "items":
            required.add(ITEM)
    for row in table_rows(data, required, LIMITS[step]):
        check(tuple(row[k] for k in DIMS) == scope, "Изменился канал, площадка, схема или кабинет")
        yield row


def macro_code(row):
    code = row[MACRO]
    if code in (None, ""):
        return None
    check(valid_name(code), "Некорректный МАКРО")
    return code


def weekly_rows(rows, total=False):
    pairs, deltas = {}, {}
    for row in rows:
        code = None if total else macro_code(row)
        check(code not in pairs, "Повтор итога или МАКРО")
        pair = tuple(metrics(row, w) for w in "01")
        delta = row["DeltaGP"]
        if None in pair:
            check(not total and any(pair) and delta is None, "Пустая неделя или неверный DeltaGP")
        else:
            check(abs(money_gap(pair[1][2], pair[0][2], delta)) <= MONEY_TOLERANCE, "Невязка GP1 − GP0 − DeltaGP")
            check(p1.change([0, delta]) == p1.change([pair[0][2], pair[1][2]]), "DeltaGP расходится после округления")
            deltas[code] = delta
        pairs[code] = pair
    return pairs, deltas


def aggregate(rows):
    # Preserve decimal ties (e.g. 0.1 + 0.005) until the full group has been summed.
    return tuple(float(sum(Decimal(str(x)) for x in column)) for column in zip(*rows, strict=True))


def reconcile(values, control):
    for actual, expected, field in zip(values, control, (*MEASURES, "FactRows")[:len(control)], strict=True):
        equal(actual, expected, field)


def calendar_day(row, days):
    value = row[DAY]
    check(isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ]00:00:00(?:\.0+)?)?", value),
          "Ожидалась календарная дата без сдвига часового пояса")
    day = datetime.fromisoformat(value).date()
    check(day in days, "Дата вне заданных недель")
    return day


def day_row(row, days):
    day = calendar_day(row, days)
    count = row["FactRows"]
    check(type(count) is int and count > 0, "Нет подтверждения учтённых операций")
    check(type(row["CompleteRows"]) is int and row["CompleteRows"] == count,
          "Не все учтённые операции содержат четыре показателя")
    return day, (*metrics(row), count)


def daily_control(rows, days, total, week_counts):
    control = {}
    for row in rows:
        day, values = day_row(row, days)
        check(day not in control, "Дубликат дневного контроля")
        control[day] = values
    check(set(days) == control.keys(), "Не все 14 дней подтверждены")
    for w in (0, 1):
        week = [control[d] for d in days[7*w:7*w+7]]
        check(sum(v[4] for v in week) == week_counts[w], f"FactRows{w}: число операций по дням расходится с Q6a")
        reconcile(aggregate(v[:4] for v in week), total[w])
    return control


def detail(rows, scope, days, control, macros, total):
    by_day, by_macro, by_item = defaultdict(list), defaultdict(list), defaultdict(list)
    groups, seen = {}, set()
    for row in rows:
        day, values = day_row(row, days)
        code = macro_code(row)
        sku = row[ITEM]
        check(valid_name(sku) or type(sku) is int, "Нет ключа Товар_Но")
        sku = str(sku)
        check((day, sku) not in seen and groups.setdefault(sku, code) == code,
              "Повтор товара за день или неоднозначный МАКРО")
        seen.add((day, sku))
        w = int(day >= days[7])
        by_day[day].append(values)
        by_macro[code, w].append(values[:4])
        by_item[sku, w].append(values[:4])

    check(control.keys() == by_day.keys(), "Дни детализации расходятся с контролем")
    for day, expected in control.items():
        reconcile(aggregate(by_day[day]), expected)
    for w in (0, 1):
        # Local tolerances cannot be accumulated across days or groups.
        reconcile(aggregate(v[:4] for d in days[7*w:7*w+7] for v in by_day[d]), total[w])
    check(set(groups.values()) == macros.keys(), "Состав МАКРО не совпадает с товарами")
    for code, pair in macros.items():
        for w, expected in enumerate(pair):
            part = by_macro.get((code, w))
            check(bool(part) == (expected is not None), "Не подтверждено отсутствие операций МАКРО")
            if part:
                reconcile(aggregate(part), expected)

    # Empty sums are contributions to the loaded ledger only. Keep the missing
    # observations separate; a BLANK inside an actual transaction never gets here.
    offers, observations = [], {}
    for sku in sorted(groups):
        pair = tuple(aggregate(by_item[sku, w]) if (sku, w) in by_item else None for w in (0, 1))
        observations[sku] = pair
        fields = {k: [v[j] if v is not None else 0 for v in pair]
                  for j, k in enumerate(("rev", "cost", "gp", "qty"))}
        offers.append(dict(key=sku, sku=sku, channel=scope[0], market=scope[1],
                           scheme=scope[2], cab=scope[3], **fields))
    return offers, observations, groups


def rounded(value):
    return float(round(value, 2)) if value is not None else None


def movement(pair, field):
    # Only for additive contributions after the absence of operations has been checked.
    return money_gap(pair[1][field] if pair[1] else 0, pair[0][field] if pair[0] else 0)


def economics(pair):
    """Direct observations stay nullable. Calculate ratios from totals, before rounding."""
    def series(i):
        return [v[i] if v is not None else None for v in pair]

    def exact(values):
        return [Fraction(str(v)) if v is not None else None for v in values]

    def growth(values):
        a, b = values
        if a is not None and a > 0 and b is not None:
            return 100 * (b - a) / a

    def gap(a, b):
        return rounded(b - a) if a is not None and b is not None else None

    def ratios(numer, denom, scale=1):
        return [scale * n / d if d is not None and d > 0 else None for n, d in zip(numer, denom)]

    # Unit amounts can be recurring fractions; avoid rounding even their intermediate ratios.
    rev, gp, qty = (exact(series(i)) for i in (0, 2, 3))
    margin = ratios(gp, rev, 100)
    rev_rate, gp_rate = growth(rev), growth(gp)
    result = dict(revenue=series(0), gp=series(2), qty=series(3), delta_gp=rounded(movement(pair, 2)),
                  gp_growth_pct=rounded(gp_rate), revenue_growth_pct=rounded(rev_rate),
                  qty_growth_pct=rounded(growth(qty)), gp_minus_revenue_growth_pp=gap(rev_rate, gp_rate),
                  margin_pct=list(map(rounded, margin)), margin_change_pp=gap(*margin))
    for name, values in (("unit_revenue", ratios(rev, qty)), ("unit_gp", ratios(gp, qty))):
        result[name] = list(map(rounded, values))
        result["delta_" + name] = gap(*values)
        result[name + "_growth_pct"] = rounded(growth(values))
    return result


def totals(pair):
    return dict(**economics(pair), cost=tuple(v[1] for v in pair))


def contribution(pair):
    return float(movement(pair, 2))


def margin_effect(pair, parent):
    """Additive change in parent margin, using its initial margin as the reference."""
    if all(v is not None and v[0] > 0 for v in parent):
        r0, r1 = (Fraction(str(v[0])) for v in parent)
        baseline = Fraction(str(parent[0][2])) / r0
        return 100 * (Fraction(movement(pair, 2)) - baseline * Fraction(movement(pair, 0))) / r1


def growth_effect(pair, parent):
    if parent[0] is not None and parent[1] is not None and parent[0][2] > 0:
        return 100 * Fraction(movement(pair, 2)) / Fraction(str(parent[0][2]))


def effects(pair, parent):
    return dict(gp_growth_contribution_pp=rounded(growth_effect(pair, parent)),
                margin_contribution_pp=rounded(margin_effect(pair, parent)))


def combined(pairs):
    result = []
    for w in (0, 1):
        values = [pair[w] for pair in pairs if pair[w] is not None]
        result.append(aggregate(values) if values else None)
    return result


def flows(pairs):
    """Gross negative and positive movements of the individual keys, both as magnitudes."""
    moves = [movement(pair, 2) for pair in pairs]
    return {name: sum((sign * d for d in moves if sign * d > 0), Decimal(0))
            for name, sign in (("declines", -1), ("offsets", 1))}


PP_TOLERANCE = Fraction(1, 100)


def check_partition(parts, parent):
    for actual, expected in zip(combined(parts), parent):
        check((actual is None) == (expected is None), "Группы расходятся с наличием операций")
        if expected is not None:
            reconcile(actual, expected)
    for i, field in ((0, "DeltaRevenue"), (2, "DeltaGP")):
        equal(sum(movement(pair, i) for pair in parts), movement(parent, i), field)
    # A money discrepancy within tolerance can be material on a small denominator.
    if None not in parent:
        g0, g1 = (Fraction(str(v[2])) for v in parent)
        r0, r1 = (Fraction(str(v[0])) for v in parent)
        if g0 > 0:
            rate = sum(growth_effect(pair, parent) for pair in parts)
            check(abs(rate - 100 * (g1 - g0) / g0) <= PP_TOLERANCE, "Невязка вкладов в рост валовой прибыли свыше 0,01 п.п.")
        if min(r0, r1) > 0:
            margin = sum(margin_effect(pair, parent) for pair in parts)
            check(abs(margin - 100 * (g1/r1 - g0/r0)) <= PP_TOLERANCE, "Невязка вкладов в маржу свыше 0,01 п.п.")


def presence_key(pair):
    check(any(v is not None for v in pair), "Предложение без операций за обе недели")
    return "only_current" if pair[0] is None else "only_base" if pair[1] is None else "both"


def presence(pairs, parent):
    """Partition distinct offers by observed operations, never by signs or net quantities."""
    groups = {"only_base": [], "both": [], "only_current": []}
    for pair in pairs:
        groups[presence_key(pair)].append(pair)
    parts = {label: combined(group) for label, group in groups.items()}
    check_partition(parts.values(), parent)
    gross = flows(pairs)
    result = {}
    for label, group in groups.items():
        pair = parts[label]
        profile = dict(count=len(group), **economics(pair), **effects(pair, parent))
        group_flows = flows(group)
        equal(group_flows["offsets"] - group_flows["declines"], movement(pair, 2), "DeltaGP")
        for field, amount in group_flows.items():
            profile[field] = rounded(amount)
            profile[field + "_share_pct"] = rounded(100 * amount / gross[field]) if gross[field] else None
        result[label] = profile
    check(sum(v["count"] for v in result.values()) == len(pairs), "Количество предложений по группам расходится")
    return result


def margin_leaders(pairs, parent):
    drag = [(key, margin_effect(pair, parent)) for key, pair in pairs.items()]
    ranked_drag = sorted(((k, v) for k, v in drag if v is not None and rounded(v) < 0),
                         key=lambda item: (item[1], item[0] or ""))
    return [dict(key=k, margin_contribution_pp=rounded(v)) for k, v in ranked_drag[:3]]


def position(key, pair):
    return dict(key=key, delta_gp=p1.change([v[2] if v else 0 for v in pair]),
                gp=[v[2] if v else None for v in pair], qty=[v[3] if v else None for v in pair])


def ranked(pairs, coverage, parent):
    # The limited list for the model and the complete 80% selection are different.
    selected = {p["key"] for p in coverage["positions"]}
    amounts = {k or "": movement(v, 2) for k, v in pairs.items()}
    gross = -sum(d for d in amounts.values() if d < 0)
    covered = -sum(amounts[k] for k in selected)
    check(covered >= Decimal(str(p1.TARGET)) * gross, "Покрытие до округления ниже 80%")
    check(coverage["share"] == (float(covered / gross) if gross else None), "Неверная доля покрытия снижений")
    equal(gross, coverage["declines"], "declines")
    equal(covered, coverage["covered"], "covered")
    equal(sum(d for d in amounts.values() if d > 0), coverage["offsets"], "offsets")
    result = {k: coverage[k] for k in ("declines", "offsets", "covered", "share", "remaining", "target")}
    result.update(count=len(pairs), selected=len(coverage["positions"]))
    result["margin_drag_leaders"] = margin_leaders(pairs, parent)
    for w, label in enumerate(("only_current", "only_base")):
        single = [movement(v, 2) for v in pairs.values() if v[w] is None]
        result[label] = dict(count=len(single), delta_gp=rounded(sum(single)))
    moves = {k:p1.change([v[2] if v else 0 for v in pair]) for k, pair in pairs.items()}
    for sign, label in [(-1, "loss_leaders"), (1, "gain_leaders")]:
        keys = sorted((k for k in pairs if sign * moves[k] > 0),
                      key=lambda k: (-sign * moves[k], k or ""))
        result[label] = [position(k, pairs[k]) for k in keys[:3]]
    return result


PROFILE_LIMIT = 8


def macro_profiles(macro, macros, total, coverage, observed, groups, focus):
    """Verify every macro. Only send a bounded selection plus a separate remainder."""
    by_macro = defaultdict(list)
    for sku, pair in observed.items():
        by_macro[groups[sku]].append(pair)
    check(by_macro.keys() == macros.keys(), "Состав профилей МАКРО не совпадает с контролем")
    check_partition(macros.values(), total)
    selected = [p["key"] or None for p in coverage["positions"]]
    losses = flows(macros.values())["declines"]

    def vs_declines(pair):
        return rounded(100 * movement(pair, 2) / losses) if losses else None

    priority = [code for code in focus if code in macros]
    for name in ("gain_leaders", "margin_drag_leaders"):
        priority.extend(p["key"] for p in macro[name][:1])
    remaining = sorted(macros, key=lambda k: (-abs(contribution(macros[k])), k or ""))
    order = list(dict.fromkeys(priority + selected + remaining))
    profiles = []
    for code in order:
        pair, offers = macros[code], by_macro[code]
        cohorts = presence(offers, pair)
        if len(profiles) < PROFILE_LIMIT:
            amounts = {k: rounded(v) for k, v in flows(offers).items()}
            profiles.append(dict(key=code, count=len(offers), in_loss_selection=code in selected,
                                 gp_vs_macro_declines_pct=vs_declines(pair), **economics(pair), **effects(pair, total),
                                 **amounts, presence=cohorts))

    omitted = order[len(profiles):]
    other = [macros[code] for code in omitted]
    rest = combined(other)
    check_partition([macros[p["key"]] for p in profiles] + [rest], total)
    other_offers = [offer for code in omitted for offer in by_macro[code]]
    remainder = dict(count=len(omitted), selected=len(set(selected).intersection(omitted)),
                     next_keys=omitted[:3], delta_gp=rounded(movement(rest, 2)),
                     gp_vs_macro_declines_pct=vs_declines(rest), **effects(rest, total),
                     **{k: rounded(v) for k, v in flows(other_offers).items()},
                     **{"macro_" + k: rounded(v) for k, v in flows(other).items()})
    macro.update(profiles=profiles, profiles_checked=len(order), profile_remainder=remainder)


def item_profiles(observed, groups, total, macros, financial, rankings, requested):
    """Unify factual selections by item ID. Investigation priority belongs to the model."""
    negatives = {k: Decimal(str(b[2])) for k, (_, b) in observed.items() if b is not None and b[2] < 0}
    check(bool(negatives) == ("A01" in financial["flags"]) and
          negatives == {x["key"]: Decimal(str(x["gp"])) for x in financial["losses"]},
          "Состав отрицательной валовой прибыли расходится с A01")
    negative_gp = sum(negatives.values())
    current_only = sum(observed[k][0] is None for k in negatives)
    a01 = dict(count=len(negatives), only_current=current_only, both=len(negatives)-current_only,
               current_gp=rounded(negative_gp))
    reasons = defaultdict(set)
    for key in negatives:
        reasons[key].add("A01")
    for key in requested:
        if key in observed:
            reasons[key].add("requested")
    for level, ranking, coverage in rankings:
        for entry in coverage["positions"]:
            reasons[entry["key"]].add(level + "_p1")
        for label in ("loss", "gain", "margin_drag"):
            for entry in ranking[label + "_leaders"]:
                key = entry["key"]
                reasons[key].add(level + "_" + label)
                entry.update(macro_key=groups[key], presence=presence_key(observed[key]), a01=key in negatives)

    profiles = []
    for key in sorted(reasons):
        pair, code = observed[key], groups[key]
        signs = [None if v is None else (v[2] > 0) - (v[2] < 0) for v in pair]
        profiles.append(dict(key=key, macro_key=code, presence=presence_key(pair), gp_sign=signs,
                             reasons=sorted(reasons[key]), a01=key in negatives,
                             a01_share_pct=rounded(100 * negatives[key] / negative_gp) if key in negatives else None,
                             cabinet=effects(pair, total), macro=effects(pair, macros[code]), **economics(pair)))
    return dict(count=len(profiles), profiles=profiles, a01=a01, missing=[k for k in requested if k not in observed])


def summary(scope, days, total, macros, offers, observed, groups, inspect, deltas, inspect_items=()):
    gp = [v[2] for v in total]
    financial = p1.financial(scope[0], gp, offers)
    check(financial["checked_facts"] and financial["checked_facts"] == p1.checked_facts(gp, offers, financial),
          "Нет проверенных фактов P1")
    expected_a03 = financial["delta"] < 0 and p1.change([v[0] for v in total]) > 0
    check(("A03" in financial["flags"]) == expected_a03, "Знак динамики оборота P1 расходится с Q6a")
    # coverage is a monetary ranking only; financial always receives real offers.
    moves = [dict(key=k or "", gp=[v[2] if v else 0 for v in pair]) for k, pair in macros.items()]
    coverage = p1.coverage(moves, gp)
    equal(coverage["offsets"] - coverage["declines"], financial["delta"], "DeltaGP")
    macro_flows, offer_flows = flows(macros.values()), flows(observed.values())
    for field in ("declines", "offsets"):
        check(macro_flows[field] - offer_flows[field] <= MONEY_TOLERANCE and
              money_gap(coverage[field], financial["coverage"][field]) <= MONEY_TOLERANCE,
              "Сумма снижений или компенсаций по МАКРО превышает сумму по товарам")
    macro = ranked(macros, coverage, total)
    if deltas:
        top = min(deltas, key=lambda k: (-abs(deltas[k]), k or ""))
        macro["largest_comparable_abs"] = position(top, macros[top])

    focus = [v["key"] for v in macro["loss_leaders"][:1]] + inspect
    macro_profiles(macro, macros, total, coverage, observed, groups, focus)
    offer_summary = ranked(observed, financial["coverage"], total)
    offer_summary["presence"] = presence(observed.values(), total)
    rankings = [("cabinet", offer_summary, financial["coverage"])]
    details = []
    for code in dict.fromkeys(focus):
        if code not in macros:
            details.append(dict(key=code, found=False))
            continue
        subset = [r for r in offers if groups[r["sku"]] == code]
        local = p1.coverage(subset, [v[2] if v else 0 for v in macros[code]])
        equal(local["offsets"] - local["declines"], contribution(macros[code]), "DeltaGP")
        ranking = ranked({r["sku"]: observed[r["sku"]] for r in subset}, local, macros[code])
        rankings.append(("macro", ranking, local))
        details.append(dict(**position(code, macros[code]), found=True, offers=ranking))
    profiles = item_profiles(observed, groups, total, macros, financial, rankings, inspect_items)
    return dict(status="PRELIMINARY", scope=dict(zip(DIMS, scope)),
                periods=[[str(days[i]), str(days[i+6])] for i in (0, 7)], totals=totals(total),
                flags=financial["flags"], checked_facts=financial["checked_facts"],
                macro=macro, offers=offer_summary, details=details, item_profiles=profiles)


def investigate(request, fetch):
    step = "input"
    mode = "percent_only" if isinstance(request, dict) and request.get("output_mode") == "percent_only" else "full"
    counts = {}
    formats = {}
    gp_checks = []
    try:
        scope, days, inspect = parameters(request)
        step = "knowledge"
        cards = knowledge.load()
        check(knowledge.index(cards) == (knowledge.ROOT / "INDEX.md").read_text(encoding="utf-8"),
              "Указатель базы знаний устарел")
        chosen = knowledge.select(cards, scope[0], scope[1], ["profit", "sku"], scope[2])
        rules = {c.id: c.body for c in chosen}
        check({"CL-YD-001", "GP-01", "MP-01", "SALES-01", "TMZ-01", "SKU-01"} <= rules.keys(),
              "Не хватает обязательных правил")
        versions = set()
        for step, query in queries(scope, days):
            data = fetch(step, query, LIMITS[step])
            rows = list(table(data, step, scope))
            counts[step] = len(rows)
            check_version(versions, data.get("data_version"))
            normalize_facts(rows, step, formats)
            if step == "Q6a":
                check(len(rows) == 1, "Ожидался один итог кабинета")
                gp_checks = cabinet_checks(rows[0], days)
                failed = ["…".join(c["period"]) for c in gp_checks if not c["ok"]]
                check(not failed, "Не прошёл контроль итога кабинета (меры и полнота "
                      "операций): " + ", ".join(failed) + ". См. gp_checks.")
                totals_by_key, _ = weekly_rows(rows, total=True)
                total = totals_by_key[None]
                week_counts = [rows[0]["FactRows" + w] for w in "01"]
            elif step == "Q6b":
                macros, deltas = weekly_rows(rows)
                for w in (0, 1):
                    part = [pair[w] for pair in macros.values() if pair[w] is not None]
                    check(part, "Нет МАКРО за одну из недель")
                    reconcile(aggregate(part), total[w])
            elif step == "days":
                control = daily_control(rows, days, total, week_counts)
            elif step == "items":
                offers, observed, groups = detail(rows, scope, days, control, macros, total)
        step = "P1"
        result = summary(scope, days, total, macros, offers, observed, groups, inspect, deltas,
                         request.get("inspect_items", []))
        result.update(rules=rules, row_counts=counts, numeric_formats=formats, gp_checks=gp_checks,
                      version_checked=None not in versions,
                      limits=["Только сверка загруженного факта, закрытие и допуск не подтверждены.",
                              p1.PROFIT_LABEL_NOTE, p1.API_COST_NOTE,
                              "SALES-01: история продаж API пересчитывается. Не смешивать данные разных запусков.",
                              "TMZ-01: в CL нет FBO и данных ТМЗ. По отсутствию продаж нельзя установить дефицит.",
                              "Нет плана, локальных ДРР и выкупаемости кабинета.",
                              "МАКРО и предложения не складывать. selected — размер отбора P1; лидеров каждого знака до 3.",
                              f"Проверены все МАКРО. Показано до {PROFILE_LIMIT} профилей, остальные — profile_remainder.",
                              "Вклады в п.п.: offers.presence и профили — в кабинет, presence профиля — в сам МАКРО.",
                              "Приоритеты расследования выбирает и обосновывает модель. Порядок товаров — по коду.",
                              "A01 — отрицательная валовая прибыль товара за текущую неделю. Проверь возвраты, корректировки и даты.",
                              "На единицу — отношение сумм. До проверки возвратов и дат не объяснять причины.",
                              "null в паре позиции — нет учтённых операций. Это не доказательство причины."])
        step = "output"
        offset = request.get("item_offset", 0)
        check(not offset or offset < result["item_profiles"]["count"], "Нет профилей по указанному смещению")
        return present(result, mode, offset)
    except Discrepancy as exc:
        reason = exc.safe_reason if mode == "percent_only" else str(exc)
    except SummaryTooLarge:
        reason = "Размер сводки превышает лимит инструмента."
    except (Block, DataVersionError) as exc:
        reason = str(exc)
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError):
        reason = {"input": "Проверьте CL / YD / DBS, кабинет, дату YYYY-MM-DD, коды, смещение и режим вывода.",
                  "knowledge": "Проверьте карточки и указатель.",
                  "output": "Не удалось сформировать сводку.",
                  "P1": "Не сошлись суммы, состав или покрытие P1."}.get(step, "Проверьте формат ответа MCP.")
    return dict(status="BLOCKED", output_mode=mode, step=step, reason=reason, row_counts=counts,
                numeric_formats=formats, gp_checks=gp_checks)


def send(**message):
    print(json.dumps(message, ensure_ascii=False, allow_nan=False), flush=True)


def exchange(step, query, limit):
    send(step=step, query=query, max_rows=limit)
    formats = json.loads(sys.stdin.readline())
    check(isinstance(formats, list) and 1 <= len(formats) <= 3, "MCP: нет однозначного ответа")
    tables = []
    for payload in formats:
        if isinstance(payload, str):
            payload = json.loads(payload)
        if isinstance(payload, dict) and set(payload) == {"result"}:
            payload = payload["result"]
            if isinstance(payload, str):
                payload = json.loads(payload)
        if isinstance(payload, dict) and payload.get("truncated") is True:
            raise Block("MCP: ответ усечён")
        tables.append(payload)
    check(all(isinstance(t, dict) and t.get("truncated") is False
              and type(t.get("row_count")) is int and t == tables[0] for t in tables[1:]),
          "MCP: представления ответа не совпадают")
    return tables[0]


if __name__ == "__main__":
    send(result=investigate(json.loads(sys.stdin.readline()), exchange))
