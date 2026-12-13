"""Stored question shapes, public controls, and normalized form answers."""

import re

from .marking import validate_matching_scale


STRUCTURED_KIND_CHOICES = (
    ("multiselect", "Select several answers"),
    ("cloze", "Fill in the blanks"),
    ("matching", "Matching"),
    ("ordering", "Put in order"),
    ("table_completion", "Table completion"),
    ("trace_table", "Trace table"),
    ("diagram_labelling", "Diagram labelling"),
    ("code_completion", "Code completion"),
)
STRUCTURED_KINDS = frozenset(kind for kind, _ in STRUCTURED_KIND_CHOICES)
EXAM_STRUCTURED_KINDS = frozenset({"multiselect", "cloze", "matching", "ordering"})
TABLE_KINDS = frozenset({"table_completion", "trace_table"})
TEXT_ENTRY_KINDS = TABLE_KINDS | {"cloze", "diagram_labelling", "code_completion"}
MAX_STRUCTURED_ITEMS = 100
MAX_RESPONSE_LENGTH = 5000
MAX_ENTRY_LENGTH = 120
REPEATABLE_MATCHING_RULES = ("classification_2_of_4", "reusable_per_match")

_EXTRA_FIELDS = {
    "multiselect": {"selection_rule"},
    "cloze": {"scoring_rule", "group_sizes"},
    "matching": {"left", "scoring_rule", "correct_count_to_marks"},
    "ordering": {"scoring_rule"},
    "table_completion": {"headers", "rows"},
    "trace_table": {"headers", "rows"},
    "diagram_labelling": {"labels", "diagram_slug"},
    "code_completion": set(),
}


def valid_option_index(value, upper):
    return (isinstance(value, str) and 1 <= len(value) <= 3 and value.isascii() and value.isdigit()
            and str(int(value)) == value and int(value) < upper)


def normalize_text_entry(value, kind, rule=""):
    if kind == "code_completion":
        return value.strip()
    if kind in TABLE_KINDS:
        return " ".join(value.casefold().split())
    if rule == "exact_only":
        return value.strip().casefold()
    return " ".join(value.casefold().split()).strip(".,;:!?")


def _text_list(items, minimum=1, maximum=MAX_STRUCTURED_ITEMS, *, length=500):
    return (isinstance(items, list) and minimum <= len(items) <= maximum
            and all(isinstance(item, str) and item.strip() and len(item) <= length for item in items))


def _unique_text(items):
    return len({" ".join(item.casefold().split()) for item in items}) == len(items)


