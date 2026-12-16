"""Closed language for publishable observations. No LLM, simulator labels or P1 decisions."""
from math import isclose


# A diagnosis asserts only these observations. Conditions use the source's native grain.
# No price of a group is inferred from its average turnover.
RULES = {
    "normal": ("Нет снижения ВП", "base.gp>="),
    "incomplete": ("Недели несопоставимы", "base.days"),
    "limited": ("Снижение ВП в сокращённой выгрузке, причина неизвестна", "base.gp<"),
    "plan": ("ВП с начала месяца ниже суммы дневных планов", "plan.gp<"),
    "scheme_plan": ("Общий план ВП выполнен, есть отставание по отдельной схеме работы", "plan.gp>="),
    "seasonal": ("Снижение повторяет прошлый год; проверить сезонность", "base.gp< year.gp<"),
    "transfer": ("Встречный рост по другому кабинету того же товара", "cab.cab_gp> cab.same_sku_gp= drivers.focus_gp<"),
    "market_shift": ("Встречный рост на другой площадке по тому же товару", "cab.market_gp> cab.same_sku_gp= drivers.focus_gp<"),
    "cannibalization": ("Снижения и рост предложений компенсируются", "base.gp= drivers.declines> drivers.offsets>"),
    "hidden": ("За ростом категории скрыто локальное снижение", "base.gp> drivers.declines>"),
    "negative": ("Есть предложение с отрицательной ВП", "drivers.min_gp<"),
    "loss_promo": ("Убыточное предложение при включении акции", "terms.promo> drivers.focus_gp< drivers.min_gp<"),
    "returns": ("Увеличились возвраты, отрицательный вклад в ВП", "base.refunds> bridge.returns<"),
    "late_returns": ("Есть возвраты более ранних продаж", "returns.refunds> returns.lag> bridge.returns<"),
    "cost": ("Отрицательный вклад себестоимости", "bridge.cost<"),
    "price": ("Отрицательный вклад цены", "bridge.price<"),
    "price_cost": ("Отрицательные вклады цены и себестоимости", "bridge.price< bridge.cost<"),
    "multiple": ("Отрицательные вклады объёма, цены и себестоимости", "bridge.volume< bridge.price< bridge.cost<"),
    "mix": ("При росте оборота снижение цены перевесило вклад объёма", "base.rev> base.gp< bridge.price< bridge.volume>"),
    "stockout": ("Сокращение продаж при отсутствии свободного запаса", "inventory.empty> funnel.units<"),
    "fbo_gap": ("Нет запаса, встречный рост на другой схеме того же товара", "inventory.empty> cab.scheme_gp> cab.other_units> base.gp<"),
    "rating_drop": ("Снизились рейтинг и переходы; связь требует проверки", "rating.rating< funnel.clicks<"),
    "conversion": ("Продажи на показ снизились у проверенного предложения", "funnel.shows= funnel.units<"),
    "ad_drag": ("Выросли расходы на рекламу, ВП за вычетом рекламы снизилась", "ads.spend> ads.after<"),
    "overstock": ("Выросла стоимость запаса без роста продаж", "inventory.capital> base.units<="),
    "volume": ("Продажи и ВП снизились", "base.units< base.gp<"),
}
NEUTRAL = {"normal","incomplete","seasonal","transfer","market_shift","cannibalization"}

