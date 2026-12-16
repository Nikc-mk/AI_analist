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
