"""Parse teacher-authored fixed exam questions without rewriting their wording."""
from pathlib import Path
from random import SystemRandom
import re

from django.core.exceptions import ValidationError

from question_engine.interactions import MAX_STRUCTURED_ITEMS

from .syllabus import extract_syllabus_text


XLSX_COLUMNS = (
    "number", "kind", "grading_mode", "points", "topic", "question", "answer_items", "requires_image", "option_1", "option_2",
    "option_3", "option_4", "correct_option", "criteria", "model_answer",
    "topic_explanation", "answer_explanation", "ordering_rule", "matching_rule", "cloze_group_sizes",
)
MAX_QUESTIONS = 1000
MAX_FILE_BYTES = 10 * 1024 * 1024
QUESTION_HEADER = re.compile(r"(?im)^[ \t]*(?:Question|Вопрос)[ \t]+(\d+)\b[^\r\n]*")
MARKS = re.compile(r"(?i)[\[(][ \t]*(\d+)[ \t]*(?:marks?|балл(?:а|ов)?)[ \t]*[\])]")
KEY_MARKER = re.compile(r"(?im)^[ \t]*\[\[(MODEL ANSWER|CRITERIA|TOPIC EXPLANATION|ANSWER EXPLANATION)\]\][ \t]*$")
DOCUMENT_FOOTER = re.compile(r"(?im)^[ \t]*(?:Assessment configuration|Create all six questions)\b.*$")
TEACHER_LINE = re.compile(r"(?im)^[ \t]*(?:Question[ \t]+type[ \t]*:.*|IMPORTANT[ \t]*:[ \t]*Insert[ \t]+(?:the[ \t]+)?supplied[ \t]+image.*)(?:\r?\n)?")


def _text(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value.strip() if isinstance(value, str) else "" if value is None else str(value).strip()


def _positive_int(value, label, reference):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", _text(value)):
        raise ValidationError(f"{reference}: {label} must be a positive whole number.")
    number = int(_text(value))
    if not 1 <= number <= 32767:
        raise ValidationError(f"{reference}: {label} must be between 1 and 32767.")
    return number


def _criteria(value, points, reference):
    if isinstance(value, list):
        rows = value
    else:
        rows = []
        for line in _text(value).splitlines():
            if not line.strip():
                continue
            match = re.fullmatch(r"\s*(\d+)\s*:\s*(.+?)\s*", line)
            if not match:
                raise ValidationError(f"{reference}: write each criterion as '1: Description'.")
            rows.append({"criterion": match.group(2), "points": int(match.group(1))})
    normalized = []
    for row in rows:
        if not isinstance(row, dict) or not _text(row.get("criterion")):
            raise ValidationError(f"{reference}: every criterion needs a description.")
        normalized.append({"criterion": _text(row["criterion"]),
                           "points": _positive_int(row.get("points"), "Criterion points", reference)})
    if normalized and sum(row["points"] for row in normalized) != points:
        raise ValidationError(f"{reference}: criterion points must add up to {points}.")
    return normalized


def _key(value):
    return " ".join(value.casefold().split())


def _validate_trace_layout(stem, reference):
    """The renderer edits the second Markdown table and expects three blank rows."""
    tables = []
    lines = []
    for line in stem.splitlines() + [""]:
        if line.count("|") >= 2:
            lines.append([cell.strip() for cell in line.strip().strip("|").split("|")])
        elif lines:
            tables.append(lines)
            lines = []
    if (len(tables) != 2 or any(
            len(table) < 2 or any(len(row) != len(table[0]) for row in table)
            or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in table[1])
            for table in tables)):
        raise ValidationError(f"{reference}: trace layout needs exactly two Markdown tables.")
    header, _, *rows = tables[1]
    if (len(header) != 5 or header[:3] != ["Iteration", "ACC", "IX"]
            or not re.fullmatch(r"Contents of address [1-9][0-9]*", header[3])
            or header[4] != "Does JPN jump?"
            or len(rows) != 3 or [row[0] for row in rows] !=
            ["1", "2, if executed", "3, if executed"]
            or any(any(cell for cell in row[1:]) for row in rows)):
        raise ValidationError(f"{reference}: trace answer table needs the expected columns and three blank rows.")


