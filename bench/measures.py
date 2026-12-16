"""Restricted DuckDB equivalents for selected BIM measures. Ratios are fractions."""
from decimal import Decimal

SALES = {
    "Оборот факт API, руб":"sum(revenue)",
    "Оборот факт API, шт":"sum(qty)",
    "Себестоимость факт API, руб":"sum(cogs)",
    "Прибыль валовая факт API, руб":"sum(gp)",
    "Наценка API, %":"sum(gp)/nullif(sum(cogs),0)",
    "Себестоимость факт среднедневная API, руб":"sum(cogs)/7",
    "Ассортимент продаваемый":"count(distinct sku)",
    "Комиссия за логистику":"sum(shipping_fee)",
    "Товарная комиссия":"sum(product_fee)",
    "Эквайринг":"sum(acquiring_fee)",
    "Маркетинг комиссия":"sum(marketing_fee)",
    "Прочие комисии":"sum(other_fee)",
    "Комиссия тотал":"sum(product_fee+shipping_fee+acquiring_fee+marketing_fee+other_fee)",
    "Комиссия тотал, %":"-sum(product_fee+shipping_fee+acquiring_fee+marketing_fee+other_fee)/nullif(sum(revenue),0)",
    "Комиссия за логистику, %":"sum(shipping_fee)/nullif(sum(revenue),0)",
    "Эквайринг, %":"sum(acquiring_fee)/nullif(sum(revenue),0)",
    "Товарная комиссия, %":"sum(product_fee)/nullif(sum(revenue),0)",
    "Прочие комиссии, %":"sum(other_fee)/nullif(sum(revenue),0)",
    "Маркетинговая комиссия, %":"sum(marketing_fee)/nullif(sum(revenue),0)",
    "Прибыль валовая факт с учетом комиссий, руб":
        "sum(gp+product_fee+shipping_fee+acquiring_fee+marketing_fee+other_fee)",
}
FUNNEL = {
    "Воронка показы":"sum(impressions)",
    "Переходы в карточку":"sum(visits)",
    "Добавили в корзину":"sum(baskets)",
    "Оборот созданный API, шт":"sum(created)",
    "Оборот созданный API, руб":"sum(created_amount)",
    "Оборот доставлено API, шт":"sum(units)",
    "Оборот доставлено API, руб":"sum(units*price)",
    "Выкупаемость факт API, %":"sum(revenue)/nullif(sum(created_amount),0)",
    "Воронка CTR, %":"sum(baskets)/nullif(sum(impressions),0)",
    "Воронка конверсия в корзину, %":"sum(baskets)/nullif(sum(visits),0)",
    "Воронка CR (показ-заказ), %":"sum(created)/nullif(sum(impressions),0)",
    "Воронка CR (клики-заказ), %":"sum(created)/nullif(sum(visits),0)",
    "Воронка CR (клики-корзина), %":"sum(baskets)/nullif(sum(visits),0)",
    "Воронка CR (корзина-заказ), %":"sum(created)/nullif(sum(baskets),0)",
}
ADS = {
    "Показы по РК":"sum(ad_shows)",
    "Клики по РК":"sum(ad_clicks)",
    "Положили в корзину по РК":"sum(ad_carts)",
    "Расходы по РК":"sum(ad_cost)",
    "Оборот созданный по РК, шт":"sum(ad_orders)",
    "Оборот созданный по РК, руб":"sum(ad_orders*price)",
    "CTR по РК, %":"sum(ad_clicks)/nullif(sum(ad_shows),0)",
    "Конверсия в корзину по РК, %":"sum(ad_carts)/nullif(sum(ad_shows),0)",
    "CR по РК (показ-заказ), %":"sum(ad_orders)/nullif(sum(ad_shows),0)",
    "CR по РК (клики-заказ), %":"sum(ad_orders)/nullif(sum(ad_clicks),0)",
    "CR по РК (клики-корзина), %":"sum(ad_carts)/nullif(sum(ad_clicks),0)",
    "CR по РК (корзина-заказ), %":"sum(ad_orders)/nullif(sum(ad_carts),0)",
    "Конверсия в заказ по РК, %":"sum(ad_orders)/nullif(sum(ad_carts),0)",
    "CPO по РК, %":"sum(ad_cost)/nullif(sum(ad_orders*price),0)",
    "ROAS, руб":"sum(ad_orders*price)/nullif(sum(ad_cost),0)",
    "ROMI, %":"sum(ad_orders*price-ad_cost)/nullif(sum(ad_cost),0)",
    "CPM по РК , руб":"1000*sum(ad_cost)/nullif(sum(ad_shows),0)",
    "CPC по РК, руб":"sum(ad_cost)/nullif(sum(ad_clicks),0)",
    "Ассортимент продвигаемый в РК":"count(distinct sku)",
}
STOCK = {
    "ТМЗ свободный на конец периода, шт":"sum(stock) FILTER(age IN (0,7))",
    "ТМЗ на конец периода, шт":"sum(physical) FILTER(age IN (0,7))",
    "ТМЗ транзит на конец периода, шт":"sum(transit) FILTER(age IN (0,7))",
    "ТМЗ на конец периода":"sum(physical*unit_cost) FILTER(age IN (0,7))",
    "ТМЗ транзит на конец периода":"sum(transit*unit_cost) FILTER(age IN (0,7))",
    "ТМЗ среднедневной, шт":"sum(physical)/7",
    "ТМЗ среднедневной":"sum(physical*unit_cost)/7",
    "Оборачиваемость факт":"sum(physical*unit_cost)/nullif(sum(cogs) FILTER(fulfillment='FBO'),0)",
}
PLAN = {
    "Оборот план, руб":"plan_rev",
    "Прибыль валовая план, руб":"plan_gp",
    "Оборот ВП, %":'IF(plan_rev>0,"Оборот факт API, руб"/plan_rev,NULL)',
    "Прибыль валовая ВП, %":'IF(plan_gp>0,"Прибыль валовая факт API, руб"/plan_gp,NULL)',
}
GROUPS = {"finance":SALES,"traffic":FUNNEL,"ads":ADS,"balance":STOCK}


