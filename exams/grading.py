from django.db import transaction
from django.utils import timezone

from question_engine import EXAM_STRUCTURED_KINDS, grade_single_choice, grade_structured

from .models import Attempt, GradeAppeal, Question
from .table_grading import grade_open


AUTO_REVIEW_REASON = "Automatic grading sent this answer to the teacher."


def grade_attempt(attempt):
    questions = Question.objects.in_bulk(attempt.question_ids)
    grades = dict(attempt.grades)
    for pk in attempt.question_ids:
        if str(pk) in grades:
            continue
        question = questions[pk]
        answer = attempt.answers.get(str(pk), "")
        review_reason = ""
        if question.grading_mode == Question.GradingMode.MANUAL and answer:
            grade = {"score": 0, "criteria": [0] * len(question.rubric),
                     "explanation": "This answer is awaiting teacher review.", "review_pending": True}
            review_reason = "Manual grading requested for this question."
        elif question.kind == "mcq":
            grade = grade_single_choice(question, answer)
        elif question.kind in EXAM_STRUCTURED_KINDS:
            grade = grade_structured(question, answer)
        elif not answer:
            grade = {"score": 0, "criteria": [0] * len(question.rubric), "explanation": "No answer was given."}
        else:
            grade = grade_open(question, answer)
            if grade.get("review_pending"):
                raise ValueError("An automatic mark is still needed.")
            if grade["score"] < question.points and grade.get("feedback") and grade.get("suggestion"):
                # Only new submissions opt in. Older stored comments remain private.
                grade = {**grade, "feedback_version": 1}
        # Save each result so a later API failure does not repeat paid grading calls.
        with transaction.atomic():
            locked = Attempt.objects.select_for_update().get(pk=attempt.pk)
            if str(pk) not in locked.grades:
                locked.grades = {**locked.grades, str(pk): grade}
                locked.score = sum(row["score"] for row in locked.grades.values())
                locked.save(update_fields=["grades", "score"])
                if review_reason:
                    GradeAppeal.objects.get_or_create(
                        attempt=locked, question=question,
                        defaults={"student_reason": review_reason,
                                  "original_grade": grade})
        grades[str(pk)] = grade
    with transaction.atomic():
        locked = Attempt.objects.select_for_update().get(pk=attempt.pk)
        if len(locked.grades) != len(attempt.question_ids):
            raise ValueError("Not all questions have been graded.")
        locked.status = Attempt.Status.DONE
        locked.graded_at = timezone.now()
        locked.error_message = ""
        locked.grading_retry_at = locked.grading_failures = None
        locked.save(update_fields=["status", "graded_at", "error_message", "grading_retry_at", "grading_failures"])
    attempt.refresh_from_db()