def _structured_answer(kind, stem, points, value, reference, options_hint=None, ordering_rule="",
                       matching_rule="", cloze_group_sizes=None, custom_rubric=None):
    if points > MAX_STRUCTURED_ITEMS:
        raise ValidationError(f"{reference}: use no more than {MAX_STRUCTURED_ITEMS} answer items.")
    lines = [_text(line) for line in _text(value).splitlines() if _text(line)]
    grouped_cloze = bool(cloze_group_sizes)
    exact_cloze = kind == "cloze" and points == 1 and len(lines) > 1
    if ordering_rule == "exact_only" and kind == "ordering":
        if not 3 <= len(lines) <= MAX_STRUCTURED_ITEMS:
            raise ValidationError(f"{reference}: exact-only ordering needs 3 to {MAX_STRUCTURED_ITEMS} items.")
    elif ordering_rule == "paired_2_of_4" or matching_rule == "classification_2_of_4":
        if points != 2 or len(lines) != 4:
            raise ValidationError(f"{reference}: this scoring rule needs four items worth two points.")
    elif exact_cloze or grouped_cloze:
        if len(lines) > MAX_STRUCTURED_ITEMS:
            raise ValidationError(f"{reference}: use no more than {MAX_STRUCTURED_ITEMS} answer items.")
    elif len(lines) != points:
        raise ValidationError(f"{reference}: answer_items needs exactly {points} lines, one per answer.")
    options_hint = ([_text(item) for item in options_hint if _text(item)]
                    if isinstance(options_hint, list) else [])
    if kind == "cloze":
        if grouped_cloze and (len(cloze_group_sizes) != points or sum(cloze_group_sizes) != len(lines)):
            raise ValidationError(f"{reference}: cloze groups must cover every blank and match {points} points.")
        markers = re.findall(r"\[\[([^\[\]]*)\]\]", stem)
        if markers != [str(index) for index in range(1, len(lines) + 1)]:
            raise ValidationError(f"{reference}: use [[1]] through [[{len(lines)}]] once each in order.")
        answers = []
        for index, line in enumerate(lines, 1):
            alternatives = [_text(part) for part in line.split("|")]
            if (any(not part or len(part) > 120 for part in alternatives)
                    or len({_key(part) for part in alternatives}) != len(alternatives)):
                raise ValidationError(f"{reference}: blank {index} needs different answers up to 120 characters, separated by |.")
            answers.append(alternatives)
        if grouped_cloze:
            rubric = _criteria(custom_rubric, points, reference)
            if rubric and (len(rubric) != points or any(row["points"] != 1 for row in rubric)):
                raise ValidationError(f"{reference}: grouped blanks need one point per criterion.")
            if not rubric:
                rubric = []
                start = 1
                for size in cloze_group_sizes:
                    label = f"Blank {start}" if size == 1 else f"Blanks {start}–{start + size - 1}"
                    rubric.append({"criterion": f"{label} correct", "points": 1})
                    start += size
        else:
            rubric = ([{"criterion": "All blanks correct", "points": 1}] if exact_cloze else
                      [{"criterion": f"Blank {index}: {choices[0]}", "points": 1}
                       for index, choices in enumerate(answers, 1)])
        model_answer = "\n".join(f"{index}. {choices[0]}" for index, choices in enumerate(answers, 1))
        interaction = {"answers": answers}
        if grouped_cloze:
            interaction.update({"scoring_rule": "grouped_cloze_v1", "group_sizes": cloze_group_sizes})
        elif exact_cloze:
            interaction["scoring_rule"] = "exact_only"
        return interaction, [], rubric, model_answer

    if kind == "ordering":
        if points < 3 and ordering_rule != "paired_2_of_4":
            raise ValidationError(f"{reference}: ordering needs at least three items and three points.")
        if len({_key(item) for item in lines}) != len(lines):
            raise ValidationError(f"{reference}: ordering needs different nonempty items.")
        if len(options_hint) == len(lines) and set(options_hint) == set(lines):
            options = list(options_hint)
        else:
            options = list(lines)
            SystemRandom().shuffle(options)
            if options == lines:
                options = options[1:] + options[:1]
        answers = [options.index(item) for item in lines]
        rubric = ([{"criterion": "Complete correct order: 2 points; otherwise 1 point if the first two or last two positions are correct; otherwise 0 points", "points": 2}]
                  if ordering_rule == "paired_2_of_4" else
                  [{"criterion": "All items in the correct order", "points": points}]
                  if ordering_rule == "exact_only" else
                  [{"criterion": f"Position {index}: {item}", "points": 1}
                   for index, item in enumerate(lines, 1)])
        model_answer = "\n".join(f"{index}. {item}" for index, item in enumerate(lines, 1))
        interaction = {"answers": answers}
        if ordering_rule:
            interaction["scoring_rule"] = ordering_rule
        return interaction, options, rubric, model_answer

    if points < 2:
        raise ValidationError(f"{reference}: matching needs at least two pairs and two points.")
    pairs = []
    for index, line in enumerate(lines, 1):
        if "=>" not in line:
            raise ValidationError(f"{reference}: pair {index} must use 'left => right'.")
        left, right = [_text(part) for part in line.split("=>", 1)]
        if not left or not right:
            raise ValidationError(f"{reference}: pair {index} needs both sides.")
        pairs.append((left, right))
    left_items = [left for left, _ in pairs]
    right_items = [right for _, right in pairs]
    classification = matching_rule == "classification_2_of_4"
    if (len({_key(item) for item in left_items}) != len(left_items)
            or len({_key(item) for item in right_items}) != (2 if classification else points)):
        raise ValidationError(f"{reference}: matching needs unique items on each side.")
    if classification:
        categories = list(dict.fromkeys(right_items))
        if len(options_hint) == 2 and set(options_hint) == set(categories):
            options = list(options_hint)
        else:
            options = categories
        answers = [options.index(right) for right in right_items]
        rubric = [{"criterion": "Four correct classifications: 2 points; two or three correct: 1 point; zero or one correct: 0 points", "points": 2}]
        model_answer = "\n".join(f"{left} → {right}" for left, right in pairs)
        return {"left": left_items, "answers": answers, "scoring_rule": matching_rule}, options, rubric, model_answer
    if len(options_hint) == points and set(options_hint) == set(right_items):
        options = list(options_hint)
    else:
        options = list(right_items)
        SystemRandom().shuffle(options)
    answers = [options.index(right) for right in right_items]
    rubric = [{"criterion": f"{left} → {right}", "points": 1} for left, right in pairs]
    model_answer = "\n".join(f"{left} → {right}" for left, right in pairs)
    return {"left": left_items, "answers": answers}, options, rubric, model_answer