# Audited action/verification templates, separate from assertions about the past.
ACTIONS = {
    "margin": ("Менеджер цен","Проверить порог маржи и протестировать цену на части позиций; сравнить ВП и штуки с контролем."),
    "cost": ("Финансовый аналитик","Сверить себестоимость с документами и датой признания; повторить расчёт всех вкладов."),
    "plan": ("Планирование","Сверить плановые оборот, ассортимент и рентабельность; разделить разрыв на оборот и маржу."),
    "supply": ("Логистика","Сверить доступность по складам, транзит и возможность перераспределения; проверить продажи после пополнения."),
    "stock": ("Логистика","Сопоставить поставки и скорость продаж; проверить сценарий сокращения заказа и стоимость остатка."),
    "refunds": ("Качество","Связать возвраты с датами продаж и кодами причин; сравнить доли по когортам одинакового возраста."),
    "traffic": ("Категорийный менеджер","Проверить первый этап снижения по товарам и изменения карточек; сравнить конверсии с контрольной группой."),
    "reviews": ("Контент","Сверить даты отзывов, рейтинг и переходы с аналогами; проверить динамику кликов на показ."),
    "ads": ("Маркетинг","Сопоставить контрольную группу и кампанию по дополнительной ВП и расходам отдельно."),
    "offset": ("Аналитик","Сверить общий товар и встречные вклады по кабинетам и площадкам; проверять чистый итог."),
    "monitor": ("Аналитик","Проверить следующую закрытую неделю относительно прошлогодней динамики."),
    "data": ("Владелец данных","Сверить журнал загрузки и недостающие срезы; повторить сравнение после подтверждения полноты."),
}
DEFAULT = {
    "plan":"plan", "scheme_plan":"plan", "hidden":"offset","normal":"monitor","seasonal":"monitor",
    "incomplete":"data","limited":"data","returns":"refunds","late_returns":"refunds",
    "rating_drop":"reviews","conversion":"traffic","volume":"traffic","overstock":"stock",
    "stockout":"supply","fbo_gap":"supply","ad_drag":"ads","cost":"cost",
    "transfer":"offset","market_shift":"offset","cannibalization":"offset",
    "price_cost":"cost","multiple":"cost","mix":"margin","price":"margin",
    "loss_promo":"margin","negative":"margin",
}
ALTERNATIVES = {
    "hidden":"margin","stockout":"stock","fbo_gap":"stock","rating_drop":"traffic",
    "multiple":"margin","price_cost":"margin","loss_promo":"cost","negative":"cost",
    "conversion":"reviews","ad_drag":"margin","volume":"offset","mix":"cost",
}


def actions(cause):
    return [DEFAULT[cause]] + ([ALTERNATIVES[cause]] if cause in ALTERNATIVES else [])


def direction(pair):
    a,b = pair
    return "рост" if b>a else "снижение" if b<a else "без изменения"


def pairs(views):
    return {f"{name}.{metric}":p for name,row in views.items() for metric,p in row.items()}


def requirements(cause):
    return [(s.rstrip("<=>"),s[len(s.rstrip("<=>")):]) for s in RULES[cause][1].split()]


def scheme_gaps(facts):
    return {k for k,(plan,actual) in facts.items()
            if k.startswith("plan.") and k.endswith("_gp") and actual<plan}


def baseline(ref,cause,views):
    facts = pairs(views)
    claims = {k:direction(facts[k]) for k,_ in requirements(cause)}
    if cause=="scheme_plan":
        claims.update({k:direction(facts[k]) for k in sorted(scheme_gaps(facts))})
    status = "block" if cause=="incomplete" else "fact" if cause in ("limited","plan","scheme_plan") else "accept"
    return dict(id=ref,cause=cause,problem=cause not in NEUTRAL,status=status,
                claims=claims,action=DEFAULT[cause])


def schema(answer,ref):
    if not isinstance(answer,dict) or set(answer)!={"id","cause","problem","status","claims","action"}:
        return "Нужны только поля id, cause, problem, status, claims, action"
    if answer["id"]!=ref or type(answer["problem"]) is not bool:
        return "Проверь id и логический problem"
    if answer["status"] not in ("accept","fact","block"):
        return "Допустимы accept, fact или block"
    if (not isinstance(answer["cause"],str) or answer["cause"] not in RULES
            or not isinstance(answer["action"],str) or answer["action"] not in ACTIONS):
        return "Выбери код механизма и действия из словарей"
    claims = answer["claims"]
    if not isinstance(claims,dict) or not 1<=len(claims)<=8 or not all(
            isinstance(k,str) and v in ("рост","снижение","без изменения") for k,v in claims.items()):
        return "claims: от одной до восьми пар с направлениями рост, снижение, без изменения"
    return None


