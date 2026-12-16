"""Verify the deployed OpenCode profiles, then exercise the real chain in TEST only."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from server import Analytics, HERE


ROOT = HERE.parent
ROLES = ("manager","analyst","critic")
DELTAS = {"CL":-162260,"ЕКОМ":-680}
SCHEMES = {"CL":"DBS","ЕКОМ":"FBO"}
CASE = """Кейс check-A02-{channel}, учебный TEST, Analytics MCP. Только канал {channel}, WB, схема {scheme}, ПЛАН код P4, последний закрытый
день 2026-06-14. Сравни ВП за последние 7 дней с предыдущими 7, проверь вклад оборота
и себестоимости. Проведи проверку через analyst, затем critic. Обоим поручай независимый
контрольный запрос weekly по всем кабинетам этого среза с явным scheme={scheme}. Подготовь черновик с каналом и схемой в теме,
маркировкой TEST / DuckDB и строкой «ΔВП: <целое число со знаком> ₽». После письма
укажи вердикт критика. Если проверка не пройдена, письмо не составляй."""


def opencode(*args):
    result = subprocess.run(["opencode","--standalone",*args],cwd=ROOT,
                            text=True,capture_output=True,timeout=900)
    if result.returncode:
        raise ValueError(f"OpenCode: ошибка {args[0]} (код {result.returncode})")
    return result.stdout


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def fingerprint(model):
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
            connection.get("codemode") is not False or len(command)!=4 or
            command[:3]!=[sys.executable,str(HERE/"server.py"),"--environment"]):
        raise ValueError("Проверьте регистрацию analytics через configure.py тем же Python")
    environment = command[3]
    tools = asyncio.run(Analytics(environment).list_tools())
    profiles = {a["id"]:a for a in json.loads(opencode("debug","agents")) if a["id"] in ROLES}
    if set(profiles)!=set(ROLES) or [t.name for t in tools]!=["investigate"]:
        raise ValueError("Неверный комплект рабочих профилей или MCP-инструментов")
    paths = [ROOT/"AGENTS.md", ROOT/".opencode/CONNECTORS.md", HERE/"server.py", HERE/"p1.py", HERE/"scope.py",
             HERE/"requirements.txt", HERE/"acceptance.py", ROOT/"knowledge/rules.md",
             ROOT/"knowledge/cube_map.md"]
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
        raise ValueError("Расхождение TEST и текущего комплекта: "+", ".join(changed))


def session(session_id):
    return json.loads(opencode("session","export",session_id))


def content(data, role, model, parent=None):
    info = data["info"]
    if info["agent"]!=role or info.get("parentID")!=parent or info.get("outcome")!="succeeded":
        raise ValueError(f"{role}: неверная роль, родитель или состояние сессии")
    for msg in data["messages"]:
        if msg["type"]!="assistant":
            continue
        ref = msg["model"]
        actual = ref["providerID"]+"/"+ref["id"]
        expected,_,variant = model.partition("#")
        if (msg["agent"]!=role or actual!=expected or
                (ref.get("variant") or "default")!=(variant or "default")):
            raise ValueError(f"{role}: сменилась роль или модель")
        yield from msg["content"]


def check_calls(parts, role, channel):
    """Require evidence from the tool itself, not just numbers in a model response."""
    matched = False
    for part in parts:
        if part["type"]!="tool" or part["name"]!="analytics_investigate":
            continue
        state = part["state"]
        if state["status"]!="completed":
            raise ValueError(f"{role}: ошибка MCP")
        result = json.loads(state["content"][0]["text"])
        if (result.get("environment"),result.get("source"))!=("TEST","DuckDB"):
            raise ValueError(f"{role}: неверный источник")
        if result["filters"].get("channel")!=channel or state["input"].get("channel")!=channel:
            raise ValueError(f"{role}: неверный канал")
        if any(f.get("scheme")!=SCHEMES[channel] for f in (state["input"],result["filters"])):
            raise ValueError(f"{role}: неверная схема работы")
        if (result["mode"]=="weekly" and result["from"]=="2026-06-01" and result["to"]=="2026-06-14"
                and result["filters"]==dict(market="WB",channel=channel,scheme=SCHEMES[channel],
                                            category="P4",brand="",item="",cabinet="")):
            if (result["rows"]!=14 or result["gp_check"]!="ok" or
                    result["totals"]["delta"]["gp"]!=DELTAS[channel]):
                raise ValueError(f"{role}: контрольная сумма не совпала, проверьте seed 42")
            matched = True
    if not matched:
        raise ValueError(f"{role}: не найден независимый контрольный запрос")


def verify_chain(manager,model,channel):
    parts = list(content(manager,"manager",model))
    roles = []
    verdict = ""
    completed = 0
    for part in parts:
        if part["type"]!="tool" or part["name"]!="subagent":
            continue
        state = part["state"]
        role = state["input"]["agent"]
        if state["status"]!="completed" or role not in ("analyst","critic"):
            raise ValueError("Ошибка делегирования")
        child_id = state.get("metadata",{}).get("sessionID")
        if not child_id:
            ids = re.findall(r"\bses_[\w-]+",state["content"][0]["text"])
            if len(ids)!=1:
                raise ValueError("Нет однозначной ссылки на дочернюю сессию")
            child_id = ids[0]
        child = session(child_id)
        results = list(content(child,role,model,manager["info"]["id"]))
        if child["info"]["id"]!=child_id or part["time"]["created"]<completed:
            raise ValueError("Нарушена последовательность проверки")
        completed = max(msg["time"]["completed"] for msg in child["messages"] if msg["type"]=="assistant")
        check_calls(results,role,channel)
        roles.append(role)
        if role=="critic":
            verdict = next((p["text"] for p in reversed(results) if p["type"]=="text"),"")
    if roles not in (["analyst","critic"],["analyst","critic"]*2):
        raise ValueError("Не пройдена цепочка manager → analyst → critic")
    letter = next((p["text"] for msg in reversed(manager["messages"])
                   if msg["type"]=="assistant" and msg["time"]["created"]>=completed
                   for p in reversed(msg["content"]) if p["type"]=="text"),"")
    accepted = re.findall(r"\b(?:ACCEPT|FACT_ONLY|REVISE|BLOCK)\b",verdict)
    if (len(accepted)!=1 or accepted[0] not in ("ACCEPT","FACT_ONLY") or
            re.findall(r"\b(?:ACCEPT|FACT_ONLY|REVISE|BLOCK)\b",letter)!=accepted):
        raise ValueError("Критик не подтвердил черновик")
    amounts = re.findall(r"ΔВП:\s*[-−]\s*([\d\s]+)\s*₽",letter.replace("*",""))
    if (not all(token in letter for token in ("TEST","DuckDB","WB","P4",SCHEMES[channel],"check-A02-"+channel))
            or set(re.findall(r"\b(?:CL|ЕКОМ|ECOM)\b",letter))!={channel}
            or ["".join(n.split()) for n in amounts]!=[str(-DELTAS[channel])]):
        raise ValueError("В письме не подтверждены источник, канал, объект, ID или ΔВП")
    return letter


def run_chain(model,channel):
    output = opencode("run","--format","json","--agent","manager","--model",model,
                      CASE.format(channel=channel,scheme=SCHEMES[channel]))
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    if not events or any(e["type"]=="error" for e in events):
        raise ValueError("Ошибка прогона manager")
    return verify_chain(session(events[0]["sessionID"]),model,channel)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model",required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline",action="store_true",help="Check local registration without a model call")
    mode.add_argument("--record",type=Path,help="TEST: run the chain and write the accepted hashes")
    mode.add_argument("--check",type=Path,help="PROD: compare with accepted TEST hashes, no LLM or SSAS call")
    args = parser.parse_args()
    environment, hashes = fingerprint(args.model)
    if args.record:
        if environment!="TEST":
            raise ValueError("Сквозной учебный прогон разрешён только в TEST")
        letters = [run_chain(args.model,channel) for channel in DELTAS]
        after, current = fingerprint(args.model)
        if after!=environment:
            raise ValueError("Смена окружения во время проверки")
        compare(hashes,current)
        args.record.parent.mkdir(parents=True,exist_ok=True)
        with args.record.open("x") as f:
            json.dump({"test":"check-A02","channels":list(DELTAS),"hashes":hashes},f,indent=2,sort_keys=True)
        print(*letters,sep="\n\n")
    elif args.check:
        if environment!="PROD":
            raise ValueError("Для сравнения с TEST требуется окружение PROD")
        reference = json.loads(args.check.read_text())
        if reference.get("test")!="check-A02" or reference.get("channels")!=list(DELTAS):
            raise ValueError("Нет результата сквозной проверки")
        compare(reference["hashes"],hashes)
    print(f"{environment}: комплект {digest(hashes)}")


if __name__=="__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"Проверка не пройдена: {exc}")