def _multiselect_answer(options, points, value, reference, selection_rule=""):
    if (len(options) != 4 or any(not option for option in options)
            or len({_key(option) for option in options}) != 4):
        raise ValidationError(f"{reference}: multiselect needs four different, nonempty options.")
    parts = [_text(part) for part in _text(value).split(",")]
    if (len(parts) not in (2, 3) or any(part not in ("1", "2", "3", "4") for part in parts)
            or len(set(parts)) != len(parts)):
        raise ValidationError(f"{reference}: list two or three different correct option numbers, e.g. 1,3.")
    if points != len(parts):
        raise ValidationError(f"{reference}: points must equal the number of correct options ({len(parts)}).")
    answers = sorted(int(part) - 1 for part in parts)
    if selection_rule not in ("", "exact_correct_only"):
        raise ValidationError(f"{reference}: unsupported multiple-selection rule.")
    rubric = [{"criterion": (
        f"Select exactly {points} options; 1 point per correct choice, no penalty for incorrect choices"
        if selection_rule == "exact_correct_only" else
        "Correct choices minus incorrect choices (minimum 0)"), "points": points}]
    model_answer = "\n".join(f"{index + 1}. {options[index]}" for index in answers)
    interaction = {"answers": answers}
    if selection_rule:
        interaction["selection_rule"] = selection_rule
    return interaction, rubric, model_answer


