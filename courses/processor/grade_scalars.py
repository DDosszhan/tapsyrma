"""Revision 10 marking rules for individual 9618/4 fields.

The three reference graders have deliberately different acceptance rules.
All values, aliases and dependencies come from the server's frozen group.
"""
import re


def _unsigned(value, digits=100):
    if len(value) <= digits and re.fullmatch("[0-9]+", value):
        return int(value)
    return None


def _bits(value, width=None):
    compact = "".join(value.split())
    if (width is None or len(compact) == width) and re.fullmatch("[01]+", compact):
        return compact
    return None


def _lesson_value(text, mode):
    value = str(text).strip()
    if mode == "integer":
        return _unsigned(value)
    if mode == "signed_integer":
        value = value.replace("−", "-")
        return int(value) if re.fullmatch("[+-]?[0-9]{1,100}", value) else None
    if mode == "ascii_char":
        return value if len(value) == 1 and value.isascii() else None
    if mode == "bitpair8":
        compact = "".join(value.split())
        return compact if re.fullmatch("[01]{8},[01]{8}", compact) else None
    if mode == "bitstring":
        return _bits(value)
    if mode == "sequence":
        if len(value) <= 500 and re.fullmatch(r"[+-]?\d+(?:\s*,\s*[+-]?\d+)*", value):
            return tuple(map(int, value.split(",")))
        return None
    if mode == "rtn":
        return "".join(value.casefold().replace("<-", "←").split())
    if mode == "text":
        return " ".join(value.casefold().split())
    raise ValueError("Unknown lesson normalization.")


def _paper_value(text, mode, width, *, assessment):
    if len(text) > (128 if assessment else 500):
        return None
    value = text.strip()
    if mode == "integer":
        return _unsigned(value, 12 if assessment else 100)
    if mode == "sequence":
        items = value.split(",")
        if len(items) == 2:
            numbers = tuple(_unsigned(item.strip(), 12 if assessment else 100) for item in items)
            if None not in numbers:
                return numbers
        return None
    if mode == "rtn":
        return "".join(value.upper().split()).replace("<-", "←")
    if mode == "register8" and not assessment:
        items = value.upper().split(maxsplit=1)
        if len(items) == 2 and (byte := _bits(items[1], 8)):
            return items[0], byte
        return None
    if mode == "bitstring":
        return _bits(value, width)
    if mode == "hex2":
        return value.upper() if re.fullmatch("[0-9a-fA-F]{2}", value) else None
    if mode == "shift" and assessment:
        return " ".join(value.upper().split()) if re.fullmatch(r"LS[LR]\s+[123]", value.upper()) else None
    if mode == "ascii_char" and assessment:
        return value if re.fullmatch("[A-Z]", value) else None
    raise ValueError("Unknown paper normalization.")


def _follow_through(position, rule, previous, actual):
    if position < 38:
        number = _unsigned(previous.strip())
        if number is None:
            return False
        if "table" in rule:
            return rule["table"].get(str(number)) == actual
        if "multiply" in rule:
            return number > 0 and number * rule["multiply"] == actual
    elif position == 38:
        if len(previous) > 500:
            return False
        if rule["rule"] == "address6":
            number = _unsigned(previous.strip())
            return number is not None and number < 64 and int(actual, 2) == number
        byte = _bits(previous, 8)
        if not byte:
            return False
        number = int(byte, 2)
        if rule["rule"] == "xor87":
            return actual == f"{number ^ 0x87:08b}"
        if rule["rule"] == "or08":
            return actual == f"{number | 0x08:08b}"
        if rule["rule"] == "tohex":
            return actual == f"{number:02X}"
    elif position == 39:
        if rule["rule"] == "shift":
            command = _paper_value(previous, "shift", 8, assessment=True)
            if command is None:
                return False
            op, count = command.split()
            value = rule["value"]
            result = value >> int(count) if op == "LSR" else (value << int(count)) & 255
            return int(actual, 2) == result
        number = _paper_value(previous, "integer", 8, assessment=True)
        if number is None:
            return False
        if rule["rule"] == "address7":
            return number < 128 and int(actual, 2) == number
        if rule["rule"] == "lookup":
            return rule["table"].get(str(number)) == actual
    raise ValueError("Unknown follow-through rule.")


def mark_scalar(position, key, answers):
    """Award standalone credit first, then apply the authored same-task dependency once."""
    if not key["deterministic"]:
        return {"score": None, "carried": False, "moderate": True, "reason": "Open response"}
    text = answers[key["id"]]
    mode = key.get("normalization", "text")
    if position < 38:
        actual = _lesson_value(text, mode)
        exact = any(actual == _lesson_value(x, mode) for x in key["accepted_answers"])
    else:
        width = len(key["answer"])
        actual = _paper_value(text, mode, width, assessment=position == 39)
        exact = actual == _paper_value(key["answer"], mode, width, assessment=position == 39)

    if actual is not None and actual != "":
        if exact:
            return {"score": 1, "carried": False, "moderate": False}
        rule = key.get("ecf")
        if rule and _follow_through(position, rule, answers[rule["depends_on"]], actual):
            return {"score": 1, "carried": True, "moderate": False, "depends_on": rule["depends_on"]}
    return {"score": 0, "carried": False, "moderate": False}
