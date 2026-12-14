"""Import authored chapter assessments into the fixed Exam engine."""

import re

from django.core.exceptions import ValidationError

from .fixed_questions import normalize_question, validate_question_set
from .models import Exam, Question


def _written_text(data, field):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"Assessment data requires {field}.")
    return value


def _open_row(question, key, slot):
    from question_engine.marking import validate_marking_model

    identifier = _written_text(question, "id")
    if (key.get("id") != identifier or question.get("kind") != Question.Kind.OPEN
            or question.get("options") != [] or question.get("hint") != ""):
        raise ValidationError(f"Assessment question {slot} must be an open response without hints.")
    points = question.get("points")
    rubric = key.get("rubric")
    if (type(points) is not int or points < 1 or not isinstance(rubric, list) or not rubric
            or any(not isinstance(item, dict) or type(item.get("points")) is not int or item["points"] < 1
                   or not isinstance(item.get("criterion"), str) or not item["criterion"].strip()
                   for item in rubric)):
        raise ValidationError(f"Assessment question {slot} has invalid marks or criteria.")
    interaction = {"grading_rule": _written_text(key, "grading_rule")}
    if "marking_model" in key:
        try:
            validate_marking_model(key["marking_model"], rubric, points)
        except ValueError as exc:
            raise ValidationError(f"Assessment question {slot} has an invalid marking model.") from exc
        interaction["marking_model"] = key["marking_model"]
    elif sum(item["points"] for item in rubric) != points:
        raise ValidationError(f"Assessment question {slot} has inconsistent rubric marks.")
    group = _written_text(question, "group")
    if len(group) > Question._meta.get_field("subtopic").max_length:
        raise ValidationError(f"Assessment question {slot} has a group title that is too long.")
    return {
        "slot": slot,
        "kind": Question.Kind.OPEN,
        "grading_mode": Question.GradingMode.AI,
        "points": points,
        "stem": _written_text(question, "prompt"),
        "subtopic": group,
        "interaction": interaction,
        "options": [],
        "correct_option": None,
        "rubric": rubric,
        "model_answer": _written_text(key, "answer"),
        "answer_explanation": _written_text(key, "feedback"),
        "portable_data": {"id": identifier, "question": question, "key": key},
    }


def _mcq_row(question, key, slot):
    """The portable key is one-based. The fixed engine stores a zero-based option index."""
    identifier = _written_text(question, "id")
    options = question.get("options")
    if (key.get("id") != identifier or question.get("hint") != ""
            or not isinstance(options, list) or not all(isinstance(value, str) for value in options)
            or type(question.get("points")) is not int or type(key.get("answer")) is not int):
        raise ValidationError(f"Assessment question {slot} has invalid options, key or hint.")
    row = normalize_question({
        "slot": slot,
        "kind": Question.Kind.MCQ,
        "points": question["points"],
        "stem": _written_text(question, "prompt"),
        "subtopic": _written_text(question, "group"),
        "options": options,
        "correct_option_number": key["answer"],
        "rubric": key.get("rubric"),
        "answer_explanation": _written_text(key, "feedback"),
    }, reference=f"Assessment question {slot}")
    row["portable_data"] = {"id": identifier, "question": question, "key": key}
    return row


def _question_rows(questions, keys):
    if not isinstance(questions, list) or not isinstance(keys, list) or len(questions) != len(keys):
        raise ValidationError("Assessment questions and keys must be ordered lists of equal length.")
    rows = []
    identifiers = set()
    for slot, (question, key) in enumerate(zip(questions, keys), 1):
        if not isinstance(question, dict) or not isinstance(key, dict):
            raise ValidationError(f"Assessment question {slot} is not an object.")
        build_row = _mcq_row if question.get("kind") == Question.Kind.MCQ else _open_row
        row = build_row(question, key, slot)
        identifier = row["portable_data"]["id"]
        if identifier in identifiers:
            raise ValidationError(f"Assessment question {slot} repeats an identifier.")
        identifiers.add(identifier)
        rows.append(row)
    return validate_question_set(rows)