def answer_items_from_question(question):
    """Show the stored key in the draft editor and revalidate it before publication."""
    if not isinstance(question.interaction, dict):
        raise ValidationError(f"Question {question.slot}: invalid saved answer key.")
    if question.kind == "cloze":
        answers = question.interaction.get("answers", [])
        if not isinstance(answers, list) or any(not isinstance(row, list) for row in answers):
            raise ValidationError(f"Question {question.slot}: invalid saved blank answers.")
        return "\n".join("|".join(map(str, row)) for row in answers)
    if question.kind == "matching":
        left = question.interaction.get("left", [])
        answers = question.interaction.get("answers", [])
        if (not isinstance(left, list) or not isinstance(answers, list)
                or len(left) != len(answers) or not isinstance(question.options, list)):
            raise ValidationError(f"Question {question.slot}: invalid saved matching pairs.")
        try:
            return "\n".join(f"{item} => {question.options[index]}" for item, index in zip(left, answers))
        except (IndexError, TypeError) as exc:
            raise ValidationError(f"Question {question.slot}: invalid saved matching pairs.") from exc
    if question.kind == "multiselect":
        answers = question.interaction.get("answers", [])
        if not isinstance(answers, list) or any(type(index) is not int for index in answers):
            raise ValidationError(f"Question {question.slot}: invalid saved selected answers.")
        return ",".join(str(index + 1) for index in answers)
    if question.kind == "ordering":
        answers = question.interaction.get("answers", [])
        if not isinstance(answers, list) or not isinstance(question.options, list):
            raise ValidationError(f"Question {question.slot}: invalid saved ordering key.")
        try:
            return "\n".join(question.options[index] for index in answers)
        except (IndexError, TypeError) as exc:
            raise ValidationError(f"Question {question.slot}: invalid saved ordering key.") from exc
    return ""


