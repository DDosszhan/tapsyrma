"""Validate raw responses, then mark immutable Processor Fundamentals submissions.

The caller supplies the trusted version and form after checking access. Neither
response maps nor marking records should be sent wholesale to a browser.
"""
from .grade_scalars import mark_scalar
from .grade_trace import mark_trace


def _fields(unit, task):
    position = unit["position"]
    if position == 39:
        if unit["form"] not in ("A", "B") or unit["form"] != unit["meta"]["form"]:
            raise ValueError("Mismatched assessment form.")
    if task and unit["meta"]["type"] in ("mastery", "assessment"):
        raise ValueError("Submit the entire independent unit.")
    fields = {}
    for group in unit["questions"]:
        if task and group["id"] != task:
            continue
        if "trace" in group:
            fields[group["id"]] = group
        else:
            for part in group["parts"]:
                fields[part["id"]] = part
    if not fields:
        raise ValueError("Unknown or empty task.")
    return fields


def response_ids(unit, task=""):
    """Ordered input IDs, with just one ID for the entire shared grid."""
    return list(_fields(unit, task))


def _text(value, limit):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError("Invalid response text or length.")
    # Some JSON parsers accept unpaired surrogate escapes that the DB rejects.
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Invalid response text encoding.") from exc
    return value


def _grid(position, raw):
    max_rows, width, limit = (40, 8, 100) if position == 38 else (20, 7, 32)
    if not isinstance(raw, list) or len(raw) > max_rows:
        raise ValueError("Invalid trace table length.")
    rows = []
    for row in raw:
        if not isinstance(row, list) or len(row) != width:
            raise ValueError("Invalid trace row width.")
        rows.append([_text(cell, limit) for cell in row])
    while rows and not any(value.strip() for value in rows[-1]):
        rows.pop()
    return rows


def validate_responses(unit, responses, *, task="", final=False):
    """Drafts can omit fields. Final submissions must explicitly include every field."""
    fields = _fields(unit, task)
    if not isinstance(responses, dict) or responses.keys() - fields.keys():
        raise ValueError("Unexpected response ID or response object.")
    if final and responses.keys() != fields.keys():
        raise ValueError("Missing response fields.")
    validated = {}
    for name, value in responses.items():
        field = fields[name]
        if "trace" in field:
            validated[name] = _grid(unit["position"], value)
        elif field["kind"] == "mcq":
            choice = _text(value, 64)
            if choice and choice not in {option["id"] for option in field["options"]}:
                raise ValueError("Unknown option.")
            validated[name] = choice
        elif field["kind"] == "open":
            validated[name] = _text(value, 8000)
        elif field["kind"] == "short":
            validated[name] = _text(value, 128 if unit["position"] == 39 else 500)
        else:
            raise ValueError("Unsupported response type.")
    return validated


def grade(unit, responses):
    """Grade complete groups only, never consulting a sibling group's responses."""
    if not isinstance(responses, dict) or not responses:
        raise ValueError("No responses submitted.")
    independent = unit["meta"]["type"] in ("mastery", "assessment")
    checked = validate_responses(unit, responses, final=independent)
    keys = {item["id"]: item for item in unit["keys"]}
    results = {}
    for group in unit["questions"]:
        key = keys[group["id"]]
        if "trace" in group:
            results.update(mark_trace(group, key, checked[group["id"]]))
            continue
        ids = [part["id"] for part in group["parts"]]
        answers = {pid: checked[pid] for pid in ids if pid in checked}
        if not answers:
            continue
        if len(answers) != len(ids):
            raise ValueError("Submit all parts of the group together.")
        by_id = {part["id"]: part for part in key["parts"]}
        for pid in ids:
            results[pid] = mark_scalar(unit["position"], by_id[pid], answers)
    return results
