"""BIM-facing names. Short keys belong only to the simulator and historical exams."""
from pathlib import Path
import sys

if __package__:
    from .measures import GROUPS, PLAN
else:
    from measures import GROUPS, PLAN
    if not (Path(__file__).parent/"analytics").is_dir():
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from analytics.scope import CHANNELS, COMBINATIONS, MATRIX, Channel


MEASURES = set(PLAN).union(*GROUPS.values())
GP = "Прибыль валовая факт API, руб"
FIELDS = {
    "channel": ("Справочник кабинеты", "Канал"),
    "market": ("Справочник кабинеты", "Маркетплейс"),
    "cab": ("Справочник кабинеты", "Кабинет"),
    "fulfillment": ("Справочник кабинеты", "Схема работы"),
    "scheme": ("Справочник кабинеты", "Схема работы"),
    "category": ("Справочник товар", "ПЛАН код"),
    "plan_name": ("Справочник товар", "ПЛАН название"),
    "plan_full": ("Справочник товар", "ПЛАН название (ПЛАН код)"),
    "macro": ("Справочник товар", "МАКРО код"),
    "macro_name": ("Справочник товар", "МАКРО название"),
    "macro_full": ("Справочник товар", "МАКРО название (МАКРО код)"),
    "item_name": ("Справочник товар", "Наименование товара"),
    "lifecycle": ("Справочник товар", "Жизненный цикл"),
    "week_start": ("Календарь", "Начало недели ISO"),
    "previous": ("Календарь", "Дата ПГ неделя"),
    "sku": ("Справочник товар", "Товар_Но"),
    "brand": ("Справочник товар", "Бренд"),
    "warehouse": ("Справочник склад МП", "Код склада"),
    "day_id": ("Календарь", "Дата"),
    "d": ("Календарь", "Дата"),
    "promo": ("Справочник МП SKU", "Участвует в акции МП"),
}
METRICS = {
    "gp":GP, "qty":"Оборот факт API, шт", "revenue":"Оборот факт API, руб",
    "cogs":"Себестоимость факт API, руб", "plan_gp":"Прибыль валовая план, руб",
    "plan_revenue":"Оборот план, руб", "ads":"Расходы по РК",
    "impressions":"Воронка показы", "shows":"Воронка показы",
    "clicks":"Переходы в карточку", "carts":"Добавили в корзину",
    "orders":"Оборот созданный API, шт", "ordered_rub":"Оборот созданный API, руб",
    "cube_ctr_pct":"Воронка CTR, %", "cart_per_click_pct":"Воронка CR (клики-корзина), %",
    "order_per_cart_pct":"Воронка CR (корзина-заказ), %",
    "order_per_impression_pct":"Воронка CR (показ-заказ), %",
    "buyout_rub_pct":"Выкупаемость факт API, %",
    "stock":"ТМЗ свободный на конец периода, шт",
    "closing_stock":"ТМЗ свободный на конец периода, шт",
    "physical":"ТМЗ на конец периода, шт", "transit":"ТМЗ транзит на конец периода, шт",
}
DERIVED = {
    "units":"продажи до возвратов, шт", "refunds":"возвраты, шт",
    "price":"цена реализации за единицу", "unit_cost":"себестоимость единицы",
    "capital":"стоимость свободного запаса", "gp_less_ads":"ВП за вычетом рекламы",
    "empty_days":"дни без запаса", "zero_stock_days":"дни без запаса",
    "zero_dates":"даты без запаса", "potential_gp_rub":"потенциальная ВП, руб",
    "lag_days":"дней с продажи", "original_sale":"дата исходной продажи",
    "rating":"рейтинг", "rating_start":"начальный рейтинг", "rating_end":"конечный рейтинг",
    "sales_per_impression_pct":"продажи на показ, %", "click_ctr_pct":"клики на показ, %",
    "manager":"условный менеджер", "worst_sku":"Товар_Но с наибольшим снижением ВП",
    "margin0":"исходная ВП на единицу", "dp":"изменение цены", "dc":"изменение себестоимости единицы",
    "gap_mtd":"план ВП минус факт с начала месяца", "revenue_change":"изменение оборота",
    "worst_offer_delta":"минимальное изменение ВП предложения",
    "worst_offer_gp":"минимальная ВП предложения", "delta":"изменение "+GP,
    "days":"загружено дней", "day_count":"загружено дней", "days_loaded":"загружено дней",
    "age":"дней до конца периода", "g":"ID сценария", "week":"период", "week_id":"период",
    "volume":"вклад объёма", "cost":"вклад себестоимости",
}