def normalize_question(data, *, reference="Question"):
    """Return model fields from manual or spreadsheet input (1-based answer key)."""
    slot = _positive_int(data.get("slot"), "Position", reference)
    points = _positive_int(data.get("points"), "Points", reference)
    kind = _text(data.get("kind") or "open").lower()
    if kind not in ("open", "mcq", "cloze", "matching", "multiselect", "ordering"):
        raise ValidationError(f"{reference}: unsupported question type.")
    selection_rule = _text(data.get("selection_rule"))
    if kind != "multiselect" and selection_rule:
        raise ValidationError(f"{reference}: selection rule requires a multiselect question.")
    ordering_rule = _text(data.get("ordering_rule"))
    if ordering_rule and (kind != "ordering" or ordering_rule not in ("exact_only", "paired_2_of_4")):
        raise ValidationError(f"{reference}: unsupported ordering rule.")
    matching_rule = _text(data.get("matching_rule"))
    if matching_rule and (kind != "matching" or matching_rule != "classification_2_of_4"):
        raise ValidationError(f"{reference}: unsupported matching rule.")
    group_input = data.get("cloze_group_sizes")
    group_values = (group_input if isinstance(group_input, list) else _text(group_input).split(",")
                    if _text(group_input) else [])
    cloze_group_sizes = [_positive_int(value, "Cloze group size", reference) for value in group_values]
    if cloze_group_sizes and kind != "cloze":
        raise ValidationError(f"{reference}: cloze groups require a fill-in-the-blanks question.")
    response_layout = _text(data.get("response_layout"))
    if response_layout and (kind != "open" or response_layout not in ("trace_table_v1", "open_parts_v1")):
        raise ValidationError(f"{reference}: unsupported open-answer layout.")
    response_parts = data.get("response_parts") or []
    if response_layout == "open_parts_v1":
        if (not isinstance(response_parts, list) or not 2 <= len(response_parts) <= 5
                or any(not isinstance(part, dict) or set(part) != {"key", "multiline"}
                       or part["key"] != chr(ord("a") + index)
                       or type(part["multiline"]) is not bool
                       for index, part in enumerate(response_parts))):
            raise ValidationError(f"{reference}: open answer parts must be consecutive (a) through (e).")
    elif response_parts:
        raise ValidationError(f"{reference}: answer parts require the open-parts layout.")
    grading_mode = _text(data.get("grading_mode") or "ai").lower()
    if grading_mode not in ("ai", "manual"):
        raise ValidationError(f"{reference}: grading mode must be 'ai' or 'manual'.")
    stem = _text(data.get("stem"))
    if not stem:
        raise ValidationError(f"{reference}: question text is required.")
    if response_layout == "trace_table_v1":
        _validate_trace_layout(stem, reference)
    if response_layout == "open_parts_v1" and re.findall(r"(?m)^\(([a-e])\)\s", stem) != [
            part["key"] for part in response_parts]:
        raise ValidationError(f"{reference}: question text must contain each labeled answer part in order.")
    subtopic = _text(data.get("subtopic"))
    if len(subtopic) > 200:
        raise ValidationError(f"{reference}: topic is longer than 200 characters.")
    interaction = {}
    if kind in ("cloze", "matching", "ordering"):
        if grading_mode == "manual":
            raise ValidationError(f"{reference}: structured questions use automatic grading.")
        interaction, options, rubric, model_answer = _structured_answer(
            kind, stem, points, data.get("answer_items"), reference,
            (data.get("options_hint") or data.get("options")) if kind == "ordering" else data.get("options"),
            ordering_rule, matching_rule, cloze_group_sizes, data.get("rubric"))
        correct_option = 0
    elif kind == "multiselect":
        if grading_mode == "manual":
            raise ValidationError(f"{reference}: multiselect uses automatic grading.")
        if _text(data.get("correct_option_number")) not in ("", "0"):
            raise ValidationError(f"{reference}: use answer_items for all correct options.")
        options = [_text(value) for value in data.get("options", [])]
        interaction, rubric, model_answer = _multiselect_answer(
            options, points, data.get("answer_items"), reference, selection_rule)
        correct_option = 0
    else:
        if _text(data.get("answer_items")):
            raise ValidationError(f"{reference}: set a structured type when using answer_items.")
        options = [_text(value) for value in data.get("options", [])]
        model_answer = _text(data.get("model_answer"))
        rubric = _criteria(data.get("rubric"), points, reference)
    if kind == "mcq":
        if grading_mode == "manual":
            raise ValidationError(f"{reference}: multiple-choice questions use automatic grading; choose AI grading.")
        if len(options) != 4 or any(not option for option in options) or len(set(options)) != 4:
            raise ValidationError(f"{reference}: multiple choice needs four different, nonempty options.")
        key = _text(data.get("correct_option_number")).upper()
        if key in ("A", "B", "C", "D"):
            key = str("ABCD".index(key) + 1)
        if key not in ("1", "2", "3", "4"):
            raise ValidationError(f"{reference}: correct option must be 1–4 or A–D.")
        correct_option = int(key) - 1
        model_answer = options[correct_option]
        if not rubric:
            rubric = [{"criterion": "Correct answer", "points": points}]
        elif len(rubric) != 1:
            raise ValidationError(f"{reference}: multiple-choice questions need exactly one marking criterion.")
    elif kind == "open":
        if any(options) or _text(data.get("correct_option_number")) not in ("", "0"):
            raise ValidationError(f"{reference}: open questions cannot have choice options or a choice key.")
        options = []
        correct_option = 0
        if not rubric:
            rubric = [{"criterion": "Correct and complete answer", "points": points}]
        if response_layout:
            interaction = {"response_layout": response_layout}
            if response_layout == "open_parts_v1":
                interaction["parts"] = response_parts
    image_flag = data.get("requires_image", False)
    if isinstance(image_flag, str):
        image_flag = image_flag.strip().lower()
        if image_flag not in ("", "0", "no", "false", "n", "нет", "1", "yes", "true", "y", "да"):
            raise ValidationError(f"{reference}: requires_image must be yes or no.")
        image_flag = image_flag in ("1", "yes", "true", "y", "да")
    return {
        "slot": slot, "kind": kind, "grading_mode": grading_mode, "points": points, "subtopic": subtopic, "stem": stem,
        "options": options, "interaction": interaction, "correct_option": correct_option, "rubric": rubric,
        "model_answer": model_answer,
        "subtopic_explanation": _text(data.get("subtopic_explanation")),
        "answer_explanation": _text(data.get("answer_explanation")),
        "requires_image": bool(image_flag),
    }


def validate_question_set(rows, *, require_questions=True):
    rows = sorted(rows, key=lambda row: row["slot"])
    if require_questions and not rows:
        raise ValidationError("Add or upload at least one fixed question before publishing.")
    if len(rows) > MAX_QUESTIONS:
        raise ValidationError(f"Use no more than {MAX_QUESTIONS} questions in one exam.")
    slots = [row["slot"] for row in rows]
    if slots != list(range(1, len(rows) + 1)):
        raise ValidationError("Question positions must be consecutive from 1 without duplicates.")
    stems = [" ".join(row["stem"].casefold().split()) for row in rows]
    if len(stems) != len(set(stems)):
        raise ValidationError("The fixed exam contains duplicate question text.")
    total = sum(row["points"] for row in rows)
    if total > 9999:
        raise ValidationError("The total cannot exceed 9999 points.")
    return rows, len(rows), total


