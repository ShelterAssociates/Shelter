"""One way to compare house numbers, whatever tool wrote them. The QGIS plugin holds a twin of `match_key`."""

import re
import unicodedata

LEADING_ZEROS = re.compile(r"^0*(\d+)([A-Za-z].*)$")
PART_OF_A_HOUSE = re.compile(r"^(\d.*)\.\d+$")
FIRST_DIGITS = re.compile(r"^\d+")


def household_number_from(value):
    """'0042' -> '42', '0022A' -> '22A', 42.0 -> '42'. Like survey.identity, but a raised digit ('35\u00b2') is no error."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if text.isdecimal():
        return "".join(str(unicodedata.decimal(sign)) for sign in text).lstrip("0") or "0"
    match = LEADING_ZEROS.match(text)
    return match.group(1) + match.group(2) if match else text


def match_key(value):
    """'0035/2' and '35/2' -> '35/2', '22a' -> '22A'. Blank stays blank."""
    text = household_number_from(value).upper()
    return text.lstrip("0 ") or text[:1]


def drawn_key(value):
    """match_key of a number on the map. '35.1' is a second outline of 35 and '35.0' an exported 35, as the website reads them."""
    text = "" if value is None else str(value).strip()
    match = PART_OF_A_HOUSE.match(text)
    return match_key(match.group(1) if match else text)


def in_order(number):
    """Sort key: 2 before 10, 35 before 35A, numbers before names."""
    digits = FIRST_DIGITS.match(number)
    return (0, int(digits.group()), number) if digits else (1, 0, number)
