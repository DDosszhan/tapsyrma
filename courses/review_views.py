"""Student routes for adaptive review and the simulation library."""

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from question_engine import structured_answer_rows

from . import review
from .igcse_labs import published_labs
from .practice import grade_objective_answer, prepare_structured_controls, read_lesson_answer
from .simulations import simulation_catalog
from .views import _student


REVIEW_SALT = "courses.adaptive-review.v1"
REVIEW_LINK_MAX_AGE = 24 * 60 * 60
RECOMMENDATION_LIMIT = 30
RECEIPT_SESSION_KEY = "course_review_receipts"


class InvalidReviewAnswer(ValueError):
    """The answer fields did not match the current review question."""


def _review_token(student, path):
    return signing.dumps(
        [student.pk, path.course.pk, path.scope, path.candidate.pk, path.candidate.revision,
         path.review_count, path.snapshot],
        salt=REVIEW_SALT,
    )


def _review_card(student, path):
    lesson = path.source_question.lesson
    lesson_url = reverse("lesson_detail", args=[path.course.pk, lesson.section_id, lesson.pk])
    if path.mistake_count == 1:
        reason = "One earlier answer lost marks."
    else:
        reason = f"{path.mistake_count} earlier answers lost marks."
    if path.candidate is None:
        reason += " Revisit the lesson to review this topic."
    return {
        "label": path.label,
        "topics": path.topics,
        "course_title": path.course.title,
        "lesson_url": f"{lesson_url}#question-{path.source_question.pk}",
        "reason": reason,
        "due_at": path.due_at,
        "due": path.due,
        "start_url": reverse("course_review_question", args=[_review_token(student, path)])
        if path.due and path.candidate else None,
    }


@login_required
@require_GET
@never_cache
def course_review(request):
    student = _student(request)
    paths = review.recommendations(student, limit=RECOMMENDATION_LIMIT)
    return render(request, "courses/review.html", {
        "recommendations": [_review_card(student, path) for path in paths],
    })


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def review_question(request, token):
    student = _student(request)
    try:
        selection = signing.loads(
            token, salt=REVIEW_SALT, max_age=REVIEW_LINK_MAX_AGE,
        )
        if len(selection) == 6:
            # Old links are not bound to the whole group of due objectives.
            return redirect("course_review")
        student_id, course_id, scope, question_id, revision, count, snapshot = selection
    except signing.SignatureExpired:
        messages.info(request, "This review link expired. Choose an exercise from Review.")
        return redirect("course_review")
    except (signing.BadSignature, ValueError, TypeError) as exc:
        raise Http404 from exc
    if student.pk != student_id:
        raise Http404

    receipts = request.session.get(RECEIPT_SESSION_KEY, {})
    receipt = receipts.get(token)
    error = ""
    try:
        if request.method == "POST":
            if not receipt:
                grade = {}

                def evaluate(question):
                    try:
                        answer = read_lesson_answer(request.POST, question)
                    except ValueError as exc:
                        raise InvalidReviewAnswer(str(exc)) from exc
                    try:
                        grade.update(grade_objective_answer(question, answer))
                    except (KeyError, TypeError, ValueError) as exc:
                        raise review.ReviewUnavailable from exc
                    grade["answer"] = answer
                    return grade["score"]

                try:
                    result = review.record_review(
                        student, course_id, scope, question_id=question_id, revision=revision,
                        expected_count=count, expected_snapshot=snapshot, evaluate=evaluate,
                    )
                except InvalidReviewAnswer as exc:
                    error = str(exc)
                else:
                    receipts = dict(list(receipts.items())[-4:])
                    receipts[token] = {
                        "score": result.score,
                        "points": result.question.points,
                        "explanation": grade["explanation"],
                        "answer": grade["answer"],
                        "topics": result.topics,
                        "next_due": result.due_at.isoformat(),
                    }
                    request.session[RECEIPT_SESSION_KEY] = receipts
            if not error:
                return redirect("course_review_question", token=token)

        path = review.get_review_path(student, course_id, scope)
        if receipt is None:
            question = path.candidate
            if (not path.due or question is None or path.snapshot != snapshot or
                    (question.pk, question.revision, path.review_count) != (question_id, revision, count)):
                raise review.ReviewUnavailable
        else:
            # Rotation may have picked a different next question since submission.
            question = review.review_exercise(student, course_id, question_id, revision)
        prepare_structured_controls(question)
    except review.ReviewUnavailable:
        messages.info(request, "This exercise changed or is no longer due. Choose an exercise from Review.")
        return redirect("course_review")

    feedback = None
    if receipt:
        feedback = {**receipt, "next_due": parse_datetime(receipt["next_due"])}
        if question.is_structured:
            feedback["rows"] = structured_answer_rows(question, json.loads(receipt["answer"]))
        elif question.kind == question.Kind.MCQ:
            feedback["answer"] = question.options[int(receipt["answer"]) - 1]
    return render(request, "courses/review_question.html", {
        "question": question,
        "recommendation": _review_card(student, path),
        "topics": receipt["topics"] if receipt else path.topics,
        "feedback": feedback,
        "error": error,
    })


@login_required
@require_GET
def simulation_library(request):
    labs = published_labs(_student(request))
    return render(request, "courses/simulation_library.html", {
        "simulations": simulation_catalog(), "igcse_labs": labs,
        "igcse_lab_modules": sorted({item["lab"].module for item in labs}),
    })