def field(key):
    table,column = FIELDS[key]
    return f"'{table}'[{column}]"


# Source expressions are assembled only from this fixed set, never from input strings.
DIMENSIONS = {
    field(key):f'{alias}."{FIELDS[key][1]}"'
    for alias,keys in (
        ("t","category plan_name plan_full macro macro_name macro_full sku item_name brand lifecycle"),
        ("a","market channel cab fulfillment"),
        ("w","warehouse"),
    ) for key in keys.split()
}
PLAN_SCOPE = {field(key) for key in "market channel scheme category plan_name plan_full".split()}


def query(rows,dimensions,measures,filters=None):
    """Weekly slice by exact BIM identifiers. Keep plan and sales at their own grains."""
    filters = filters or {}
    channel = field("channel")
    axes = (channel,field("market"),field("scheme"))
    allowed = [triple for triple in COMBINATIONS if all(
        k not in filters or filters[k]==v for k,v in zip(axes,triple))]
    if not allowed:
        raise ValueError("Недопустимое сочетание канала, маркетплейса и схемы работы")
    if channel not in dimensions:
        dimensions = [channel,*dimensions]
    if not measures or not set(measures)<=MEASURES or len(set(measures))!=len(measures):
        raise ValueError("Укажи уникальные имена мер из bim_catalog")
    with_plan = bool(set(measures)&PLAN.keys())
    market = field("market")
    if with_plan and market not in dimensions and market not in filters:
        dimensions = [*dimensions,market]
    scope = set(dimensions)|set(filters)
    if not scope<=DIMENSIONS.keys() or len(set(dimensions))!=len(dimensions) or field("week_start") in scope:
        raise ValueError("Укажи уникальные срезы из bim_catalog")
    if with_plan and scope-PLAN_SCOPE:
        raise ValueError("Дневной план задан по каналу, маркетплейсу, схеме работы и ПЛАН коду. "
                         "У выбранного среза нет отдельного плана и процента выполнения.")
    # Keep the offer_day columns unambiguous in the aggregate expressions.
    expressions = {k:v for group in GROUPS.values() for k,v in group.items()}
    needed = set(measures)-PLAN.keys()
    if "Оборот ВП, %" in measures:
        needed.add("Оборот факт API, руб")
    if "Прибыль валовая ВП, %" in measures:
        needed.add(GP)
    columns = [f'{expressions[k]} AS "{k}"' for k in sorted(needed)]
    dims = [f'{DIMENSIONS[k]} AS "{k}"' for k in dimensions]
    dim_names = [f'"{k}"' for k in dimensions]
    triplets = ",".join("(?,?,?)" for _ in allowed)
    where = f" AND ({','.join(DIMENSIONS[k] for k in axes)}) IN (VALUES {triplets})"
    where += "".join(f" AND {DIMENSIONS[k]}=?" for k in filters if k not in axes)
    join = """JOIN "Справочник товар" t ON t.dim_key=o.item
              JOIN "Справочник кабинеты" a ON a.dim_key=o.acc"""
    if field("warehouse") in scope:
        join += ' JOIN "Справочник склад МП" w ON w.dim_key=o.wh'
    week = field("week_start")
    keys = [f'"{week}"',*dim_names]
    if with_plan:
        columns.append("count(DISTINCT o.g) AS scopes")
    sql = f"""WITH coverage AS (
        SELECT g,(age<7) current_week,count(distinct d) covered
        FROM facts WHERE age BETWEEN 0 AND 13 GROUP BY ALL
    ), totals AS (
        SELECT date_trunc('week',o.d)::DATE AS "{week}", {','.join(dims+columns+['min(covered) AS loaded'])}
        FROM offer_day o JOIN coverage c ON c.g=o.g AND c.current_week=(o.age<7)
        {join} WHERE age BETWEEN 0 AND 13 {where} GROUP BY ALL
    )"""
    args = [v for triple in allowed for v in triple]+[v for k,v in filters.items() if k not in axes]
    source = "totals"
    if with_plan:
        sql += f""", targets AS (
            SELECT date_trunc('week',p.report_date)::DATE AS "{week}",
                   {''.join(s+',' for s in dims)}
                   sum(p.sales_amount) plan_rev,sum(p.gross_profit) plan_gp,
                   count(*) AS plan_rows,
                   count(DISTINCT (p.report_date,p.plan_code,p.source_base_marketplace_name_sales_model_key))
                       FILTER(p.sales_amount IS NOT NULL AND p.gross_profit IS NOT NULL) AS plan_days
            FROM "План продажи МП" p
            JOIN "Справочник товар" t ON t.dim_key=p.plan_code
            JOIN "Справочник кабинеты" a ON a.dim_key=p.source_base_marketplace_name_sales_model_key
            WHERE p.report_date BETWEEN DATE '2026-06-01' AND DATE '2026-06-14' {where}
            GROUP BY ALL)"""
        args = args*2
        source += f" LEFT JOIN targets USING ({','.join(keys)})"
    outputs = []
    for k in measures:
        expr = PLAN.get(k,f'"{k}"')
        if k in PLAN and k.endswith("%"):
            expr = f"IF(loaded=7,{expr},NULL)"
        outputs.append(f'{expr} AS "{k}"')
    if with_plan:
        outputs.append("coalesce(plan_days=7*scopes AND plan_days=plan_rows,false) AS complete_plan")
    result = rows(sql+f""" SELECT {','.join(keys+outputs)}, loaded AS "стенд: загружено дней"
                            FROM {source} ORDER BY {','.join(keys)} LIMIT 501""",args)
    if len(result)>500:
        raise ValueError("Более 500 строк: сузь фильтр")
    if with_plan and not all(r.pop("complete_plan") for r in result):
        raise ValueError("Неполный дневной план или повтор на уровне схемы работы и ПЛАН кода")
    return result


