"""Descriptive weekly references; no automatic 'normal' verdict from a single year."""
from collections import defaultdict
from decimal import Decimal
from statistics import median

from .market_dax import HISTORY_FIELDS, comparison_windows
from .weekly import check, equal, rounded


METRICS = {"Revenue": "revenue", "GP": "gp"}


def growth(a, b):
    if a is not None and a > 0 and b is not None:
        return 100 * (b - a) / a


def totals(rows):
    check(rows, "История: пустой набор строк при сверке")
    result = {k: sum((r[k] for r in rows), Decimal(0)) for k in HISTORY_FIELDS}
    for k in METRICS:
        equal(result[k], result["Raw" + k], k)
    return result


def reconcile(control, cabinets, macros):
    for parts in (cabinets, macros):
        actual = totals(parts)
        for k in HISTORY_FIELDS:
            equal(actual[k], control[k], "FactRows" if k == "CompleteRows" else k)


def history(groups):
    by_day, by_macro, active = defaultdict(list), defaultdict(dict), defaultdict(set)
    for kind in ("hist_total", "hist_day", "hist_macro"):
        for key, row in groups[kind].items():
            check(all(row[k] is not None for k in HISTORY_FIELDS) and
                  row["FactRows"] > 0 and row["FactRows"] == row["CompleteRows"],
                  "История: неполный факт в части " + kind)
            for k in METRICS:
                equal(row[k], row["Raw" + k], k)
            if kind == "hist_day":
                by_day[key[0]].append(row)
                active[key[0]].add(key[1:])
            elif kind == "hist_macro":
                by_macro[key[0]][key[1]] = row
    control = groups["hist_total"]
    check(control.keys() == by_day.keys() == by_macro.keys(), "История: разные даты итогов, кабинетов и МАКРО")
    for d, rows in by_day.items():
        reconcile(control[d], rows, by_macro[d].values())
    return by_day, by_macro, active


def comparison(current, past, trend, *, market=False):
    """All differences use unrounded rates. Missing operations are not zero sales."""
    result = {}
    for field, name in METRICS.items():
        now = [r[field] if r else None for r in current]
        prior = [r[field] if r else None for r in past]
        if trend:
            reference = median(prior) if None not in prior else None
            result[name + "_vs_median_pct"] = [rounded(growth(reference, v)) for v in now]
            if market:
                result[name + "_prior_vs_median_pct"] = [rounded(growth(reference, v)) for v in prior]
                result[name + "_vs_last_prebase_pct"] = [rounded(growth(prior[-1], v)) for v in now]
        else:
            rate, reference = growth(*now), growth(*prior)
            result[name + "_prior_growth_pct"] = rounded(reference)
            result[name + "_diff_pp"] = rounded(rate-reference) if None not in (rate, reference) else None
            result[name + "_yoy_pct"] = [rounded(growth(a, b)) for a, b in zip(prior, now, strict=True)]
    return result


def compare(groups, days, pair, macros, profiles):
    by_day, by_macro, active = history(groups)
    current_scope = [{(s, c) for (d, s, c), r in groups["day"].items() if d in week and r["FactRows"]}
                     for week in (days[:7], days[7:])]
    result = {}
    for label, dates in comparison_windows(days).items():
        weeks = [dates[i:i+7] for i in range(0, len(dates), 7)]
        counts = [sum(d in by_day for d in week) for week in weeks]
        result[label] = info = dict(periods=[[str(w[0]), str(w[-1])] for w in weeks], days=counts)
        if not weeks or any(n != 7 for n in counts):
            info["status"] = "incomplete" if weeks else "calendar_mismatch"
            continue
        past, parts, scopes = [], [], []
        for week in weeks:
            scopes.append(set().union(*(active[d] for d in week)))
            cabinets = [r for d in week for r in by_day[d]]
            grouped = defaultdict(list)
            for d in week:
                for code, row in by_macro[d].items():
                    grouped[code].append(row)
            sums = {code: totals(rows) for code, rows in grouped.items()}
            control = totals([groups["hist_total"][d] for d in week])
            reconcile(control, cabinets, sums.values())
            past.append(control)
            parts.append(sums)
        same = all(s == current_scope[0] for s in [current_scope[1], *scopes])
        info["status"] = "observed" if same else "scope_changed"
        trend = label == "trend"
        info.update(comparison(pair, past, trend, market=True))
        for profile in profiles:
            code = profile["key"]
            values = comparison(macros[code], [week.get(code) for week in parts], trend)
            profile.update({label + "_" + k: v for k, v in values.items()})
    return result
