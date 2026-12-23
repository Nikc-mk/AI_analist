"""Business slices shared by the working adapters and synthetic data."""
from typing import Literal, get_args


Channel = Literal["CL","ЕКОМ"]
Market = Literal["OZON","WB","YD"]
Scheme = Literal["","DBS","FBO","FBP","FBS"]
CHANNELS = get_args(Channel)
MATRIX = {
    ("CL","OZON"): ("DBS",),
    ("CL","WB"): ("DBS",),
    ("CL","YD"): ("DBS","FBS"),
    ("ЕКОМ","OZON"): ("FBO","FBP","FBS"),
    ("ЕКОМ","WB"): ("FBO","FBP"),
    ("ЕКОМ","YD"): ("DBS","FBO","FBP","FBS"),
}
COMBINATIONS = tuple((ch,mp,s) for (ch,mp),schemes in MATRIX.items() for s in schemes)


def valid_name(value):
    return (isinstance(value, str) and 0 < len(value) <= 150 and value == value.strip()
            and value.isprintable())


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


def allowed_schemes(channel, market, scheme=""):
    if channel not in CHANNELS:
        raise ValueError("Укажите один канал: CL или ЕКОМ")
    choices = MATRIX.get((channel,market))
    if not choices:
        raise ValueError("Укажите маркетплейс: OZON, WB или YD")
    if scheme == "":
        return choices
    if scheme not in choices:
        raise ValueError(f"{channel} / {market}: допустимые схемы работы — {', '.join(choices)}")
    return (scheme,)