def label(market,category,advanced=False,channel=None,scheme=None):
    scope = f"стенд: портфель {category}" if advanced else f"{field('category')} = P{category}"
    prefix = f"{field('channel')} = {channel} · " if channel else ""
    if scheme:
        scope = f"{field('scheme')} = {scheme} · {scope}"
    return prefix+f"{field('market')} = {market} · {scope}"


def named_row(row,advanced=False):
    """Keep BIM spellings verbatim. Weekly pairs are nested under their period."""
    out = {}
    for key,value in row.items():
        target = out
        if key in MEASURES:
            out[key] = value
            continue
        if key.endswith(("0","1")) and key!="margin0":
            target = out.setdefault("стенд: период "+key[-1],{})
            key = key[:-1]
        if key in ("plan_gp_mtd","plan_revenue_mtd"):
            target = out.setdefault("стенд: с начала месяца",{})
            key = key[:-4]
        if key=="category" and advanced:
            continue  # The legacy scan duplicated g here, not a plan member.
        if key in FIELDS:
            name = field(key)
            if value is not None:
                if key=="promo":
                    value = "Да" if value else "Нет"
                elif key in ("category","cab","brand","sku"):
                    value = {"category":"P","cab":"Кабинет ","brand":"Бренд ","sku":""}[key]+str(value)
        elif key in METRICS:
            name = METRICS[key]
            if key.endswith("_pct") and value is not None:
                value /= 100  # Simulator diagnostics use 0..100, model measures use fractions.
        else:
            name = "стенд: "+DERIVED[key]
        if name in target:
            raise ValueError(f"Повтор имени в срезе: {name}")
        target[name] = value
    return out


def named_finance(finance):
    result = named_row({k:v for k,v in finance.items() if k!="factors"})
    if finance.get("factors") is not None:
        result["стенд: вклады, руб"] = {
            {"volume":"объём","price":"цена","cost":"себестоимость","returns":"возвраты"}[k]:v
            for k,v in finance["factors"].items()}
    return result