def _student_instructions(content, suggested_minutes):
    """Project Markdown paragraphs to plain text. The exam renders its configured timer."""
    if not isinstance(content, str) or not content.strip():
        raise ValidationError("Assessment instructions are required.")
    body = re.sub(r"\A# [^\n]+\n\s*", "", content)
    timing = rf"(?:Suggested time|Time allowed): {suggested_minutes} minutes\.[ \t]*"
    return re.sub(timing, "", body, count=1).replace("**", "").strip()


def _assert_exam_matches(exam, rows):
    stored = list(exam.questions.filter(invitation__isnull=True).order_by("slot"))
    if len(stored) != len(rows):
        raise ValidationError("The imported assessment no longer matches its authored question set.")
    for question, row in zip(stored, rows):
        if any(getattr(question, field) != expected for field, expected in row.items()) or question.image:
            raise ValidationError(f"Assessment question {question.slot} differs from its imported key or prompt.")


def _validate_policy(unit, grade):
    minutes = unit.get("suggested_minutes")
    if (unit.get("type") != "assessment" or unit.get("untimed") is not False or unit.get("separate_exam") is not True
            or unit.get("feedback_policy") != "after_teacher_release" or type(minutes) is not int
            or not 1 <= minutes <= 1440):
        raise ValidationError("The archive has an invalid assessment timing or release policy.")
    if unit.get("chapter_id") == Exam.IGCSE_SOFTWARE_CHAPTER_ID and (
            unit.get("id") != Exam.IGCSE_SOFTWARE_UNIT_ID or grade != Exam.Grade.NINE
            or minutes != 50 or unit.get("attempt_policy") != "one_attempt"):
        raise ValidationError("IGCSE Software requires A01 for Grade 9 with one 50-minute attempt.")


def validate_stored_assessment(exam):
    _validate_policy(exam.portable_data, exam.grade)
    questions, keys = [], []
    for metadata in (exam.questions.filter(invitation__isnull=True)
                     .order_by("slot").values_list("portable_data", flat=True)):
        questions.append(metadata.get("question"))
        keys.append(metadata.get("key"))
    rows, count, points = _question_rows(questions, keys)
    if (exam.mode != Exam.Mode.FIXED or count != exam.portable_data.get("question_count")
            or points != exam.portable_data.get("marks")):
        raise ValidationError("The imported assessment metadata does not match the fixed exam.")
    _assert_exam_matches(exam, rows)
    return rows, count, points


def import_portable_assessment(chapter, unit, questions, keys, content, *, dry_run=False):
    """Validate and stage an Exam draft, sharing the chapter import transaction."""
    _validate_policy(unit, chapter.course.grade)
    minutes = unit["suggested_minutes"]
    identifier = _written_text(unit, "id")
    title = _written_text(unit, "title")
    rows, count, points = _question_rows(questions, keys)
    if (count, points) != (unit.get("question_count"), unit.get("marks")):
        raise ValidationError("Assessment totals do not match the archive manifest.")
    exam_fields = {
        "title": title,
        "subject": chapter.course.subject,
        "grade": chapter.course.grade,
        "mode": Exam.Mode.FIXED,
        "question_count": count,
        "total_points": points,
        "student_instructions": _student_instructions(content, minutes),
        "portable_data": {**unit, "id": identifier, "content": content},
    }
    existing = chapter.assessment if chapter.assessment_id else None
    if existing:
        if existing.published or existing.answers_released or existing.invitation_set.exists():
            raise ValidationError("The existing assessment is no longer an untouched draft.")
        if any(getattr(existing, field) != expected for field, expected in exam_fields.items()):
            raise ValidationError("The chapter already links a different assessment.")
        _assert_exam_matches(existing, rows)
        return existing
    if Exam.objects.filter(title=title, grade=chapter.course.grade, subject=chapter.course.subject).exists():
        raise ValidationError("An assessment with this title already exists outside the imported chapter.")

    exam = Exam(**exam_fields, duration_minutes=minutes, created_by=chapter.course.created_by,
                auto_structure=False, published=False, answers_released=False)
    exam.full_clean()
    if dry_run:
        return None
    exam.save()
    Question.objects.bulk_create(Question(exam=exam, **row) for row in rows)
    return exam
