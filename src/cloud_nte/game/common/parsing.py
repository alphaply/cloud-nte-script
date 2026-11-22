"""Conservative parsing of cropped, labelled game counters."""

import re

from cloud_nte.game.common.visual import normalized_text


def integer_amount(text: str) -> int | None:
    value = normalized_text(text)
    # The cloud stream can make thousands commas look like periods. Accept only
    # complete groups of three digits for periods, never currency rates or decimal quantities.
    if re.fullmatch(r"\d{1,9}", value):
        return int(value)
    if re.fullmatch(r"\d{1,3}(?:[,.]\d{3}){1,2}|\d{1,4},\d{3}|\d{1,3},\d{6}", value):
        return int(re.sub(r"[,.]", "", value))
    return None
