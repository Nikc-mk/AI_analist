"""Cabinet fact pilot. JSON lines over private pipes; no network, files of data or model calls."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import json
from math import fsum, isfinite
import re
import sys

import knowledge
from . import p1
from .weekly_dax import (DAY, DIMS, ITEM, LIMITS, MACRO, MEASURES, MONEY_TOLERANCE, SOURCE_COLUMNS,
                         parameters, queries, valid_name)


class Block(Exception):
    """Only fixed messages, field names and numerical discrepancies may leave this process."""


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
        raise Block(f"Невязка {field}: детализация минус контроль = {actual - expected:.6f}")


WEEK_FIELDS = tuple(k + w for w in "01" for k in MEASURES) + ("DeltaGP",)
COUNTS = ("FactRows", "CompleteRows")
DAY_FIELDS = (*MEASURES, *COUNTS)
MATCHES = tuple(key + "Match" for key in SOURCE_COLUMNS)
TOTAL_FIELDS = WEEK_FIELDS + tuple(k + w for w in "01" for k in ("GPGap", "SourceGap", *MATCHES, *COUNTS))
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


def gap_status(gap):
    if abs(gap) <= MONEY_TOLERANCE:
        return "ok"
    return "negative" if gap < 0 else "positive"


def cabinet_checks(row, days):
    """Return only dates, signs and checks. Evaluate both periods of the same Q6a row."""
    checks = []
    for w in "01":
        i = 7 * int(w)
        period = [str(days[i]), str(days[i+6])]
        invalid = [key + w for key in MATCHES if row[key + w] not in (0, 1)]
        if invalid:
            checks.append(dict(period=period, ok=False, invalid_fields=invalid))
            continue
        local = money_gap(row["Revenue" + w], row["Cost" + w], row["GP" + w])
        server = Decimal(str(row["GPGap" + w]))
        source = Decimal(str(row["SourceGap" + w]))
        mismatches = [key for key in SOURCE_COLUMNS if not row[key + "Match" + w]]
        complete = row["FactRows" + w] > 0 and row["CompleteRows" + w] == row["FactRows" + w]
        agrees = abs(local - server) <= MONEY_TOLERANCE
        python, ssas, recorded = map(gap_status, (local, server, source))
        ok = agrees and python == ssas == recorded == "ok" and not mismatches and complete
        checks.append(dict(period=period, python=python, ssas=ssas, gap_matches=agrees, source=recorded,
                           measure_mismatches=mismatches, complete=complete, ok=ok))
    return checks


def metrics(row, suffix=""):
    values = tuple(row[name + suffix] for name in MEASURES)
    if suffix and all(x is None for x in values):
        return None
    revenue, cost, gp, qty = values
    check(gap_status(money_gap(revenue, cost, gp)) == "ok",
          f"Невязка формулы Revenue{suffix} − Cost{suffix} − GP{suffix} в одной строке")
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


def table(data, step, scope):
    check(isinstance(data, dict) and not data.get("error") and not data.get("isError"), "MCP: ошибка источника")
    check(data.get("truncated") is False,
          "MCP: ответ усечён или полнота неизвестна")
    check(data.get("environment", "PROD") == "PROD" and data.get("source", "SSAS") == "SSAS",
          "MCP: другой источник")
    rows = data.get("rows")
    check(isinstance(rows, list) and type(data.get("row_count")) is int
          and 0 < len(rows) == data["row_count"] <= LIMITS[step], "MCP: нет строк или неверный row_count")
    required = {*DIMS, *FIELDS[step]}
    if step in ("Q6b", "items"):
        required.add(MACRO)
    if step in ("days", "items"):
        required.add(DAY)
        if step == "items":
            required.add(ITEM)
    check(isinstance(data.get("columns"), list), "MCP: нет заголовков")
    names = [column_name(c) for c in data["columns"]]
    check(len(names) == len(required) and set(names) == required, "MCP: неверная схема столбцов")
    for raw in rows:
        check(isinstance(raw, list) and len(raw) == len(names), "MCP: неверная ширина строки")
        row = dict(zip(names, raw))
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
            check(gap_status(money_gap(pair[1][2], pair[0][2], delta)) == "ok", "Невязка GP1 − GP0 − DeltaGP")
            check(round(delta, 2) == p1.change([pair[0][2], pair[1][2]]), "DeltaGP расходится после округления")
            deltas[code] = delta
        pairs[code] = pair
    return pairs, deltas


def aggregate(rows):
    return tuple(map(fsum, zip(*rows, strict=True)))


def reconcile(values, control):
    for actual, expected, field in zip(values, control, (*MEASURES, "FactRows")[:len(control)], strict=True):
        equal(actual, expected, field)


def day_row(row, days):
    value = row[DAY]
    check(isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ]00:00:00(?:\.0+)?)?", value),
          "Ожидалась календарная дата без сдвига часового пояса")
    day = datetime.fromisoformat(value).date()
    check(day in days, "Дата вне заданных недель")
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


def totals(pair):
    rev, cost, gp, qty = zip(*pair)
    def growth(v):
        return 100 * (v[1] - v[0]) / v[0] if v[0] > 0 else None
    def rounded(v):
        return round(v, 2) if v is not None else None
    def gap(a, b):
        return rounded(a - b) if a is not None and b is not None else None
    margin = [100 * g/r if r > 0 else None for g, r in zip(gp, rev)]
    return dict(revenue=rev, cost=cost, gp=gp, qty=qty, delta_gp=p1.change(gp),
                gp_growth_pct=rounded(growth(gp)), revenue_growth_pct=rounded(growth(rev)),
                qty_growth_pct=rounded(growth(qty)), gp_minus_revenue_growth_pp=gap(growth(gp), growth(rev)),
                margin_pct=list(map(rounded, margin)), margin_change_pp=gap(margin[1], margin[0]))


def contribution(pair):
    return (pair[1][2] if pair[1] else 0) - (pair[0][2] if pair[0] else 0)


def position(key, pair):
    return dict(key=key, delta_gp=round(contribution(pair), 2),
                gp=[v[2] if v else None for v in pair], qty=[v[3] if v else None for v in pair])


def ranked(pairs, coverage):
    # The limited list for the model and the complete 80% selection are different.
    selected = {p["key"] for p in coverage["positions"]}
    losses = {k or "": -contribution(v) for k, v in pairs.items() if contribution(v) < 0}
    gross = fsum(losses.values())
    covered = fsum(losses[k] for k in selected)
    check(covered + 1e-8 >= p1.TARGET * gross, "Покрытие до округления ниже 80%")
    equal(gross, coverage["declines"], "declines")
    equal(covered, coverage["covered"], "covered")
    equal(fsum(max(0, contribution(v)) for v in pairs.values()), coverage["offsets"], "offsets")
    result = {k: coverage[k] for k in ("declines", "offsets", "covered", "share", "remaining", "target")}
    result.update(count=len(pairs), selected=len(coverage["positions"]))
    for w, label in enumerate(("only_current", "only_base")):
        single = [contribution(v) for v in pairs.values() if v[w] is None]
        result[label] = dict(count=len(single), delta_gp=round(fsum(single), 2))
    for sign, label in [(-1, "loss_leaders"), (1, "gain_leaders")]:
        keys = sorted((k for k in pairs if sign * round(contribution(pairs[k]), 2) > 0),
                      key=lambda k: (-sign * round(contribution(pairs[k]), 2), k or ""))
        result[label] = [position(k, pairs[k]) for k in keys[:3]]
    return result


def summary(scope, days, total, macros, offers, observed, groups, inspect, deltas):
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
    for field in ("declines", "offsets"):
        check(money_gap(coverage[field], financial["coverage"][field]) <= MONEY_TOLERANCE,
              "Сумма снижений или компенсаций по МАКРО превышает сумму по товарам")
    macro = ranked(macros, coverage)
    if deltas:
        top = min(deltas, key=lambda k: (-abs(deltas[k]), k or ""))
        macro["largest_comparable_abs"] = position(top, macros[top])

    focus = [v["key"] for v in macro["loss_leaders"][:1]] + inspect
    details = []
    for code in dict.fromkeys(focus):
        if code not in macros:
            details.append(dict(key=code, found=False))
            continue
        subset = [r for r in offers if groups[r["sku"]] == code]
        local = p1.coverage(subset, [v[2] if v else 0 for v in macros[code]])
        equal(local["offsets"] - local["declines"], contribution(macros[code]), "DeltaGP")
        details.append(dict(**position(code, macros[code]), found=True,
                            offers=ranked({r["sku"]: observed[r["sku"]] for r in subset}, local)))
    return dict(status="PRELIMINARY", scope=dict(zip(DIMS, scope)),
                periods=[[str(days[i]), str(days[i+6])] for i in (0, 7)], totals=totals(total),
                flags=financial["flags"], checked_facts=financial["checked_facts"],
                macro=macro, offers=ranked(observed, financial["coverage"]), details=details)


def investigate(request, fetch):
    step = "input"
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
        check({"CL-YD-001", "GP-01", "MP-01", "TMZ-01", "SKU-01"} <= rules.keys(),
              "Не хватает обязательных правил")
        versions = set()
        for step, query in queries(scope, days):
            data = fetch(step, query, LIMITS[step])
            rows = list(table(data, step, scope))
            counts[step] = len(rows)
            version = data.get("data_version")
            check(version is None or type(version) is int or valid_name(version), "Некорректная версия данных")
            versions.add(version)
            check(len(versions) == 1, "Версия данных изменилась")
            normalize_facts(rows, step, formats)
            if step == "Q6a":
                check(len(rows) == 1, "Ожидался один итог кабинета")
                gp_checks = cabinet_checks(rows[0], days)
                failed = ["…".join(c["period"]) for c in gp_checks if not c["ok"]]
                check(not failed, "Не прошёл контроль итога кабинета (Revenue − Cost − GP, меры и полнота "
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
        result = summary(scope, days, total, macros, offers, observed, groups, inspect, deltas)
        result.update(rules=rules, row_counts=counts, numeric_formats=formats, gp_checks=gp_checks,
                      version_checked=None not in versions,
                      limits=["Только сверка загруженного факта, закрытие и допуск не подтверждены.",
                              "Нет данных ТМЗ. Нет плана, локальных ДРР и выкупаемости кабинета.",
                              "МАКРО и предложения не складывать. До 3 лидеров каждого знака, покрытие по полному составу.",
                              "null в паре позиции — нет учтённых операций. Это не доказательство причины."])
        return result
    except Block as exc:
        reason = str(exc)
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError):
        reason = {"input": "Нужны CL / YD / DBS, точный кабинет, дата YYYY-MM-DD и до трёх МАКРО.",
                  "knowledge": "Проверьте карточки и указатель.",
                  "P1": "Не сошлись суммы, состав или покрытие P1."}.get(step, "Проверьте формат ответа MCP.")
    return dict(status="BLOCKED", step=step, reason=reason, row_counts=counts,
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
        tables.append(payload)
    check(all(isinstance(t, dict) and t.get("truncated") is False
              and type(t.get("row_count")) is int and t == tables[0] for t in tables[1:]),
          "MCP: представления ответа не совпадают")
    return tables[0]


if __name__ == "__main__":
    send(result=investigate(json.loads(sys.stdin.readline()), exchange))
