"""Adapt lesson practice to the shared question engine."""

import json

from django.templatetags.static import static

from question_engine import (
    grade_single_choice,
    grade_structured,
    public_controls,
    read_structured_answer,
    structured_answer_rows,
)

from .short_answers import matches_short_answer
from .templatetags.course_content import DIAGRAMS


def read_lesson_answer(post, question):
    if question.is_structured:
        values = read_structured_answer(post, question, prefix=f"q_{question.pk}", final=True)
        if not any(values):
            raise ValueError("Enter an answer before submitting.")
        return json.dumps(values, ensure_ascii=False)

    text = post.get("answer", "").strip()
    if not text and question.kind != question.Kind.MCQ:
        raise ValueError("Enter an answer before submitting.")
    limit = 2000 if question.kind == question.Kind.OPEN else 500
    if not text or len(text) > limit or (question.kind == question.Kind.MCQ and text not in ("1", "2", "3", "4")):
        raise ValueError("Enter an answer of the allowed length and choose a valid option.")
    return text


def prepare_structured_controls(question):
    if not question.is_structured:
        return
    question.interaction_view = public_controls(question)
    slug = question.interaction_view.get("diagram_slug")
    if slug and slug in DIAGRAMS:
        question.diagram_alt, path = DIAGRAMS[slug]
        question.diagram_url = static(path)


def grade_objective_answer(question, answer):
    """Grade a normalized answer against the existing lesson key."""
    if question.is_structured:
        return grade_structured(question, json.loads(answer))
    if question.kind == question.Kind.MCQ:
        return grade_single_choice(question, answer)
    if question.kind == question.Kind.SHORT:
        correct = matches_short_answer(answer, question.accepted_answers, question.prompt)
        score = question.points if correct else 0
        return {"score": score, "criteria": [score],
                "explanation": "Correct answer." if correct else "This answer did not match the marking key."}
    raise ValueError("This question requires teacher or AI grading.")


def prepare_structured_result(question, answer):
    try:
        values = json.loads(answer.answer)
    except (TypeError, ValueError):
        values = []
    question.structured_answer_rows = structured_answer_rows(question, values)
