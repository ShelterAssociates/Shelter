"""Which questions the app hides for an entry, read from the form's own rules as stored from AVNI.

In the forms, "mandatory" means mandatory while the question is shown. Whether it is shown is decided by each
question's rule, and those rules are kept by date in the form cache (AvniForm.definition, FormRuleSnapshot).
The tracking form's rules all state it the same way:

    statusBuilder.show().whenItem(has('Material given so far','Phase 1') && has('Phase 1 items given',"Bricks")).is.truthy;

`evaluate` reads that condition with a small parser (no JavaScript is run) and answers True, False or None.
None means "cannot tell" (a condition this reader does not know), and is always treated as shown, so a
mandatory answer is never removed on a guess. Because the condition comes from the stored rule, a change to
the form in AVNI is followed at the next form cache refresh, with nothing to re-copy.

The old daily reporting form's rules are too irregular to read this way; there the phase questions decide.
"""

import re

SHOW = re.compile(r"statusBuilder\.show\(\)\.whenItem\((.+?)\)\.is\.truthy", re.S)
TOKEN = re.compile(r"""\s*(?:(&&|\|\||===|!==|[()!,])|'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)"|([A-Za-z_][A-Za-z0-9_.]*)|(\S))""")
CITY, GIVEN = "Choose City ?", "Material given so far"


class Unreadable(Exception):
    pass


def tokens(text):
    found, position = [], 0
    text = text.strip()
    while position < len(text):
        match = TOKEN.match(text, position)
        if not match:
            raise Unreadable(text)
        operator, single, double, name, other = match.groups()
        if operator:
            found.append(("op", operator))
        elif single is not None or double is not None:
            found.append(("text", single if single is not None else double))
        elif name:
            found.append(("name", name))
        else:
            found.append(("other", other))
        position = match.end()
    return found


def present(value):
    return value is not None and value != "" and value != []


def contains(value, answer):
    return answer in value if isinstance(value, (list, tuple)) else value == answer


class Reader(object):
    """expression := and ('||' and)*; and := unary ('&&' unary)*; unary := '!' unary | primary. Three-valued."""

    def __init__(self, text, values):
        self.items, self.at, self.values = tokens(text), 0, values

    def peek(self):
        return self.items[self.at] if self.at < len(self.items) else (None, None)

    def take(self, kind=None, value=None):
        token = self.peek()
        if (kind and token[0] != kind) or (value and token[1] != value):
            raise Unreadable("unexpected {}".format(token))
        self.at += 1
        return token[1]

    def expression(self):
        result = self.conjunction()
        while self.peek() == ("op", "||"):
            self.take()
            other = self.conjunction()
            result = True if (result is True or other is True) else (None if (result is None or other is None) else False)
        return result

    def conjunction(self):
        result = self.unary()
        while self.peek() == ("op", "&&"):
            self.take()
            other = self.unary()
            result = False if (result is False or other is False) else (None if (result is None or other is None) else True)
        return result

    def unary(self):
        if self.peek() == ("op", "!"):
            self.take()
            inner = self.unary()
            return None if inner is None else not inner
        return self.primary()

    def primary(self):
        kind, value = self.peek()
        if (kind, value) == ("op", "("):
            self.take()
            result = self.expression()
            self.take("op", ")")
            return result
        if kind != "name":
            raise Unreadable("unexpected {}".format(value))
        self.take()
        if value in ("true", "false"):
            return value == "true"
        if value in ("has", "isDefined", "dt", "city", "anyMaterial") and self.peek() == ("op", "("):
            return self.call(value)
        return self.unknown()

    def call(self, name):
        self.take("op", "(")
        arguments = []
        while self.peek() != ("op", ")"):
            arguments.append(self.take("text"))
            if self.peek() == ("op", ","):
                self.take()
        self.take("op", ")")
        if name == "has" and len(arguments) == 2:
            return contains(self.values.get(arguments[0]), arguments[1])
        if name in ("isDefined", "dt") and len(arguments) == 1:
            return present(self.values.get(arguments[0]))
        if name == "anyMaterial" and not arguments:
            return present(self.values.get(GIVEN))
        if name == "city" and not arguments and self.peek()[0] == "op" and self.peek()[1] in ("===", "!=="):
            operator = self.take()
            same = self.values.get(CITY) == self.take("text")
            return same if operator == "===" else not same
        raise Unreadable(name)

    def unknown(self):
        """A name this reader does not know (a local variable, a list length...): skip it, the answer is "cannot tell"."""
        depth = 0
        while self.at < len(self.items):
            kind, value = self.peek()
            if depth == 0 and (kind, value) in (("op", "&&"), ("op", "||"), ("op", ")")):
                break
            depth += (kind, value) == ("op", "(")
            depth -= (kind, value) == ("op", ")")
            self.at += 1
        return None


def evaluate(expression, values):
    """True (shown), False (hidden) or None (cannot tell) for one visibility condition."""
    try:
        reader = Reader(expression, values)
        result = reader.expression()
        return result if reader.at == len(reader.items) else None
    except (Unreadable, IndexError):
        return None


def conditions(form):
    """{concept name: visibility condition} for the questions whose rule states one."""
    found = {}
    for group in (form.definition or {}).get("formElementGroups") or ():
        for element in group.get("formElements") or ():
            match = SHOW.search(element.get("rule") or "") if not element.get("voided") else None
            if match:
                found[(element.get("concept") or {}).get("name")] = match.group(1)
    return found


def hidden(profile, form, values):
    """The questions the app does not show for an entry holding these values. Only what is certain is listed."""
    names = {name for name, condition in conditions(form).items() if evaluate(condition, values) is False}
    for phase in (profile.phases if profile is not None else ()):       # daily reporting: a phase not marked as given
        if values.get(phase["gate"]) != "Yes":
            for item in phase["materials"]:
                names.update(name for name in [item["date"], item["quantity"], item["challan"], item["bill"]] + item["extra"] if name)
    return names
