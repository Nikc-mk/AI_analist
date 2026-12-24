"""Business slices shared by the working adapters and synthetic data."""
from typing import Literal, get_args


Channel = Literal["CL","ЕКОМ"]
Market = Literal["OZON","WB","YD"]
Scheme = Literal["","C&C","DBS","express","FBO","FBP","FBS"]
CHANNELS = get_args(Channel)
PLAN_MATRIX = {
    ("CL","OZON"): ("DBS",),
    ("CL","WB"): ("DBS",),
    ("CL","YD"): ("DBS","FBS"),
    ("ЕКОМ","OZON"): ("FBO","FBP","FBS"),
    ("ЕКОМ","WB"): ("FBO","FBP"),
    ("ЕКОМ","YD"): ("DBS","FBO","FBP","FBS"),
}
# Sales outside the approved plan matrix must not change the MTD comparison.
MATRIX = {
    **PLAN_MATRIX,
    ("CL","OZON"): ("C&C","DBS"),
    ("CL","WB"): ("C&C","DBS"),
    ("CL","YD"): ("C&C","DBS","express","FBS"),
}
COMBINATIONS = tuple((ch,mp,s) for (ch,mp),schemes in MATRIX.items() for s in schemes)


def valid_name(value):
    return (isinstance(value, str) and 0 < len(value) <= 150 and value == value.strip()
            and value.isprintable())


def is_b2b(name):
    label = name.strip().upper()
    return label.startswith("B2B") or label.endswith("B2B")


def retail_cabinet(name):
    return valid_name(name) and not is_b2b(name)


# Keep BLANK in the source so missing bindings with activity cannot disappear
# from either the control or the breakdown. Only the two edges identify B2B.
RETAIL_FILTER = """FILTER(
    VALUES('Справочник кабинеты'[Кабинет]),
    VAR __name = SUBSTITUTE(SUBSTITUTE('Справочник кабинеты'[Кабинет], UNICHAR(9), " "), UNICHAR(10), " ")
    VAR __label = UPPER(TRIM(SUBSTITUTE(SUBSTITUTE(__name, UNICHAR(13), " "), UNICHAR(160), " ")))
    RETURN LEFT(__label, 3) <> "B2B" && RIGHT(__label, 3) <> "B2B"
)"""


class DataVersionError(ValueError):
    """Fixed messages only: the source's version identifier stays private."""


def check_version(versions, value):
    """SALES-01: within one run, all replies must agree, including on missing metadata."""
    if value is not None and type(value) is not int and not valid_name(value):
        raise DataVersionError("Некорректная версия данных")
    versions.add(value)
    if len(versions) > 1:
        if None in versions:
            raise DataVersionError("Версия данных передана не на всех этапах")
        raise DataVersionError("Версия данных изменилась")


def allowed_schemes(channel, market, scheme="", *, plan=False):
    if channel not in CHANNELS:
        raise ValueError("Укажите один канал: CL или ЕКОМ")
    choices = (PLAN_MATRIX if plan else MATRIX).get((channel,market))
    if not choices:
        raise ValueError("Укажите маркетплейс: OZON, WB или YD")
    if scheme == "":
        return choices
    if scheme not in choices:
        raise ValueError(f"{channel} / {market}: допустимые схемы работы — {', '.join(choices)}")
    return (scheme,)
