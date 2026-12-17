"""Answers to labeled subparts of one open question."""

import re

from question_engine.templatetags.question_tags import _stem_blocks


LAYOUT = "open_parts_v1"


def is_parts_question(question):
    return question.kind == "open" and (question.interaction or {}).get("response_layout") == LAYOUT


def validate_parts(parts, stem=None):
    """Part (a) may be a table of ordered cells followed by written parts (b)–(e)."""
    if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
        raise ValueError("Invalid open answer parts.")
    cells = sum(part.get("cell") is True for part in parts)
    count = len(parts) - cells + int(bool(cells))
    if not 2 <= count <= 5 or cells > 20:
        raise ValueError("Use two to five consecutive parts and at most 20 table cells.")
    labels = "abcde"[:count]
    for index, part in enumerate(parts[:cells], 1):
        if (set(part) != {"key", "multiline", "cell"} or part["key"] != f"a{index}"
                or part["cell"] is not True or part["multiline"] is not False):
            raise ValueError("Invalid open answer table cells.")
    for part, key in zip(parts[cells:], labels[1:] if cells else labels):
        if (set(part) != {"key", "multiline"} or part["key"] != key
                or type(part["multiline"]) is not bool):
            raise ValueError("Invalid open answer parts.")
    if stem is not None:
        headings = list(re.finditer(r"(?m)^\(([a-e])\)\s", stem))
        if [m[1] for m in headings] != list(labels):
            raise ValueError("Question text must contain each labeled answer part in order.")
        if cells:
            first_part = stem[headings[0].end():headings[1].start()]
            blanks = sum(row.count("___") for kind, table in _stem_blocks(stem)
                         if kind == "table" for row in table[2:])
            if blanks != cells or first_part.count("___") != cells or stem.count("___") != cells:
                raise ValueError("Each part (a) answer cell needs one ___ in the table body.")
    return parts


def read_parts_answer(post, question):
    parts = validate_parts((question.interaction or {}).get("parts"))
    prefix = f"q_{question.id}_"
    allowed = {prefix + "part_" + part["key"] for part in parts}
    if f"q_{question.id}" in post or any(key.startswith(prefix) and key not in allowed for key in post):
        raise ValueError("Invalid open answer field.")
    values = {}
    for part in parts:
        posted = post.getlist(prefix + "part_" + part["key"])
        if len(posted) > 1:
            raise ValueError("Invalid open answer field.")
        value = posted[0].strip() if posted else ""
        if len(value) > (3400 if part["multiline"] else 500):
            raise ValueError("Open answer part is too long.")
        if not part["multiline"] and ("\n" in value or "\r" in value):
            raise ValueError("Short answer part must be one line.")
        values[part["key"]] = value
    if sum(map(len, values.values())) > 5000:
        raise ValueError("Answer is too long (maximum 5,000 characters).")
    return values if any(values.values()) else ""


def format_parts_answer(answer, question):
    """Show the grader which student text belongs to each part."""
    if not isinstance(answer, dict):
        return answer  # Existing free-text answers remain readable.
    parts = validate_parts((question.interaction or {}).get("parts"))
    if (set(answer) != {part["key"] for part in parts}
            or any(not isinstance(value, str) for value in answer.values())):
        raise ValueError("Invalid saved open answer parts.")
    return "\n".join(f"({part['key']}) {answer[part['key']] or '(blank)'}" for part in parts)
