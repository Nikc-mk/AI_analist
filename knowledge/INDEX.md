# База знаний корпоративного куба МП

Только чтение. Перед выбором мер проверь [правила](rules.md) и [допуск](cube_map.md).
Для каждого канала и площадки отдельно выбери все строки своей темы и `*`. В границах `*` означает любое допустимое значение. Без заданной схемы учти все разрешённые схемы этой пары. Прочти соответствующие `knowledge/cards/<ID>.md` по ссылкам, начиная с critical. При смене темы или среза повтори подбор.

confirmed — подтверждено владельцем, verified — сверено на данных, detected — наблюдение по метаданным, требующее проверки на сервере. При противоречии укажи ID и ограничь спорный вывод. Новые факты не записывай.

profit — валовая прибыль, маржа, МАКРО · sales — продажи, оборот · planning — план-факт · inventory — ТМЗ, дефицит, упущенная валовая прибыль · advertising — реклама, ДРР · buyout — выкупаемость · funnel — воронка, корзина · sku — товар и SKU площадки

| ID | Темы | Канал | Площадка | Схема | Приоритет | Статус |
|---|---|---|---|---|---|---|
| [ADS-02](cards/ADS-02.md) | advertising | * | * | * | critical | confirmed |
| [CL-YD-001](cards/CL-YD-001.md) | profit, sales, advertising, buyout, funnel | CL | YD | * | critical | confirmed |
| [DAX-001](cards/DAX-001.md) | funnel | * | * | * | critical | detected |
| [ECOM-YD-001](cards/ECOM-YD-001.md) | profit, sales, funnel, advertising, sku | ЕКОМ | YD | * | critical | confirmed |
| [GP-01](cards/GP-01.md) | profit, sales, planning, advertising | * | * | * | critical | confirmed |
| [MP-01](cards/MP-01.md) | * | * | * | * | critical | confirmed |
| [PLAN-01](cards/PLAN-01.md) | planning | * | * | * | critical | confirmed |
| [SALES-01](cards/SALES-01.md) | profit, sales, planning, buyout, advertising | * | * | * | critical | confirmed |
| [TMZ-01](cards/TMZ-01.md) | inventory, profit, sales | * | * | * | critical | confirmed |
| [WEEK-01](cards/WEEK-01.md) | sales, funnel, buyout | * | * | * | critical | confirmed |
| [ADS-01](cards/ADS-01.md) | advertising | * | * | * | normal | detected |
| [ECOM-01](cards/ECOM-01.md) | * | ЕКОМ | * | * | normal | confirmed |
| [FBO-01](cards/FBO-01.md) | inventory | * | * | FBO | normal | detected |
| [FUN-01](cards/FUN-01.md) | buyout, funnel, advertising | * | * | * | normal | detected |
| [FUN-02](cards/FUN-02.md) | buyout, funnel, advertising | * | * | * | normal | detected |
| [SKU-01](cards/SKU-01.md) | sku | * | * | * | normal | detected |
