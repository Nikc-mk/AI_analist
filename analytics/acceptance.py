"""Verify the deployed OpenCode profiles and Analytics contract without a model or SSAS call."""
import argparse
import asyncio
import hashlib
import inspect
import json
from pathlib import Path
import subprocess
import sys

from server import Analytics, HERE


ROOT = HERE.parent
ROLES = ("manager","analyst","critic")


def opencode(*args):
    result = subprocess.run(["opencode","--standalone",*args],cwd=ROOT,
                            text=True,capture_output=True,timeout=900)
    if result.returncode:
        raise ValueError(f"OpenCode: ошибка {args[0]} (код {result.returncode})")
    return result.stdout


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def fingerprint(model, service=Analytics):
    """Keep local paths, provider credentials and connection details out of the artifact."""
    provider, sep, name = model.partition("/")
    if not (provider and sep and name):
        raise ValueError("Нужен точный --model provider/model[#variant]")
    connection = {}
    settings = []
    for entry in json.loads(opencode("debug","config")):
        cfg = entry.get("info",{})
        servers = cfg.get("mcp",{}).get("servers",{})
        connection = servers.get("analytics",connection)
        p = cfg.get("providers",{}).get(provider,{})
        m = p.get("models",{}).get(name.split("#")[0],{})
        if m.get("capabilities",{}).get("tools") is False:
            raise ValueError("Для сквозного прогона модель должна поддерживать инструменты")
        if p:
            options = p.get("settings",{})
            settings.append((p.get("package"),p.get("compatibility"),p.get("body"),m,
                             {k:options[k] for k in ("compaction","cache","encoding","transport") if k in options}))
    command = connection.get("command",[])
    if (connection.get("type")!="local" or connection.get("disabled") or
            connection.get("codemode") is not False or
            command!=[sys.executable,str(Path(inspect.getfile(service)).resolve()),"--environment",service.environment]):
        raise ValueError("Проверьте регистрацию analytics через configure.py тем же Python")
    environment = command[3]
    tools = asyncio.run(service(environment).list_tools())
    profiles = {a["id"]:a for a in json.loads(opencode("debug","agents")) if a["id"] in ROLES}
    if set(profiles)!=set(ROLES) or [t.name for t in tools]!=["investigate"]:
        raise ValueError("Неверный комплект рабочих профилей или MCP-инструментов")
    paths = [ROOT/"AGENTS.md", ROOT/".opencode/CONNECTORS.md", HERE/"server.py", HERE/"p1.py", HERE/"scope.py",
             HERE/"requirements.txt", HERE/"acceptance.py", HERE/"weekly.py", HERE/"weekly_dax.py", HERE/"weekly_output.py",
             ROOT/".opencode/plugins/weekly-profit/index.js", ROOT/".opencode/plugins/weekly-profit/bridge.js",
             ROOT/"knowledge/rules.md",
             ROOT/"knowledge/cube_map.md", ROOT/"knowledge/INDEX.md", ROOT/"knowledge/__init__.py",
             ROOT/"knowledge/__main__.py", ROOT/"knowledge/catalog.py",
             ROOT/".opencode/plugins/financial-report/index.js", ROOT/".opencode/plugins/financial-report/report.js"]
    paths.extend((ROOT/"knowledge/cards").glob("*.md"))
    paths.extend(ROOT/f".opencode/agents/{role}.md" for role in ROLES)
    paths.extend(f for f in (ROOT/".opencode/skills").rglob("*")
                 if f.is_file() and "__pycache__" not in f.parts)
    hashes = {str(f.relative_to(ROOT)):hashlib.sha256(f.read_bytes()).hexdigest() for f in paths}
    hashes.update(model=digest([model,settings]),opencode=digest(opencode("--version").strip()),
                  profiles=digest(profiles),mcp=digest([t.model_dump(mode="json") for t in tools]))
    return environment, hashes


def compare(reference, actual):
    changed = sorted(k for k in reference.keys() | actual.keys() if reference.get(k)!=actual.get(k))
    if changed:
        raise ValueError("Расхождение принятого и текущего комплекта: "+", ".join(changed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model",required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline",action="store_true",help="Check local registration without a model call")
    mode.add_argument("--check",type=Path,help="PROD: compare with accepted hashes, no LLM or SSAS call")
    args = parser.parse_args()
    environment, hashes = fingerprint(args.model)
    if args.check:
        if environment!="PROD":
            raise ValueError("Для сравнения требуется окружение PROD")
        reference = json.loads(args.check.read_text())
        if reference.get("test")!="check-A02" or reference.get("channels")!=["CL","ЕКОМ"]:
            raise ValueError("Нет результата сквозной проверки")
        compare(reference["hashes"],hashes)
    print(f"{environment}: комплект {digest(hashes)}")


if __name__=="__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"Проверка не пройдена: {exc}")
