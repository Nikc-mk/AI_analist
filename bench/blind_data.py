"""Isolated seed builds and deterministic provenance for the blind exam."""
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile

import duckdb
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import run


def build(root,seed):
    for name in ("generate.py","advanced.py","server.py","cube.sql","measures.py","bim_names.py"):
        shutil.copy(run.ROOT/name,root)
    (root/"analytics").mkdir()
    for name in ("__init__.py","scope.py"):
        shutil.copy(run.ROOT.parent/"analytics"/name,root/"analytics")
    subprocess.run([sys.executable,"generate.py",str(seed)],cwd=root,check=True)
    # Change monetary magnitudes per portfolio, keeping both periods and the plan comparable.
    rng = random.Random(seed+1000)
    scales = {g:rng.randint(1,5) for g in range(1,41)}
    with duckdb.connect(str(root/"private/shop.duckdb")) as db:
        db.execute("CREATE TEMP TABLE scale(g INT,k INT)")
        db.executemany("INSERT INTO scale VALUES (?,?)",list(scales.items()))
        for table,cols in (("sales","price unit_cost revenue cogs"),("plans","plan_gp plan_revenue"),
                           ("experiments","price unit_cost ad_spend")):
            updates = ",".join(f"{c}={c}*k" for c in cols.split())
            db.execute(f"UPDATE {table} SET {updates} FROM scale WHERE {table}.g=scale.g")
    key = json.loads((root/"private/answers.json").read_text())
    return key["answers"]|key["advanced"],scales


class Facts:
    """Every visible pair points to the exact two source cells, including nulls."""
    def __init__(self):
        self.raw = {}
        self.refs = {}

    def add(self,name,source,i,j,fields):
        for label,cols in fields.items():
            left,right = cols if isinstance(cols,tuple) else (cols,cols)
            self.refs[name+"."+label] = [[source,i,left],[source,j,right]]

    def export(self):
        return {k:[self.raw[s]["rows"][i][col] for s,i,col in pair] for k,pair in self.refs.items()}


async def collect(call,g,scan):
    f = Facts()
    f.raw["scan"] = dict(tool="scan",args={"complex_cases":g>30},rows=scan)
    idx = next(i for i,r in enumerate(scan) if r["g"]==g)
    f.add("all","scan",idx,idx,{"gp":("gp0","gp1")})
    async def get(view,sku=0):
        args = dict(g=g,view=view,sku=sku)
        data = await call("detail",**args)
        f.raw[view] = dict(tool="detail",args=args,rows=data)
        return data
    summary = await get("summary")
    if g>30:
        if len(summary)!=4 or any(row["days_loaded"]!=7 for row in summary):
            raise ValueError(f"Неполная история предложений: {g}")
        f.add("all","summary",0,1,{"days":"days_loaded"})
        for i in (0,2):
            r = summary[i]
            name = f"{r['market']}_{r['scheme']}_{r['sku']}"
            fields = "units price unit_cost refunds lag_days gp ads closing_stock capital empty_days promo rating_start rating_end shows clicks orders"
            f.add(name,"summary",i,i+1,{k:k for k in fields.split()})
        return f
    basic = "units refunds revenue cogs stock impressions days"
    f.add("all","summary",0,0,{k:(k+"0",k+"1") for k in basic.split()})
    if summary[0]["days1"]!=7:
        return f
    await get("finance")
    f.add("all","finance",0,1,{"plan_gp":"Прибыль валовая план, руб"})
    await get("year")
    f.add("prior_year","year",0,0,{"gp":("gp0","gp1")})
    drivers = await get("drivers")
    if not drivers:
        return f
    sku = drivers[0]["worst_sku"]
    await get("funnel",sku)
    await get("inventory",sku)
    name = f"sku{sku}"
    f.add(name,"funnel",0,1,{k:k for k in "impressions clicks carts orders units refunds gp".split()})
    f.add(name,"inventory",0,1,{"empty_days":"zero_stock_days"})
    cabs = await get("cab",sku)
    for i,cab in enumerate(cabs):
        f.add(name+"_cab"+str(cab["cab"]),"cab",i,i,{"gp":("gp0","gp1")})
    # Use the underlying price/COGS, not the net ASP of a changing mix.
    await get("terms",sku)
    f.add(name+"_cab"+str(f.raw["terms"]["rows"][0]["cab"]),"terms",0,1,
          {"price":"price","unit_cost":"unit_cost"})
    return f


async def prepare(seed):
    rng = random.Random(seed)
    records = []
    with tempfile.TemporaryDirectory(prefix="analyst-") as directory:
        root = Path(directory)
        keys,scales = build(root,seed)
        params = StdioServerParameters(command=sys.executable,args=[str(root/"server.py")])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            async def call(tool,**args):
                result = await client.call_tool(tool,args)
                if result.isError:
                    raise ValueError(str(result.content)[:300])
                return result.structuredContent["result"]
            for advanced in (False,True):
                scan = await call("scan",complex_cases=advanced)
                signals = scan if advanced else run.basic_signals(scan,False)
                for signal in signals:
                    g = signal["g"]
                    gold = keys.get(str(g),dict(cause="normal",delta=0,problem=False))
                    f = await collect(call,g,scan)
                    delta = None if gold["delta"] is None else gold["delta"]*scales[g]
                    pair = f.export()["all.gp"]
                    if delta is not None and pair[1]-pair[0]!=delta:
                        raise ValueError("Невязка контрольного итога")
                    records.append(dict(cause=gold["cause"],delta=delta,problem=gold["problem"],
                                        raw=f.raw,refs=f.refs))
    append_controls(records,rng)
    rng.shuffle(records)
    if len(records)!=25:
        raise ValueError("Ожидалось 25 ситуаций")
    for i,r in enumerate(records):
        r["id"] = f"C{i+1:02}"
    return records


def append_controls(records,rng):
    # Matched information-loss controls: same underlying ledger, masked observations.
    # Obscure identities and change magnitudes so complete cases cannot be used as keys.
    missing = {
        "stockout":("availability","units impressions"),
        "multiple":("unit_economics","units gp"),
        "late_returns":("return_origin","units refunds gp"),
        "ad_drag":("attribution","ads gp"),
    }
    for origin,(label,fields) in missing.items():
        src = next(r for r in records if r["cause"]==origin)
        visible = Facts()
        factor = rng.randint(6,12)
        values = Facts()
        values.raw,values.refs = src["raw"],src["refs"]
        rows = [{"days":days} for days in values.export()["all.days"]]
        scope = next(k.split(".")[0] for k in values.refs if k.startswith(("sku","WB_")) and "_cab" not in k)
        for key,pair in values.export().items():
            prefix,field = key.split(".")
            if prefix==scope and field in fields.split():
                for i,x in enumerate(pair):
                    rows[i][field] = x*factor
        # A single-offer extract; no inherited portfolio totals or hidden records.
        if "gp" not in rows[0]:
            for i,x in enumerate(values.export()[scope+".gp"]):
                rows[i]["gp"] = x*factor
        visible.raw["extract"] = dict(tool="masked_extract",args={"scale":factor},rows=rows)
        visible.add("all","extract",0,1,{k:k for k in rows[0]})
        records.append(dict(cause=label,delta=rows[1]["gp"]-rows[0]["gp"],problem=True,
                            raw=visible.raw,refs=visible.refs))