def check(ref,views,answer):
    """Recheck directions and all predicates independently from the solver."""
    error = schema(answer,ref)
    if error:
        return [error]
    facts = pairs(views)
    errors = []
    cause = answer["cause"]
    for key,text in answer["claims"].items():
        if key not in facts:
            errors.append("Нет источника "+key)
        elif text != direction(facts[key]):
            errors.append("Направление противоречит "+key)
    for key,op in requirements(cause):
        if key not in facts:
            errors.append("Механизм требует "+key)
            continue
        a,b = facts[key]
        if not {"<":b<a,">":b>a,"=":b==a,"<=":b<=a,">=":b>=a,"":min(a,b)<7}[op]:
            errors.append("Не подтверждается: "+key+op)
    if not any(k in answer["claims"] for k,_ in requirements(cause)):
        errors.append("Нет ссылки на признак механизма")
    if (cause in NEUTRAL) == answer["problem"]:
        errors.append("Признак проблемы противоречит механизму")
    if answer["action"] not in actions(cause):
        errors.append("Действие не относится к механизму")
    if (facts["base.days"] != [7,7]) != (cause=="incomplete") or (answer["status"]=="block") != (cause=="incomplete"):
        errors.append("Проверь сопоставимость недель")
    if ref.startswith("MASK-") != (cause=="limited") or (cause=="limited" and answer["status"]!="fact"):
        errors.append("Сокращённая выгрузка: только наблюдение limited, status=fact")
    if cause=="seasonal" and "year.gp" in facts and "base.gp" in facts:
        a,b = facts["base.gp"]
        c,d = facts["year.gp"]
        if min(a,c)<=0 or not isclose(b/a,d/c,abs_tol=.01):
            errors.append("Не подтверждён прошлогодний темп")
    if cause=="mix" and "bridge.price" in facts and "bridge.volume" in facts:
        if -facts["bridge.price"][1]<=facts["bridge.volume"][1]:
            errors.append("Ценовой эффект не превышает объёмный")
    if cause=="loss_promo" and facts.get("drivers.focus_gp",[0,0])[1]>=0:
        errors.append("Нет убытка акционного предложения")
    if cause in ("stockout","fbo_gap") and facts.get("inventory.stock",[None,None])[1]!=0:
        errors.append("Нет подтверждения нулевого остатка")
    if cause=="conversion" and facts.get("funnel.shows",[0])[0]<=0:
        errors.append("Нет показов для конверсии")
    gaps = scheme_gaps(facts)
    if cause=="scheme_plan" and not gaps.intersection(answer["claims"]):
        errors.append("Нет ссылки на недобор ВП по схеме работы")
    if gaps and not answer["problem"]:
        errors.append("Пропущен разрыв плана ВП по схеме работы")
    if not answer["problem"] and cause!="seasonal" and "plan.gp" in facts:
        plan,actual = facts["plan.gp"]
        if actual < plan:
            errors.append("Пропущен разрыв плана ВП")
    return errors


def statements(ref,views,answer):
    """Only these exact strings can become factual assertions in the letter."""
    errors = check(ref,views,answer)
    if errors:
        raise ValueError("; ".join(errors))
    facts = pairs(views)
    def statement(key):
        a,b = facts[key]
        if key.startswith(("bridge.","declining_bridge.","drivers.")) and key!="drivers.focus_gp" or key=="returns.lag":
            value = f"{b:,}"
        elif key.startswith("plan."):
            value = f"план {a:,}, факт {b:,}"
        else:
            value = f"{direction([a,b])} ({a:,} → {b:,})"
        return f"{ref} · {key}: {value}".replace(","," ")
    return [statement(k) for k in dict.fromkeys([*answer["claims"],*(k for k,_ in requirements(answer["cause"]))])]
