"""Inspect cards without writing to the project or contacting SSAS."""
import argparse
from dataclasses import asdict
import json

from . import ROOT, active, index, load, select


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="проверить карточки и указатель")
    mode.add_argument("--index", action="store_true", help="показать актуальный INDEX.md")
    mode.add_argument("--json", action="store_true", help="структурированная выборка")
    parser.add_argument("channel", nargs="?")
    parser.add_argument("market", nargs="?")
    parser.add_argument("topics", nargs="*")
    parser.add_argument("--scheme", default="")
    args = parser.parse_args()
    try:
        cards = load()
        if args.index or args.check:
            if args.channel or args.scheme:
                parser.error("Проверка и указатель охватывают все срезы")
            if args.index:
                print(index(cards), end="")
            elif (ROOT/"INDEX.md").read_text(encoding="utf-8") != index(cards):
                parser.error("Указатель устарел. Сверь с python3 -m knowledge --index")
            else:
                print(f"Карточек: {len(cards)}, активных: {len(active(cards))}. Указатель актуален.")
            return
        chosen = select(cards, args.channel, args.market, args.topics, args.scheme)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps([asdict(c) for c in chosen], ensure_ascii=False, default=str, indent=2))
    else:
        for c in chosen:
            print(f"{c.id} · {c.priority} · {c.status} · {c.source} · {c.updated}\n{c.body}\n")


if __name__ == "__main__":
    main()
