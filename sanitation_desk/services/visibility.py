"""Which questions the app hides for an entry, read from the form's own rules as stored from AVNI.

In the forms, "mandatory" means mandatory while the question is shown. Whether it is shown is decided by each
question's rule, and those rules are kept by date in the form cache (AvniForm.definition, FormRuleSnapshot).
The tracking form's rules all state it the same way:

    statusBuilder.show().whenItem(has('Material given so far','Phase 1') && has('Phase 1 items given',"Bricks")).is.truthy;

`evaluate` reads that condition with a small parser (no JavaScript is run) and answers True, False or None.
None means "cannot tell" (a condition this reader does not know), and is always treated as shown, so a
mandatory answer is never removed on a guess. Because the condition comes from the stored rule, a change to
the form in AVNI is followed at the next form cache refresh, with nothing to re-copy.

The old daily reporting form's rules are written another way; their chain is kept in daily_rules.hidden.
"""

import re

from sanitation_desk.services import daily_rules

WRAPPED = re.compile(r"^\s*const original = \(\s*\(\{params, imports\}\) => \{", re.M)
CALL = "statusBuilder.show().whenItem("
LITERAL = re.compile(r"""'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|`(?:[^`\\]|\\.)*`|//[^\n]*|/\*.*?\*/""", re.S)
# The helpers as the tracking form's rules define them. A rule that defines one differently is not followed.
HELPERS = {
    "has": "const has = (c, a) => cond().when.valueInEncounter(c).containsAnswerConceptName(a).matches();",
    "isDefined": "const isDefined = (c) => cond().when.valueInEncounter(c).defined.matches();",
    "dt": "const dt = (c) => { const v = programEncounter.getObservationValue(c); return v ? moment(v) : null; };",
    "city": "const city = () => { try { return programEncounter.getObservationReadableValue('Choose City ?'); } catch (e) { return null; } };",
    "anyMaterial": "const anyMaterial = () => isDefined('Material given so far');",
}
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
            found.append(("text", re.sub(r"\\(.)", r"\1", single if single is not None else double)))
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
            if depth == 0 and (value in ("?", ":") and kind == "other" or (kind, value) == ("op", ",")):
                raise Unreadable("an operator that binds looser than && and ||")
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


def structure(rule):
    """The rule with the inside of every string and comment blanked out, position for position."""
    def blank(match):
        text = match.group(0)
        return text[0] + " " * (len(text) - 2) + text[-1] if text[0] in "'\"`" else re.sub(r"[^\n]", " ", text)
    return LITERAL.sub(blank, rule)


def condition_of(rule):
    """The condition of a rule's one show line, or None when anything else in the rule could decide.

    Followed only when the rule has exactly one `.show()`, at the top level of the function, as a whole statement,
    with no return before it, nothing that sets the visibility another way, and helpers that mean what this reader
    takes them to mean. A rule that is edited into any other form is simply no longer followed: its question counts
    as shown, and its mandatory answer stays protected.
    """
    code = structure(rule)
    at = code.find(CALL)
    if at < 0 or code.count(".show(") != 1 or "FormElementStatus(" in code or ".visibility" in code:
        return None
    match = SHOW.match(rule, at)
    if not match or rule[match.end():match.end() + 1] != ";":
        return None
    before = code[:at]
    # Each wrapper around the rule (MasterUpdate 2026-12-11, old-date flag 2026-12-28) only changes errors or what the
    # rule reads of the locks; what is shown is the innermost original's, one level deeper per wrapper.
    top = 1 + len(WRAPPED.findall(before))
    depth, returned = 0, False
    for token in re.finditer(r"[{}]|\breturn\b", before):
        if token.group(0) == "return":
            returned = returned or depth <= top
        else:
            depth += 1 if token.group(0) == "{" else -1
    if depth != top or returned or before.rstrip()[-1:] not in (";", "{", "}"):
        return None
    condition = match.group(1)
    lines = {re.sub(r"\s+", " ", line.strip()) for line in rule.splitlines()}
    used = set(re.findall(r"\b(has|isDefined|dt|city|anyMaterial)\(", structure(condition)))
    return condition if all(HELPERS[name] in lines for name in used) else None


def conditions(form):
    """{concept name: visibility condition} for the questions whose rule surely states one."""
    found, seen = {}, set()
    for group in (form.definition or {}).get("formElementGroups") or ():
        for element in group.get("formElements") or ():
            if element.get("voided") or group.get("voided"):
                continue
            name = (element.get("concept") or {}).get("name")
            condition = condition_of(element.get("rule") or "")
            if name in seen:       # asked in two places: shown if either place shows it, so it is not judged
                found.pop(name, None)
            elif condition:
                found[name] = condition
            seen.add(name)
    return found


def hidden(profile, form, values):
    """The questions the app does not show for an entry holding these values. Only what is certain is listed."""
    names = {name for name, condition in conditions(form).items() if evaluate(condition, values) is False}
    if profile is not None and profile.phases:
        names |= daily_rules.hidden(profile.phases, values)
    return names
