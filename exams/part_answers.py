"""Answers to labeled subparts of one open question."""


LAYOUT = "open_parts_v1"


def is_parts_question(question):
    return question.kind == "open" and (question.interaction or {}).get("response_layout") == LAYOUT


def _parts(question):
    parts = (question.interaction or {}).get("parts")
    if (not isinstance(parts, list) or not 2 <= len(parts) <= 5
            or any(not isinstance(part, dict) or set(part) != {"key", "multiline"}
                   or part["key"] != chr(ord("a") + index)
                   or type(part["multiline"]) is not bool
                   for index, part in enumerate(parts))):
        raise ValueError("Invalid open answer parts.")
    return parts


def read_parts_answer(post, question):
    parts = _parts(question)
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
    parts = _parts(question)
    if (set(answer) != {part["key"] for part in parts}
            or any(not isinstance(value, str) for value in answer.values())):
        raise ValueError("Invalid saved open answer parts.")
    return "\n".join(f"({part['key']}) {answer[part['key']] or '(blank)'}" for part in parts)
