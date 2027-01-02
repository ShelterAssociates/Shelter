"""Values as people and addresses send them, made safe for a query."""

import unicodedata

JOINERS = "\u200c\u200d"      # Marathi and Hindi need them


def as_id(value):
    """A positive whole number typed in plain digits 0-9, or None."""
    text = str(value if value is not None else "").strip()
    return int(text) if text and len(text) <= 18 and all("0" <= char <= "9" for char in text) else None


def plain_text(value):
    """Text as typed without control and hidden characters; "" when nothing readable is left."""
    text = "".join(char for char in str(value if value is not None else "").replace("\r\n", "\n")
                   if char in "\n\t" + JOINERS or unicodedata.category(char) not in ("Cc", "Cf", "Cs")).strip()
    return text if text.strip(JOINERS + " \n\t") else ""


def texts(value):
    """The texts of a list out of a JSON body; anything else is an empty list."""
    return [one for one in value if isinstance(one, str)] if isinstance(value, list) else []
