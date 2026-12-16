-- Synthetic offer-day grain. No production rows or connection information.
CREATE VIEW offer_day AS
WITH stages AS (
    SELECT f.*, 'I'||sku item, 'A'||cab acc, 'W'||warehouse wh,
           cab||':'||sku listing,
           impressions//20 demand,
           -- Three controllable bottlenecks: clicks, carts, orders.
           CASE WHEN stock=0 THEN 0
                WHEN sku%3=0 THEN units*6 ELSE demand*6 END visits,
           CASE WHEN stock=0 THEN 0
                WHEN sku%3 IN (0,1) THEN units*3 ELSE demand*3 END baskets,
           units+units//4 created,
           stock+IF(stock>0,2,0) physical,
           IF(stock=0,30,IF(dayofweek(d)=1,units*2,0)) transit,
           -(revenue*0.10)::DECIMAL(18,2) product_fee,
           -units*25 shipping_fee,
           -(revenue*0.015)::DECIMAL(18,2) acquiring_fee,
           -units*3 marketing_fee, -units other_fee
    FROM facts f
)
SELECT *, created*price created_amount, visits//2 ad_clicks, impressions//2 ad_shows,
       baskets//2 ad_carts, created//2 ad_orders, ad_clicks*2 ad_cost
FROM stages;

CREATE VIEW "Календарь" AS
SELECT d "Дата", d datetime_key, year(d) "Год", month(d) "Номер месяца",
       date_trunc('month',d) "Начало Месяца", isodow(d) "День недели номер",
       date_trunc('week',d) "Начало недели ISO", d-364 "Дата ПГ неделя"
FROM calendar;

-- Dedicated dimension members for plans prevent fan-out to individual products/accounts.
CREATE VIEW "Справочник товар" AS
WITH members AS (
SELECT 'I'||sku dim_key, sku::VARCHAR "Товар_Но", 'Товар '||sku "Наименование товара",
       'Бренд '||brand "Бренд", 'P'||category "ПЛАН код", 'M'||((category+1)//2) "МАКРО код",
       CASE WHEN pos>95 THEN 'Вывод' WHEN pos>90 THEN 'Новинка' ELSE 'Активный' END "Жизненный цикл"
FROM catalog
UNION ALL SELECT DISTINCT 'P'||category,NULL,NULL,NULL,'P'||category,'M'||((category+1)//2),NULL FROM catalog
)
SELECT *, 'План '||"ПЛАН код" AS "ПЛАН название",
       'Макро '||"МАКРО код" AS "МАКРО название",
       "ПЛАН название"||' ('||"ПЛАН код"||')' AS "ПЛАН название (ПЛАН код)",
       "МАКРО название"||' ('||"МАКРО код"||')' AS "МАКРО название (МАКРО код)"
FROM members;

CREATE VIEW "Справочник кабинеты" AS
SELECT DISTINCT 'A'||cab dim_key, market "Маркетплейс", 'Кабинет '||cab "Кабинет",
       fulfillment "Схема работы", channel "Канал"
FROM sales JOIN segments USING(g)
UNION ALL SELECT DISTINCT 'MP:'||market||':'||channel||':'||scheme,market,NULL,scheme,channel FROM segments;

CREATE VIEW "Справочник склад МП" AS
SELECT DISTINCT 'W'||warehouse dim_key, warehouse "Код склада", 'Склад '||warehouse "Склад",
       cab "Код складского кластера", 'Кластер '||cab "Складской кластер" FROM sales;

CREATE VIEW "Справочник МП SKU" AS
SELECT listing dim_key, listing sku, item."Товар_Но", 'Кабинет '||cab "Кабинет",
       fulfillment "Схема работы", IF(o.sku%7=0,'Да','Нет') "Участвует в акции МП",
       'Активна' "Статус карточки", price "Текущая цена", 4+o.sku%10/10 "Рейтинг по отзывам"
FROM offer_day o JOIN "Справочник товар" item ON item.dim_key=o.item
QUALIFY row_number() OVER (PARTITION BY listing ORDER BY d DESC)=1;

CREATE VIEW "Продажи" AS
SELECT d posting_date,acc mp_acc_key,item item_no,wh mp_wh_key,listing mp_cluster_key,
       'Учтенный' order_type,IF(signum=1,'Продажа','Возврат') operation,
       IF(signum=1,units,-refunds) sales_qty, sales_qty*price sales_amount,
       sales_qty*unit_cost cost_amount, sales_amount-cost_amount profit_amount,
       -(sales_amount*0.10)::DECIMAL(18,2) product_commission,
       -(sales_amount*0.015)::DECIMAL(18,2) acquiring_commission,
       IF(signum=1,shipping_fee,0) logistics_commission,
       IF(signum=1,marketing_fee,0) marketing_commission, IF(signum=1,other_fee,0) other_commissions
FROM offer_day CROSS JOIN (VALUES (1),(-1)) v(signum) WHERE signum=1 OR refunds>0;

CREATE VIEW "Продажи учтенные" AS
SELECT d posting_date,acc mp_acc_key,item item_no,qty sales_qty,revenue sales_amount,
       cogs cost_amount,gp profit_amount FROM offer_day;

CREATE VIEW "План продажи МП" AS
SELECT d report_date,'MP:'||market||':'||channel||':'||scheme source_base_marketplace_name_sales_model_key,
       'P'||category plan_code,plan_revenue sales_amount,plan_gp gross_profit
FROM plans JOIN segments USING(g);

CREATE VIEW "Остатки" AS
SELECT d posting_date,acc mp_acc_key,item item_no,wh mp_wh_key,stock available_stock_qty,
       physical stock_qty,transit transit_stock_qty,stock*unit_cost available_cost_amount,
       physical*unit_cost cost_amount,transit*unit_cost transit_stock_cost_amount FROM offer_day;

CREATE VIEW "Воронка общая МП" AS
SELECT d posting_date,acc mp_acc_key,item item_no,listing mp_sku,impressions shows,visits clicks,
       baskets carts,created order_qty,created_amount order_amount,created-units cancelation_qty,
       units delivered_qty,units*price delivered_amount FROM offer_day;

CREATE VIEW "Рекламные кампании МП" AS
SELECT d posting_date,acc mp_acc_key,item item_no,'RK:'||cab||':'||brand "Рекламная кампания ID",
       ad_shows shows,ad_clicks clicks,ad_carts cart_qty,ad_orders orders_qty,
       ad_orders*price sales_amount,ad_cost costs_w_VAT FROM offer_day;

CREATE VIEW vars AS
SELECT max(d) max_d_tmz_MP,min(d) min_d_tmz_MP,max(d) max_d_SALES_MP,min(d) min_d_SALES_MP FROM sales;

CREATE VIEW "CG_Продажи - склад кластер" AS
SELECT * FROM (VALUES ('Склад'),('Кластер')) t("Продажи - переключатель склад/кластер");
