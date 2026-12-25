"""Reconcile selected categories down to common product IDs in the market statement."""
from collections import defaultdict
from fractions import Fraction
from itertools import zip_longest
import json
import sys

from . import weekly_market as market
from .market_dax import DETAIL_FIELDS, MACRO_FIELDS, SALES
from .weekly import check, economics, exchange, rounded, send
from .weekly_output import MAX_ITEMS


def weekly_pair(weeks):
    return [market.aggregate(week, DETAIL_FIELDS) if week else None for week in weeks]


def verify_sources(total):
    for key in SALES:
        market.match(total[key], total["Raw" + key], key)


def observations(groups, days, macros, codes):
    """Reconcile both daily and accumulated controls. No tolerance per missing operation."""
    check(set(codes) <= macros.keys(), "Выбранный МАКРО отсутствует в факте площадки")
    controls = groups["detail"]
    expected = {key for key in groups["macro"] if key[1] in codes}
    check(controls.keys() == expected, "Неполный состав дней выбранных МАКРО")
    by_day = defaultdict(list)
    by_code = {code: [[], []] for code in codes}
    by_item = {code: defaultdict(lambda: [[], []]) for code in codes}
    owner = {}
    for (day, code, sku), row in groups["item"].items():
        check(owner.setdefault(sku, code) == code, "Товар относится к разным МАКРО")
        market.validate_facts(row, "item")
        by_day[day, code].append(row)
        by_item[code][sku][int(day >= days[7])].append(row)
    check(by_day.keys() == expected, "Состав дней товаров расходится с МАКРО")
    for key, row in controls.items():
        day, code = key
        market.validate_facts(row, "detail")
        market.reconcile([row], groups["macro"][key], MACRO_FIELDS)
        market.reconcile(by_day[key], row, DETAIL_FIELDS)
        market.reconcile(by_day[key], groups["macro"][key], MACRO_FIELDS)
        by_code[code][int(day >= days[7])].append(row)

    for code in codes:
        control = weekly_pair(by_code[code])
        items = {sku: weekly_pair(weeks) for sku, weeks in by_item[code].items()}
        for w, total in enumerate(control):
            if total is None:
                continue  # day sets already agree, including weeks without operations
            verify_sources(total)
            parts = [pair[w] for pair in items.values() if pair[w] is not None]
            for part in parts:
                verify_sources(part)
            market.reconcile(parts, total, DETAIL_FIELDS)
            market.reconcile([total], macros[code][w], MACRO_FIELDS)
            market.reconcile(parts, macros[code][w], MACRO_FIELDS)
        active = {sku: list(map(len, weeks)) for sku, weeks in by_item[code].items()}
        yield code, control, items, active


def sales_metrics(pair):
    return economics([tuple(r[k] for k in ("Revenue", "Cost", "GP", "Qty")) if r else None for r in pair])


def metrics(pair, full):
    # Keep the cabinet pilot's rules for missing weeks, returns and positive bases.
    values = sales_metrics(pair)
    result = {k: values[k] for k in ("qty_growth_pct", "margin_pct", "margin_change_pp", "unit_gp_growth_pct")}
    result["qty"] = [float(q) if q is not None else None for q in values["qty"]]
    result["average_price_growth_pct"] = values["unit_revenue_growth_pct"]
    result["gp_sign"] = [market.sign(g) for g in values["gp"]]
    markup = [100 * r["GP"] / r["Cost"] if r and r["Cost"] > 0 else None for r in pair]
    result["markup_pct"] = list(map(rounded, markup))
    result["markup_change_pp"] = rounded(markup[1] - markup[0]) if None not in markup else None
    if full:
        result.update(average_price=values["unit_revenue"], unit_gp=values["unit_gp"])
    return result


def daily_profile(rows, days, profile, base_gp):
    """Derive comparisons from the verified day keys, never from row order."""
    data = [rows.get((day, profile["macro_key"], profile["key"])) for day in days]
    qty = [float(r["Qty"]) if r else None for r in data]
    daily = dict(qty=qty, revenue_growth_pct=[], gp_growth_pct=[], average_price_growth_pct=[],
                 unit_gp_growth_pct=[], gp_contribution_pp=[])
    for a, b in zip(data[:7], data[7:], strict=True):
        values = sales_metrics((a, b))
        for name in ("revenue_growth_pct", "gp_growth_pct", "unit_gp_growth_pct"):
            daily[name].append(values[name])
        daily["average_price_growth_pct"].append(values["unit_revenue_growth_pct"])
        # As in weekly contributions, absent operations only give an empty
        # sum in an additive delta. Neither observation nor rate is imputed.
        delta = (b["GP"] if b else 0) - (a["GP"] if a else 0)
        daily["gp_contribution_pp"].append(rounded(100 * delta / base_gp) if (a or b) and base_gp > 0 else None)
    return daily


def interleave(lists):
    for group in zip_longest(*lists):
        yield from (x for x in group if x is not None)


