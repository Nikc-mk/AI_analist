"""Bound the model response and project verified summaries before writing to the pipe."""
from collections import defaultdict
from itertools import zip_longest
import json


# Leave room for the plugin's four audit entries. Never truncate a JSON document.
MAX_BYTES = 48 * 1024
MAX_ITEMS = 32


class SummaryTooLarge(ValueError):
    """Even the smallest supported page cannot fit the tool's byte budget."""


# These fields are produced by schema checks, the local rule catalog and fixed messages.
METADATA = ("status", "scope", "periods", "flags", "rules", "row_counts", "numeric_formats",
            "gp_checks", "version_checked", "limits")

# Explicit allowlist: new financial fields must not become visible by default.
RELATIVE = {
    "key", "macro_key", "found", "count", "qty", "presence", "only_base", "only_current", "both",
    "share", "target", "selected", "in_loss_selection", "profiles", "profiles_checked", "profile_remainder",
    "next_keys", "loss_leaders", "gain_leaders", "margin_drag_leaders", "largest_comparable_abs", "offers",
    "revenue_growth_pct", "gp_growth_pct", "qty_growth_pct", "gp_minus_revenue_growth_pp",
    "margin_pct", "margin_change_pp", "unit_revenue_growth_pct", "unit_gp_growth_pct",
    "gp_growth_contribution_pp", "margin_contribution_pp", "gp_vs_macro_declines_pct",
    "declines_share_pct", "offsets_share_pct", "cabinet", "macro", "gp_sign", "a01", "a01_share_pct", "reasons",
}


def relative(value):
    if isinstance(value, list):
        return [relative(v) for v in value]
    if not isinstance(value, dict):
        return value
    clean = {k: relative(v) for k, v in value.items() if k in RELATIVE}
    if "gp" in value:
        before, after = (x if x is not None else 0 for x in value["gp"])
        clean["delta_gp_sign"] = (after > before) - (after < before)
    return clean


def present(result, mode, offset=0):
    """Keep requested IDs and expose omissions separately from P1's monetary remainder."""
    items = result["item_profiles"]
    profiles = items["profiles"]
    a01 = items["a01"]
    if mode == "percent_only":
        safe = {k: result[k] for k in METADATA}
        safe.update({k: relative(result[k]) for k in ("totals", "macro", "offers", "details")})
        safe["checked_facts_count"] = len(result["checked_facts"])
        result = safe
        a01 = relative(a01)
    result["output_mode"] = mode

    # Reserve the named items. Sample all factual lists in turns, by ID, without a risk score.
    by_reason = defaultdict(list)
    window = {}
    for p in profiles:
        if "requested" in p["reasons"]:
            window[p["key"]] = p
        else:
            for reason in p["reasons"]:
                by_reason[reason].append(p)
    for group in zip_longest(*by_reason.values()):
        for p in group:
            if p is not None:
                window[p["key"]] = p
    ordered = list(window.values())
    shown = ordered[offset:offset+MAX_ITEMS]
    if mode == "percent_only":
        shown = relative(shown)
    requested = sum("requested" in p["reasons"] for p in shown)
    compact = False
    while True:
        end = offset + len(shown)
        following = ordered[end:]
        negative = sum(p["a01"] for p in shown)
        preview = 0 if compact else 8
        result["item_profiles"] = dict(
            page_note=(f"Предварительная сверка завершена. Проверено товаров: {result['offers']['count']}. "
                       f"Профилей на странице: {len(shown)} из {items['count']}."),
            count=items["count"], shown=len(shown), remaining_count=len(ordered)-len(shown), missing=items["missing"],
            offset=offset, next_offset=end if following else None, compact_leaders=compact,
            next_keys=[p["key"] for p in following[:preview]],
            a01=dict(**a01, shown=negative, remaining_count=a01["count"]-negative,
                     next_keys=[p["key"] for p in following if p["a01"]][:preview]),
            profiles=sorted(shown, key=lambda p: p["key"]))
        size = len(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
        if size <= MAX_BYTES:
            return result
        if len(shown) > max(1, requested):
            shown.pop()
        elif not compact:
            # Very long IDs can exhaust the budget in repeated leader lists alone.
            # Preserve the coverage controls and every candidate in the paged profiles.
            compact = True
            for ranking in [result["offers"], *(d["offers"] for d in result["details"] if d["found"])]:
                for name in ("loss_leaders", "gain_leaders", "margin_drag_leaders"):
                    ranking[name] = ranking[name][:1]
                    if ranking is not result["offers"] and ranking[name]:
                        # The enclosing details entry already carries the same macro ID.
                        ranking[name][0].pop("macro_key", None)
        elif len(shown) > 1:
            shown.pop()
        else:
            raise SummaryTooLarge
