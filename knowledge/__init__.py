"""Read-only selection of curated marketplace rules. Python 3.11+, no services."""
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
import re
import tomllib

from analytics.scope import COMBINATIONS, allowed_schemes


ROOT = Path(__file__).parent
TOPICS = {
    "profit": "валовая прибыль, маржа, МАКРО",
    "sales": "продажи, оборот",
    "planning": "план-факт",
    "inventory": "ТМЗ, дефицит, упущенная валовая прибыль",
    "advertising": "реклама, ДРР",
    "buyout": "выкупаемость",
    "funnel": "воронка, корзина",
    "sku": "товар и SKU площадки",
}
ACTIVE = {"confirmed", "verified", "detected"}


@dataclass(frozen=True)
class Card:
    id: str
    status: str
    source: str
    updated: date
    topics: list[str]
    body: str
    priority: str = "normal"
    channel: str = ""
    market: str = ""
    scheme: str = ""
    defines: list[str] = field(default_factory=list)

    def matches(self, channel, market, scheme):
        return (self.channel in ("", channel) and self.market in ("", market)
                and self.scheme in ("", scheme))


def load(directory=ROOT/"cards"):
    cards = {}
    for path in sorted(directory.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
            header, sep, body = text.removeprefix("+++\n").partition("\n+++\n")
            if not text.startswith("+++\n") or not sep or not body.startswith("# "):
                raise ValueError("нужны заголовок TOML между +++ и текст с заголовком #")
            metadata = tomllib.loads(header)
            if any(metadata.get(k) == "" for k in ("channel", "market", "scheme")):
                raise ValueError("пустой фильтр; для общего правила поле нужно опустить")
            c = Card(**metadata, body=body.strip())
            if c.id != path.stem or not re.fullmatch(r"[A-Z][A-Z0-9-]*-\d+", c.id):
                raise ValueError("ID должен совпадать с именем файла")
            if c.status not in ACTIVE | {"hypothesis", "obsolete"} or c.priority not in {"critical", "normal"}:
                raise ValueError("неизвестный статус или приоритет")
            if type(c.updated) is not date or not isinstance(c.source, str) or not c.source.strip():
                raise ValueError("нужны дата и источник")
            if (not isinstance(c.topics, list) or not c.topics or len(c.topics) != len(set(c.topics))
                    or (c.topics != ["*"] and not set(c.topics) <= TOPICS.keys())):
                raise ValueError("проверь темы")
            if not any(c.matches(*scope) for scope in COMBINATIONS):
                raise ValueError("нет допустимого сочетания канала, площадки и схемы")
            if (not isinstance(c.defines, list) or any(not isinstance(m, str) or not m.strip() for m in c.defines)
                    or len(c.defines) != len(set(c.defines)) or (c.defines and c.status == "detected")):
                raise ValueError("для defines нужны точные имена мер и подтверждённое описание")
            cards[c.id] = c
        except (TypeError, ValueError) as error:
            raise ValueError(f"{path.name}: {error}") from error
    if not cards:
        raise ValueError("Не найдены карточки базы знаний")
    return cards


def active(cards):
    return sorted((c for c in cards.values() if c.status in ACTIVE), key=lambda c: (c.priority, c.id))


def select(cards, channel, market, topics, scheme=""):
    schemes = allowed_schemes(channel, market, scheme)
    if not topics or not set(topics) <= TOPICS.keys():
        raise ValueError("Укажи темы из списка: " + ", ".join(TOPICS))
    return [c for c in active(cards)
            if (c.topics == ["*"] or set(topics).intersection(c.topics))
            and any(c.matches(channel, market, s) for s in schemes)]


def index(cards):
    """Same routing metadata for OpenCode roles that can only read Markdown."""
    lines = [
        "# База знаний корпоративного куба МП",
        "",
        "Только чтение. Перед выбором мер проверь [правила](rules.md) и [допуск](cube_map.md).",
        "Для каждого канала и площадки отдельно выбери все строки своей темы и `*`. "
        "В границах `*` означает любое допустимое значение. Без заданной схемы учти все "
        "разрешённые схемы этой пары. Прочти соответствующие `knowledge/cards/<ID>.md` "
        "по ссылкам, начиная с critical. При смене темы или среза повтори подбор.",
        "",
        "confirmed — подтверждено владельцем, verified — сверено на данных, "
        "detected — наблюдение по метаданным, требующее проверки на сервере. "
        "При противоречии укажи ID и ограничь спорный вывод. Новые факты не записывай.",
        "",
        " · ".join(f"{key} — {label}" for key, label in TOPICS.items()),
        "",
        "| ID | Темы | Канал | Площадка | Схема | Приоритет | Статус |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in active(cards):
        lines.append(f"| [{c.id}](cards/{c.id}.md) | {', '.join(c.topics)} | {c.channel or '*'} "
                     f"| {c.market or '*'} | {c.scheme or '*'} | {c.priority} | {c.status} |")
    return "\n".join(lines) + "\n"
