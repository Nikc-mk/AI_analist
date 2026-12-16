"""Synthetic holdout. Only the examiner sees the ledger recipes and labels.

Each recipe states the expected change analytically, independently of the generated
weekly ledger and the solver. Cross 21 primary stories with five economic contexts.
"""
import random

from bim_names import CHANNELS, MATRIX, label


def stories(q, m):
    # Baseline: q units per offer, 4m price, 3m cost, m gross profit per unit.
    # A tuple is (mechanism, problem, expected GP change, changes to observations).
    return [
        ("hidden",True, q*m, dict(q1=q//2,peer=5*q//2)),
        ("negative",True, q*m, dict(cost=5*m,peer=4*q)),
        ("plan",True, q*m, dict(peer=2*q,gap=2*q*m)),
        ("plan",True, 0, dict(gap=q*m,rev_gap=2*q*m)),
        ("returns",True, -q*m//4, dict(q1=5*q//4,refunds=q//2)),
        ("late_returns",True, -q*m//2, dict(refunds=q//2,lag=21,prior=True)),
        ("stockout",True, -q*m, dict(q1=0,out=True,prior=True)),
        ("fbo_gap",True, -q*m//2, dict(q1=0,out=True,peer=3*q//2,scheme="FBS",same=True)),
        ("rating_drop",True, -q*m//4, dict(q1=3*q//4,rating=3.1,clicks=2*q)),
        ("conversion",True, -q*m//2, dict(q1=q//2,carts=q,stock=4*q)),
        ("volume",True, -q*m//2, dict(q1=q//2,shows=10*q,clicks=2*q)),
        ("price",True, -q*m//2, dict(price=7*m//2,stock=4*q)),
        ("cost",True, -q*m//4, dict(cost=7*m//2,q1=3*q//2)),
        ("multiple",True, -3*q*m//4, dict(price=15*m//4,cost=13*m//4,q1=q//2)),
        ("ad_drag",True, q*m//4, dict(q1=5*q//4,ad_growth=q*m)),
        ("overstock",True, 0, dict(stock=9*q)),
        ("transfer",False, 0, dict(q1=q//4,peer=7*q//4,same=True)),
        ("seasonal",False, -q*m//2, dict(q1=q//2,shows=10*q,clicks=2*q,season=True,gap=-q*m//2)),
        ("normal",False, q*m, dict(q1=2*q,ad_growth=q*m//4)),
        ("normal",False, q*m//2, dict(q1=3*q//2,rating=4.2)),
        ("incomplete",False, None, dict(days=6)),
    ]


def context(index,q,m,opts):
    """Competing signals on an independent SKU. The primary GP change remains dominant."""
    if index==0:
        return {},0
    if index==1:
        # A price increase exactly absorbs higher purchasing costs.
        return dict(price=5*m,cost=4*m,stock=q),0
    if index==2:
        # Falling impressions and better conversion, flat orders. Ads get cheaper.
        return dict(shows=12*q,clicks=3*q,ad_growth=-q*m//8),0
    if index==3:
        # A rating shock, increased traffic and depleted safety stock without lost sales.
        return dict(rating=3.0,stock=q//2,shows=28*q,clicks=6*q),0
    # A small offset paid for by a smaller margin per unit. For controls and flat
    # portfolios use a margin-preserving mix shift, avoiding a second target label.
    if opts.get("q1",q)<q and not opts.get("same") and not opts.get("season"):
        return dict(q1=2*q,price=7*m//2+m//16),q*m//8
    return dict(stock=q,price=3*m,cost=2*m,clicks=5*q),0


def generate(seed):
    rng = random.Random(seed)
    tasks = []
    for variant in range(5):
        for index in range(len(stories(4,4))):
            q = 4*rng.randint(10,250)
            m = 16*rng.randint(4,92)
            cause,problem,delta,opts = stories(q,m)[index]
            extra,offset = context(variant,q,m,opts)
            if delta is not None:
                delta += offset
            else:
                # Missing days can occur in either week or both.
                opts["calendar"] = ([7,6],[5,7],[6,6],[7,4],[4,5])[variant]
            tasks.append((q,m,cause,problem,delta,opts,extra))
    rng.shuffle(tasks)
    cases,answers = [],{}
    for n,(q,m,cause,problem,delta,opts,extra) in enumerate(tasks,1):
        channel = rng.choice(CHANNELS)
        market = rng.choice(("OZON","WB","YD"))
        if cause=="fbo_gap":
            channel,market = "ЕКОМ","YD" if market=="YD" else "OZON"
            scheme = "FBO"
        else:
            choices = MATRIX[channel,market]
            scheme = choices[n%len(choices)]
        ref = f"{channel}-X{n:03}"
        item = rng.randrange(1000,9000)
        case = dict(id=ref,channel=channel,label=label(market,n,channel=channel,
                    scheme="FBO+FBS" if cause=="fbo_gap" else scheme),
                    days=opts.get("calendar",[7,7]))
        cases.append(case)
        answers[ref] = dict(cause=cause,problem=problem,delta=delta)
        if delta is None:
            continue
        rows = []
        for k,params in enumerate((opts,dict(q1=opts.get("peer",q)),extra)):
            units = params.get("q1",q)
            price,cost = params.get("price",4*m),params.get("cost",3*m)
            refunds = params.get("refunds",0)
            net = units-refunds
            stock = 0 if params.get("out") else params.get("stock",2*q)
            sku = item if opts.get("same") and k==1 else item+k
            cab = k+1
            current = opts.get("scheme",scheme) if k==1 else scheme
            row = dict(key=f"{market}/{cab}/{current}/{sku}",channel=channel,sku=sku,market=market,
                       scheme=current,cab=cab,
                       units=[q,units],refunds=[0,refunds],price=[4*m,price],unit_cost=[3*m,cost],
                       gp=[q*m,net*(price-cost)],cost=[3*q*m,net*cost],rev=[4*q*m,net*price],
                       shows=[20*q,params.get("shows",20*q)],clicks=[4*q,params.get("clicks",4*q)],
                       carts=[2*q,params.get("carts",2*q)],orders=[q,units],
                       rating=[4.8,params.get("rating",4.8)],stock=[2*q,stock],
                       capital=[6*q*m,stock*cost],empty=[0,7 if params.get("out") else 0],
                       ads=[q*m//4,q*m//4+params.get("ad_growth",0)],promo=[0,0])
            if params.get("lag"):
                row["lag"] = [0,params["lag"]]
            rows.append(row)
        rng.shuffle(rows)
        case["rows"] = rows
        case["gp"] = [sum(r["gp"][j] for r in rows) for j in (0,1)]
        case["year"] = [3*q*m, (5*q*m//2 if opts.get("season") else
                               2*q*m if opts.get("prior") else 3*q*m)]
        # The two-scheme portfolio has independent targets for FBO and FBS.
        targets = {"FBO":2,"FBS":1} if cause=="fbo_gap" else {scheme:3}
        plans = {s:[] for s in targets}
        for base,gap in ((2*q*m,opts.get("gap",0)),(8*q*m,opts.get("rev_gap",0))):
            for s,weight in targets.items():
                whole,remainder = divmod(weight*base+gap,14)
                plans[s].append(sum(whole+(i < remainder) for i in range(14)))
        case["plan_by_scheme"] = plans
        case["plan"] = [sum(pair[k] for pair in plans.values()) for k in (0,1)]
    return cases,answers
