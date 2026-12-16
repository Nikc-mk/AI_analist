"""Register one explicit Analytics environment on OpenCode V2."""
import argparse
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
p = argparse.ArgumentParser()
p.add_argument("--environment",required=True,choices=("TEST","PROD"))
p.add_argument("--analytics-only",action="store_true",help="Only update the analytics MCP server")
p.add_argument("--powerbi", type=Path, help="Optional path to the Power BI Authoring executable")
p.add_argument("--host", help="Allowed SSAS hostname, without instance or credentials")
args = p.parse_args()
mark = shutil.which("markitdown-mcp")
if args.analytics_only and (args.powerbi or args.host):
    p.error("--analytics-only cannot configure Power BI")
if not args.analytics_only and not mark:
    p.error("Install markitdown-mcp first")
if args.powerbi and not args.powerbi.is_file():
    p.error("Power BI executable not found")
if args.host and not args.powerbi:
    p.error("--host requires --powerbi")

def local(*command):
    return {"type":"local","command":list(map(str, command)), "codemode":False}

path = ROOT/"opencode.json"
cfg = json.loads(path.read_text()) if path.exists() else {"$schema":"https://opencode.ai/config.json"}
servers = cfg.setdefault("mcp",{}).setdefault("servers",{})
servers["analytics"] = local(sys.executable, ROOT/"analytics/server.py", "--environment", args.environment)
if not args.analytics_only:
    servers["learn"] = {"type":"remote","url":"https://learn.microsoft.com/api/mcp","oauth":False,"codemode":False}
    servers["markitdown"] = local(mark)
if args.powerbi:
    powerbi = local(args.powerbi.resolve(),"--start","--readonly","--compatibility","Full")
    powerbi["cwd"] = str(args.powerbi.resolve().parent)
    if args.host:
        powerbi["environment"] = {"PBI_MODELING_MCP_ALLOWED_CONNECTION_HOSTS":args.host}
    servers["powerbi"] = powerbi
servers["analytics"]["timeout"] = {"execution":120000}
path.write_text(json.dumps(cfg,indent=2,ensure_ascii=False)+"\n")
print(f"Analytics: {args.environment} ({path})")
