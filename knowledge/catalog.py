"""Local BIM audit: return a technical index, never edit business cards."""
import argparse
import json
from pathlib import Path
import re

from . import active, load


def _measures(text):
    # Redacted exports can have invalid JSON before tables. Decode just this array.
    matches = list(re.finditer(r'(?:^|[{,])\s*"tables"\s*:\s*(?=\[)', text, re.MULTILINE))
    if len(matches) != 1:
        raise ValueError("Не найден однозначный массив tables")
    tables, _ = json.JSONDecoder().raw_decode(text, matches[0].end())
    measures = {}
    for table in tables:
        for m in table.get("measures", []):
            name = m["name"]
            if not name or name in measures:
                raise ValueError("Пустое или повторное имя меры")
            formula = m["expression"]
            if isinstance(formula, list):
                formula = "\n".join(formula)
            measures[name] = (table["name"], m.get("isHidden", False), formula)
    if not measures:
        raise ValueError("Меры не найдены")
    return measures


def _references(formula, names):
    # Candidates for review, not a DAX parser. Only emit known measure names.
    code = re.sub(r'"(?:""|[^"])*"|//[^\n]*|--[^\n]*|/\*.*?\*/', " ", formula, flags=re.S)
    return names & set(re.findall(r"\[([^\]]+)\]", code))


def catalog(cards, text, previous=None):
    current = _measures(text)
    definitions = {}
    for card in active(cards):
        for name in card.defines:
            definitions.setdefault(name, []).append(card.id)
    rows = {name: dict(table=table, hidden=hidden, definitions=definitions.get(name, []),
                       references=sorted(_references(formula, current.keys())))
            for name, (table, hidden, formula) in sorted(current.items())}
    result = dict(measures=rows, missing_in_model=sorted(definitions.keys()-current.keys()))
    if previous is not None:
        old = _measures(previous)
        changed = {k for k in current.keys() & old.keys() if current[k] != old[k]}
        added = current.keys()-old.keys()
        removed = old.keys()-current.keys()
        affected = changed | added | removed
        while True:
            dependents = {k for k, row in rows.items() if affected.intersection(row["references"])}
            if dependents <= affected:
                break
            affected.update(dependents)
        review = {c.id for c in active(cards) if affected.intersection(c.defines)
                  or any(f"[{name}]" in c.body for name in affected)}
        result.update(added=sorted(added), removed=sorted(removed), changed=sorted(changed),
                      review=sorted(review))
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("bim", type=Path)
    cli.add_argument("--previous", type=Path)
    args = cli.parse_args()
    try:
        result = catalog(load(), args.bim.read_text(encoding="utf-8-sig"),
                         args.previous.read_text(encoding="utf-8-sig") if args.previous else None)
    except (OSError, KeyError, TypeError, AttributeError, ValueError):
        cli.error("Не удалось прочитать карточки или метаданные мер BIM. Проверь файлы и формат.")
    print(json.dumps(result, ensure_ascii=False, indent=2))