def _validate_text_answers(question, key, count):
    rule = key.get("scoring_rule", "")
    for alternatives in key["answers"]:
        if (not _text_list(alternatives, length=MAX_ENTRY_LENGTH)
                or any("\r" in value or "\n" in value for value in alternatives)):
            raise ValueError("Each answer field needs nonempty alternatives of at most 120 characters.")
        normalized = {normalize_text_entry(value, question.kind, rule) for value in alternatives}
        if "" in normalized or len(normalized) != len(alternatives):
            raise ValueError("Each answer field needs distinct, nonempty alternatives.")
    if question.kind in ("cloze", "code_completion"):
        markers = re.findall(r"\[\[([^\[\]]*)\]\]", question.stem)
        if markers != list(map(str, range(1, count + 1))):
            raise ValueError(f"Use [[1]] through [[{count}]] once each in order.")
    elif question.kind in TABLE_KINDS:
        headers, rows = key.get("headers"), key.get("rows")
        if not _text_list(headers, 1, 12) or not isinstance(rows, list) or not 1 <= len(rows) <= 100:
            raise ValueError("A table needs headers and rows.")
        if any(not isinstance(row, list) or len(row) != len(headers)
               or any(cell is not None and (not isinstance(cell, str) or len(cell) > 500) for cell in row)
               for row in rows):
            raise ValueError("Use text or null in table rows with one cell per header.")
        if sum(cell is None for row in rows for cell in row) != count:
            raise ValueError("Provide an answer for each null table cell in row order.")
    elif question.kind == "diagram_labelling":
        labels = key.get("labels")
        if not _text_list(labels, count, count) or not _unique_text(labels):
            raise ValueError("Provide a distinct label for every diagram answer.")
        slug = key.get("diagram_slug", "")
        if not isinstance(slug, str) or (slug and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", slug)):
            raise ValueError("The diagram slug is invalid.")


def validate_structured_question(question):
    """Validate authored data before it is saved. The rules use no database state."""
    kind, points = question.kind, question.points
    if kind not in STRUCTURED_KINDS or not isinstance(question.interaction, dict):
        raise ValueError("Unsupported structured question configuration.")
    key = question.interaction
    if set(key) - {"answers"} - _EXTRA_FIELDS[kind]:
        raise ValueError("Unknown fields in the structured question configuration.")
    answers, options = key.get("answers"), question.options
    if not isinstance(answers, list) or not 1 <= len(answers) <= MAX_STRUCTURED_ITEMS:
        raise ValueError("Provide between 1 and 100 structured answer items.")
    if type(points) is not int or not 1 <= points <= MAX_STRUCTURED_ITEMS:
        raise ValueError("Structured question marks must be between 1 and 100.")
    count = len(answers)
    rule = key.get("scoring_rule", "")
    if kind in TEXT_ENTRY_KINDS:
        if options != []:
            raise ValueError("Text entry questions do not use answer options.")
        _validate_text_answers(question, key, count)
        if kind == "cloze" and rule == "exact_only":
            if points != 1 or count < 2 or "group_sizes" in key:
                raise ValueError("An exact-only cloze needs at least two blanks for one mark.")
        elif kind == "cloze" and rule == "grouped_cloze_v1":
            sizes = key.get("group_sizes")
            if (not isinstance(sizes, list) or len(sizes) != points
                    or any(type(size) is not int or size < 1 for size in sizes) or sum(sizes) != count):
                raise ValueError("Cloze groups must cover every blank and match the question marks.")
        elif rule != "" or "group_sizes" in key or points != count:
            raise ValueError("Provide one mark per field and use a supported text entry scoring rule.")
        return

    if (not _text_list(options, 2) or not _unique_text(options)
            or any(type(index) is not int or not 0 <= index < len(options) for index in answers)):
        raise ValueError("Options must be distinct and each answer must reference a valid zero-based option index.")
    if kind == "multiselect":
        if (len(options) != 4 or count not in (2, 3) or points != count or len(set(answers)) != count
                or key.get("selection_rule", "") not in ("", "exact_correct_only")):
            raise ValueError("Select two or three correct options out of four, for one mark each.")
    elif kind == "matching":
        left = key.get("left")
        if not _text_list(left, count, count) or not _unique_text(left) or count < 2:
            raise ValueError("Provide a distinct prompt for each matching answer.")
        if rule != "score_lookup" and "correct_count_to_marks" in key:
            raise ValueError("A matching score scale requires the score_lookup scoring rule.")
        if rule == "score_lookup":
            if len(set(answers)) != count:
                raise ValueError("Scaled matching uses a distinct option for every prompt.")
            validate_matching_scale(key.get("correct_count_to_marks"), count, points)
        elif rule == "reusable_per_match":
            if points != count:
                raise ValueError("Reusable matching awards one mark per prompt.")
        elif rule == "classification_2_of_4":
            if count != 4 or points != 2 or len(options) != 2 or len(set(answers)) != 2:
                raise ValueError("Classification requires four prompts, two categories and two marks.")
        elif rule != "" or points != count or len(set(answers)) != count:
            raise ValueError("Matching uses one mark and a distinct option for every prompt.")
    elif kind == "ordering":
        if len(options) != count or len(set(answers)) != count or count < 3:
            raise ValueError("Provide at least three items, each used once in the correct order.")
        if rule == "paired_2_of_4" and (points != 2 or count != 4):
            raise ValueError("Paired ordering requires four items and two marks.")
        if rule not in ("", "paired_2_of_4", "exact_only") or (rule == "" and points != count):
            raise ValueError("Ordering uses one mark per position unless an explicit scoring rule is selected.")


def public_controls(question):
    """Project only public fields. Never return the answer key or a teacher rubric."""
    key = question.interaction or {}
    return {
        "options": question.options,
        "count": len(key.get("answers", [])),
        "left": key.get("left", []),
        "headers": key.get("headers", []),
        "rows": key.get("rows", []),
        "labels": key.get("labels", []),
        "diagram_slug": key.get("diagram_slug", ""),
        "max_choices": question.points if question.kind == "multiselect" else 0,
        "require_exact": key.get("selection_rule") == "exact_correct_only",
        "repeatable_matching": key.get("scoring_rule") in REPEATABLE_MATCHING_RULES,
    }


def _field_labels(question):
    controls = public_controls(question)
    if question.kind == "matching":
        return controls["left"]
    if question.kind == "diagram_labelling":
        return controls["labels"]
    if question.kind in TABLE_KINDS:
        return [f"Row {number}, {header}" for number, row in enumerate(controls["rows"], 1)
                for header, cell in zip(controls["headers"], row) if cell is None]
    noun = "Position" if question.kind == "ordering" else "Blank"
    return [f"{noun} {number}" for number in range(1, controls["count"] + 1)]


def structured_rubric(question):
    """Generate answer-free grading rows for a structured lesson question."""
    key = question.interaction or {}
    rule = key.get("scoring_rule", "")
    if question.kind == "multiselect":
        return [{"criterion": "Selected options", "points": question.points}]
    if rule == "exact_only":
        return [{"criterion": "All positions" if question.kind == "ordering" else "All blanks",
                 "points": question.points}]
    if rule in ("paired_2_of_4", "classification_2_of_4"):
        name = "Order of the items" if question.kind == "ordering" else "Classification of the items"
        return [{"criterion": name, "points": question.points}]
    if question.kind == "matching" and rule == "score_lookup":
        return [{"criterion": "Matching scale", "points": question.points}]
    if rule == "grouped_cloze_v1":
        rows = []
        first = 1
        for size in key.get("group_sizes", []):
            last = first + size - 1
            label = f"Blank {first}" if size == 1 else f"Blanks {first}–{last}"
            rows.append({"criterion": label, "points": 1})
            first = last + 1
        return rows
    return [{"criterion": label, "points": 1} for label in _field_labels(question)]


def structured_answer_rows(question, answer):
    """Display the student's saved entries without exposing the answer key."""
    if not isinstance(answer, list):
        return []
    options = question.options

    def option_text(value):
        return options[int(value)] if valid_option_index(value, len(options)) else ""

    if question.kind == "multiselect":
        return [("Selected options", ", ".join(filter(None, map(option_text, answer))))]
    if question.kind in ("matching", "ordering"):
        answer = [option_text(value) for value in answer]
    return list(zip(_field_labels(question), answer))


def read_structured_answer(post, question, *, prefix, final=False):
    """Parse the indexed widgets used by both lesson and exam forms."""
    kind = question.kind
    if kind not in STRUCTURED_KINDS:
        raise ValueError("Unsupported structured question type.")
    key = question.interaction or {}
    options = question.options
    if not isinstance(key, dict) or not isinstance(options, list):
        raise ValueError("Invalid question configuration.")
    if kind == "multiselect":
        count = 4 if len(options) == 4 else 0
    else:
        items = key.get("left" if kind == "matching" else "answers")
        count = len(items) if isinstance(items, list) else 0
    if (not 1 <= count <= MAX_STRUCTURED_ITEMS or prefix in post
            or (kind == "ordering" and len(options) != count)):
        raise ValueError("Invalid question configuration.")
    field_prefix = f"{prefix}_"
    if any(not valid_option_index(name[len(field_prefix):], count) for name in post if name.startswith(field_prefix)):
        raise ValueError("Invalid answer field.")
    values = []
    for index in range(count):
        posted = post.getlist(f"{field_prefix}{index}")
        if kind == "multiselect":
            if len(posted) > 1 or (posted and posted[0] != "1"):
                raise ValueError("Invalid multiple-choice value.")
            if posted:
                values.append(str(index))
            continue
        if len(posted) > 1:
            raise ValueError("Invalid answer field.")
        value = posted[0].strip() if posted else ""
        if kind in TEXT_ENTRY_KINDS:
            if len(value) > MAX_ENTRY_LENGTH or "\n" in value or "\r" in value:
                raise ValueError("A blank answer is too long.")
        elif value and not valid_option_index(value, len(options)):
            raise ValueError("Invalid option.")
        values.append(value)
    if kind == "multiselect":
        if len(values) > question.points:
            raise ValueError(f"Select no more than {question.points} options.")
        if final and key.get("selection_rule") == "exact_correct_only" and 0 < len(values) < question.points:
            raise ValueError(f"Select exactly {question.points} options or leave the question unanswered.")
    if kind == "ordering" or (kind == "matching" and key.get("scoring_rule") not in REPEATABLE_MATCHING_RULES):
        chosen = [value for value in values if value]
        if len(chosen) != len(set(chosen)):
            raise ValueError("Use each option only once.")
    if sum(map(len, values)) > MAX_RESPONSE_LENGTH:
        raise ValueError("Answer is too long (maximum 5,000 characters).")
    return values
