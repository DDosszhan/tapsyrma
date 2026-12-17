"""Mark table cells first, then send only the written parts to the prose grader."""
from copy import copy
import operator
import re

from .ai import grade_open as grade_prose
from .part_answers import format_parts_answer


_OPERATIONS = {"add": operator.add, "lsr": operator.rshift, "xor": operator.xor, "or": operator.or_}


def _number(text, base):
    compact = "".join(text.split())
    if base == 2:
        bits = re.fullmatch(r"(?:0?[bB])?([01]{1,8})", compact)
        return int(bits[1], 2) if bits else None
    return int(compact) if re.fullmatch(r"[0-9]{1,10}", compact) else None


def _cell_correct(value, key):
    if isinstance(key, list):
        return " ".join(value.casefold().split()).rstrip(".") in key
    return _number(value, 10) == key


def table_scores(marks, cells):
    """Each mark covers one or more consecutive cells. Follow-through references are one-based."""
    scores = []
    start = 0
    for mark in marks:
        keys = mark["answers"]
        end = start + len(keys)
        if not keys or end > len(cells):
            raise ValueError("Table answers do not match the marking scheme.")
        base = mark.get("base", 10)
        correct = all(_number(value, 2) == key if base == 2 else _cell_correct(value, key)
                      for value, key in zip(cells[start:end], keys))
        if not correct and "follow" in mark:
            previous, operation, operand = mark["follow"]
            if not 1 <= previous <= start or len(keys) != 1:
                raise ValueError("Invalid previous cell for follow-through.")
            prior = _number(cells[previous - 1], base)
            if prior is not None:
                correct = _number(cells[start], base) == _OPERATIONS[operation](prior, operand)
        scores.append(int(correct))
        start = end
    if start != len(cells):
        raise ValueError("Unmarked cells in the table.")
    return scores


def grade_open(question, answer):
    marks = (getattr(question, "portable_data", None) or {}).get("table_marks")
    if not marks:
        return grade_prose(question, answer)
    if not isinstance(answer, dict):
        raise ValueError("Expected a table and written parts.")
    format_parts_answer(answer, question)  # Validate all keys and values before indexing.
    parts = question.interaction["parts"]
    cells = [answer[part["key"]] for part in parts if part.get("cell")]
    scores = table_scores(marks, cells)
    if (len(scores) >= len(question.rubric)
            or any(row["points"] != 1 for row in question.rubric[:len(scores)])):
        raise ValueError("The table must have one criterion per mark and a written part.")
    prose = copy(question)
    prose.rubric = question.rubric[len(scores):]
    prose.points = question.points - len(scores)
    written = {part["key"]: "" if part.get("cell") else answer[part["key"]] for part in parts}
    grade = (grade_prose(prose, written) if any(written.values()) else
             {"criteria": [0] * len(prose.rubric), "explanation": "No written answer was given."})
    details = " ".join(f"Table mark {i}: {score}/1." for i, score in enumerate(scores, 1))
    combined = scores + grade["criteria"]
    return {**grade, "criteria": combined, "score": sum(combined),
            "explanation": f"{details} {grade['explanation']}"}