def category(code, reference, items, active, pair, macro, full):
    partition = market.profiles(pair, items, full, control=macro)
    profiles = {p["key"]: p for p in partition.pop("profiles")}
    info = dict(key=code, **partition, **metrics(reference, full))
    rates = {k: market.growth(*(r[k] if r else None for r in reference)) for k in ("Revenue", "GP")}
    info["gp_minus_revenue_growth_pp"] = rounded(market.growth_gap(rates))

    # Rank by the original changes, never by the rounded percentage points.
    def changes(key):
        return {sku: (b[key] if b else 0) - (a[key] if a else 0) for sku, (a, b) in items.items()}

    gp, rev = changes("GP"), changes("Revenue")
    negative = {sku: b["GP"] for sku, (_, b) in items.items() if b and b["GP"] < 0}
    info["a01_count"] = len(negative)
    losses = -sum(d for d in gp.values() if d < 0)
    gains = sum(d for d in gp.values() if d > 0)

    def shares(keys):
        loss = -sum(gp[k] for k in keys if gp[k] < 0)
        gain = sum(gp[k] for k in keys if gp[k] > 0)
        return dict(declines_share_pct=rounded(100 * loss / losses) if losses else None,
                    offsets_share_pct=rounded(100 * gain / gains) if gains else None)

    info["presence"] = {}
    for label in ("only_base", "both", "only_current"):
        keys = [k for k, p in profiles.items() if p["presence"] == label]
        info["presence"][label] = dict(count=len(keys), **shares(keys))
    for sku, profile in profiles.items():
        profile.update(macro_key=code, active_days=active[sku], a01=sku in negative,
                       **metrics(items[sku], full), **shares([sku]))

    def ranked(values, direction):
        return sorted((k for k, v in values.items() if direction * v > 0),
                      key=lambda k: (-direction * values[k], k))

    # Alternate losses, gap drivers, gains, turnover and A01. Also include
    # neutral positions. Page order is not a recommendation to the analyst.
    base = pair[0]
    gap = {}
    if base["Revenue"] > 0 and base["GP"] > 0:
        gap = {k: gp[k] * base["Revenue"] - rev[k] * base["GP"] for k in items}
    rankings = [ranked(gp, -1), ranked(gap, -1), ranked(gp, 1), ranked(rev, 1),
                ranked(negative, -1), ranked(gap, 1), ranked(rev, -1)]
    order = dict.fromkeys(interleave(rankings))
    return info, [profiles[k] for k in order] + [p for k, p in profiles.items() if k not in order]


def unit_gp_bridge(pair, inspected):
    """Reweight two groups at base unit values, then change their unit values."""
    if pair[0]["GP"] <= 0 or any(not 0 < part["FactRows"] < total["FactRows"] or
                               not 0 < part["Qty"] < total["Qty"]
                               for total, part in zip(pair, inspected, strict=True)):
        return None

    qty = [Fraction(r["Qty"]) for r in pair]
    gp = [Fraction(r["GP"]) for r in pair]
    chosen = [Fraction(r["Qty"]) for r in inspected]
    profit = [Fraction(r["GP"]) for r in inspected]
    other = [qty[i] - chosen[i] for i in (0, 1)]
    weights = [chosen[i] / qty[i] for i in (0, 1)]
    u0, u1 = [profit[i] / chosen[i] for i in (0, 1)]
    v0, v1 = [(gp[i] - profit[i]) / other[i] for i in (0, 1)]
    base = gp[0] / qty[0]
    mix = (weights[1] - weights[0]) * (u0 - v0)
    within = weights[1] * (u1 - u0) + (1 - weights[1]) * (v1 - v0)
    check(base + mix + within == gp[1] / qty[1], "Не сходится изменение валовой прибыли на единицу")
    return dict(inspected_qty=list(map(float, chosen)), other_qty=list(map(float, other)),
                inspected_qty_share_pct=[rounded(100 * w) for w in weights],
                inspected_gp_share_pct=[rounded(100 * profit[i] / gp[i]) if gp[i] > 0 else None for i in (0, 1)],
                mix_pp=rounded(100 * mix / base), within_pp=rounded(100 * within / base))


def analyze(groups, days, pair, macros, codes, full, offset):
    categories, lists = [], []
    inspected = [[], []]
    for code, control, items, active in observations(groups, days, macros, codes):
        # Use the overview's revenue and profit even for sub-cent differences
        # in the independent detail control. Quantities come from the detail.
        reference = [r | m if r else None for r, m in zip(control, macros[code], strict=True)]
        for week, row in zip(inspected, reference, strict=True):
            if row:
                week.append(row)
        info, profiles = category(code, reference, items, active, pair, macros[code], full)
        categories.append(info)
        lists.append(profiles)
    totals = [market.aggregate(week, ("Qty", "GP", "FactRows")) for week in inspected]
    ordered = list(interleave(lists))
    check(offset < len(ordered), "Нет товаров по указанному смещению")
    page = ordered[offset:offset+MAX_ITEMS]
    for profile in page:
        profile["daily"] = daily_profile(groups["item"], days, profile, pair[0]["GP"])
    return dict(categories=categories, unit_gp_bridge=unit_gp_bridge(pair, totals),
                count=len(ordered), offset=offset, profiles=page)


def investigate(request, fetch):
    return market.investigate(request, fetch, item_analysis=analyze)


if __name__ == "__main__":
    send(result=investigate(json.loads(sys.stdin.readline()), exchange))