def weekly(rows, g, sku, view, cab=0, brand=0):
    fields = GROUPS[view]
    aggregates = ", ".join(f'{expr} AS "{name}"' for name,expr in fields.items())
    query = f"""
        SELECT (age<7)::INT week_id, count(distinct d) days_loaded, {aggregates}
        FROM offer_day WHERE g=? AND age BETWEEN 0 AND 13
          AND (?=0 OR sku=?) AND (?=0 OR cab=?) AND (?=0 OR brand=?)
        GROUP BY week_id
    """
    params = [g,sku,sku,cab,cab,brand,brand]
    if view=="finance":
        plans = ", ".join(f'{expr} AS "{name}"' for name,expr in PLAN.items())
        query = f"""
            WITH totals AS ({query}), targets AS (
                SELECT (d>=DATE '2026-06-08')::INT week_id, sum(plan_gp) plan_gp,
                       sum(plan_revenue) plan_rev FROM plans
                WHERE g=? AND d BETWEEN DATE '2026-06-01' AND DATE '2026-06-14' AND ?
                GROUP BY week_id HAVING count(*)=7 AND count(DISTINCT d)=7
                    AND count(plan_gp)=7 AND count(plan_revenue)=7
            )
            SELECT totals.*, {plans} FROM totals LEFT JOIN targets USING(week_id)
        """
        params += [g,not (sku or cab or brand)]
    result = rows(query+" ORDER BY week_id",params)
    if len(result)!=2 or any(r["days_loaded"]!=7 for r in result):
        raise ValueError("Нет двух полных недель на выбранном срезе")
    return [{k:float(v) if isinstance(v,Decimal) else v for k,v in row.items()} for row in result]
