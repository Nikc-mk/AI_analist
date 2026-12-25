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

# FUN-02. Constant 0 or NULL in the general funnel SQL, not measured values.
UNAVAILABLE_FUNNEL = {
    "WB": ("shows",),
    "OZON": ("feedback_rating", "product_rating", "feedback_qty", "wish_lists"),
    "YD": ("page_rating", "feedback_rating", "product_rating", "feedback_qty", "wish_lists"),
}


def valid_name(value):
    return (isinstance(value, str) and 0 < len(value) <= 150 and value == value.strip()
            and value.isprintable())


def is_b2b(name):
    label = name.strip().upper()
    return label.startswith("B2B") or label.endswith("B2B")


def blank_cabinet(name):
    return name is None or (isinstance(name, str) and not name.strip())


def retail_cabinet(name):
    return valid_name(name) and not is_b2b(name)


# MP-01. DAX TRIM handles ASCII space only. Normalize the other whitespace
# characters accepted by XMLA before testing for an empty name or B2B edges.
RETAIL_FILTER = """FILTER(
    VALUES('Справочник кабинеты'[Кабинет]),
    VAR __s1 = SUBSTITUTE(SUBSTITUTE(SUBSTITUTE('Справочник кабинеты'[Кабинет], UNICHAR(9), " "), UNICHAR(10), " "), UNICHAR(13), " ")
    VAR __s2 = SUBSTITUTE(SUBSTITUTE(SUBSTITUTE(__s1, UNICHAR(133), " "), UNICHAR(160), " "), UNICHAR(5760), " ")
    VAR __s3 = SUBSTITUTE(SUBSTITUTE(SUBSTITUTE(SUBSTITUTE(__s2, UNICHAR(8192), " "), UNICHAR(8193), " "), UNICHAR(8194), " "), UNICHAR(8195), " ")
    VAR __s4 = SUBSTITUTE(SUBSTITUTE(SUBSTITUTE(SUBSTITUTE(__s3, UNICHAR(8196), " "), UNICHAR(8197), " "), UNICHAR(8198), " "), UNICHAR(8199), " ")
    VAR __s5 = SUBSTITUTE(SUBSTITUTE(SUBSTITUTE(__s4, UNICHAR(8200), " "), UNICHAR(8201), " "), UNICHAR(8202), " ")
    VAR __s6 = SUBSTITUTE(SUBSTITUTE(SUBSTITUTE(__s5, UNICHAR(8232), " "), UNICHAR(8233), " "), UNICHAR(8239), " ")
    VAR __label = UPPER(TRIM(SUBSTITUTE(SUBSTITUTE(__s6, UNICHAR(8287), " "), UNICHAR(12288), " ")))
    RETURN LEN(__label) > 0 && LEFT(__label, 3) <> "B2B" && RIGHT(__label, 3) <> "B2B"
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