def validate_stored_questions(exam):
    if exam.portable_data:
        from .portable_assessment import validate_stored_assessment

        return validate_stored_assessment(exam)
    rows = []
    for question in exam.questions.filter(invitation__isnull=True).order_by("slot"):
        row = normalize_question({
            "slot": question.slot, "kind": question.kind, "grading_mode": question.grading_mode,
            "points": question.points,
            "subtopic": question.subtopic, "stem": question.stem, "options": question.options,
            "options_hint": question.options if question.kind == "ordering" else None,
            "correct_option_number": question.correct_option + 1 if question.kind == "mcq" and question.correct_option is not None else "",
            "rubric": question.rubric, "model_answer": question.model_answer,
            "answer_items": answer_items_from_question(question),
            "cloze_group_sizes": (question.interaction or {}).get("group_sizes", []),
            "response_layout": (question.interaction or {}).get("response_layout", ""),
            "response_parts": (question.interaction or {}).get("parts", []),
            "selection_rule": (question.interaction or {}).get("selection_rule", ""),
            "ordering_rule": (question.interaction or {}).get("scoring_rule", "")
            if question.kind == "ordering" else "",
            "matching_rule": (question.interaction or {}).get("scoring_rule", "")
            if question.kind == "matching" else "",
            "subtopic_explanation": question.subtopic_explanation,
            "answer_explanation": question.answer_explanation,
            "requires_image": question.requires_image,
        }, reference=f"Question {question.slot}")
        if (question.rubric != row["rubric"] or question.model_answer != row["model_answer"]
                or question.options != row["options"] or question.interaction != row["interaction"]):
            raise ValidationError(f"Question {question.slot} has an invalid marking key. Save it in the editor first.")
        if question.requires_image and not question.image:
            raise ValidationError(f"Question {question.slot} refers to a supplied image. Attach its image before publishing.")
        rows.append(row)
    return validate_question_set(rows)


def _read_xlsx(upload):
    from openpyxl import load_workbook

    try:
        upload.seek(0)
        book = load_workbook(upload, read_only=True, data_only=True)
        sheet = book.active
        iterator = sheet.iter_rows(values_only=True)
        header = next(iterator, None)
        if not header:
            raise ValidationError("The spreadsheet is empty.")
        names = [_text(value).lower().replace(" ", "_") for value in header]
        if len(names) != len(set(name for name in names if name)):
            raise ValidationError("The spreadsheet has duplicate column names.")
        if not {"points", "question"}.issubset(names):
            raise ValidationError("The first row must include 'points' and 'question' columns. Download the template.")
        rows = []
        for line_number, cells in enumerate(iterator, 2):
            if not any(value is not None and _text(value) for value in cells):
                continue
            if len(rows) >= MAX_QUESTIONS:
                raise ValidationError(f"Use no more than {MAX_QUESTIONS} questions in one exam.")
            record = dict(zip(names, cells))
            options = [record.get(f"option_{number}") for number in range(1, 5)]
            row = normalize_question({
                "slot": record.get("number") or len(rows) + 1,
                "kind": record.get("kind") or ("mcq" if any(_text(option) for option in options) else "open"),
                "grading_mode": record.get("grading_mode") or "ai",
                "points": record.get("points"), "subtopic": record.get("topic"),
                "stem": record.get("question"), "options": options,
                "answer_items": record.get("answer_items"),
                "ordering_rule": record.get("ordering_rule"),
                "matching_rule": record.get("matching_rule"),
                "cloze_group_sizes": record.get("cloze_group_sizes"),
                "requires_image": record.get("requires_image"),
                "correct_option_number": record.get("correct_option"),
                "rubric": record.get("criteria"), "model_answer": record.get("model_answer"),
                "subtopic_explanation": record.get("topic_explanation"),
                "answer_explanation": record.get("answer_explanation"),
            }, reference=f"Spreadsheet row {line_number}")
            rows.append(row)
        book.close()
        return validate_question_set(rows)[0]
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("Could not read the XLSX file. Download the template and check the workbook.") from exc
    finally:
        upload.seek(0)


def _read_text(upload):
    source = extract_syllabus_text(upload)
    matches = list(QUESTION_HEADER.finditer(source))
    if not matches:
        raise ValidationError("No 'Question 1 ... [3 marks]' headings were found. Use the documented question format.")
    rows = []
    for index, match in enumerate(matches):
        heading = match.group(0)
        marks = MARKS.search(heading)
        if not marks:
            raise ValidationError(f"Question {match.group(1)}: add points to the heading, for example '[3 marks]'.")
        block = source[match.start():matches[index + 1].start() if index + 1 < len(matches) else len(source)].strip()
        footer = DOCUMENT_FOOTER.search(block)
        if footer:
            block = block[:footer.start()].rstrip()
        markers = list(KEY_MARKER.finditer(block))
        raw_stem = block[:markers[0].start()].strip() if markers else block
        requires_image = bool(re.search(r"(?im)^[ \t]*IMPORTANT[ \t]*:[ \t]*Insert[ \t]+(?:the[ \t]+)?supplied[ \t]+image", raw_stem))
        manual = bool(re.search(r"(?im)^[ \t]*Question[ \t]+type[ \t]*:[^\r\n]*(?:file[ \t]+upload|manually[ \t]+marked)", raw_stem))
        stem = TEACHER_LINE.sub("", raw_stem).strip()
        metadata = {}
        for marker_index, marker in enumerate(markers):
            end = markers[marker_index + 1].start() if marker_index + 1 < len(markers) else len(block)
            metadata[marker.group(1).upper()] = block[marker.end():end].strip()
        rows.append(normalize_question({
            "slot": match.group(1), "kind": "open", "points": marks.group(1),
            "grading_mode": "manual" if manual else "ai", "requires_image": requires_image,
            "stem": stem, "model_answer": metadata.get("MODEL ANSWER"),
            "rubric": metadata.get("CRITERIA"),
            "subtopic_explanation": metadata.get("TOPIC EXPLANATION"),
            "answer_explanation": metadata.get("ANSWER EXPLANATION"),
        }, reference=f"Question {match.group(1)}"))
    return validate_question_set(rows)[0]


def read_fixed_questions(upload):
    extension = Path(upload.name).suffix.lower()
    if upload.size == 0 or upload.size > MAX_FILE_BYTES:
        raise ValidationError("The file must be nonempty and no larger than 10 MB.")
    if extension in (".xlsx", ".docx", ".pdf"):
        try:
            upload.seek(0)
            if extension == ".xlsx":
                from openpyxl import load_workbook

                book = load_workbook(upload, read_only=False, data_only=True)
                has_images = any(sheet._images for sheet in book.worksheets)
                book.close()
            elif extension == ".docx":
                from docx import Document
                from docx.opc.constants import RELATIONSHIP_TYPE

                document = Document(upload)
                has_images = any(rel.reltype == RELATIONSHIP_TYPE.IMAGE for rel in document.part.rels.values())
            else:
                from pypdf import PdfReader

                reader = PdfReader(upload)
                has_images = any(len(page.images) for page in reader.pages)
        except Exception as exc:
            raise ValidationError("Could not inspect the uploaded file. Check its format.") from exc
        finally:
            upload.seek(0)
        if has_images:
            raise ValidationError("Embedded images cannot be assigned to questions automatically. Remove them from the file, import the text, then attach each image to its question in the editor.")
    if extension == ".xlsx":
        return _read_xlsx(upload)
    if extension in (".txt", ".pdf", ".docx"):
        return _read_text(upload)
    raise ValidationError("Upload XLSX, TXT, PDF or DOCX.")


def validate_question_image(upload):
    if not upload or not hasattr(upload, "read"):
        return
    if upload.size == 0 or upload.size > MAX_FILE_BYTES:
        raise ValidationError("The image must be nonempty and no larger than 10 MB.")
    extension = Path(upload.name).suffix.lower()
    upload.seek(0)
    header = upload.read(16)
    upload.seek(0)
    valid = (
        (extension == ".png" and header.startswith(b"\x89PNG\r\n\x1a\n"))
        or (extension in (".jpg", ".jpeg") and header.startswith(b"\xff\xd8\xff"))
        or (extension == ".webp" and header.startswith(b"RIFF") and header[8:12] == b"WEBP")
    )
    if not valid:
        raise ValidationError("Upload a PNG, JPEG or WebP image.")
