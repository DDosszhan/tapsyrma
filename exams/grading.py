from django.db import transaction
from django.utils import timezone

from .ai import ManualReviewRequired, grade_open
from .models import Attempt, Exam, GradeAppeal, Question


AUTO_REVIEW_REASON = "Automatic grading sent this answer to the teacher."


def grade_structured(question, answer):
    """Check objective multi-part answers against the stored question key."""
    if answer == "" or answer == []:
        return {"score": 0, "criteria": [0] * len(question.rubric),
                "explanation": "No answer was given."}
    if not isinstance(answer, list):
        raise ValueError("The saved answer does not match the question parts.")
    if question.kind == "multiselect":
        expected = question.interaction["answers"]
        if (len(question.rubric) != 1 or len(expected) != question.points
                or any(not isinstance(value, str) or not value.isascii() or not value.isdigit()
                       or str(int(value)) != value or int(value) >= len(question.options) for value in answer)
                or len(answer) != len(set(answer))):
            raise ValueError("The multiple-selection key or answer is invalid.")
        selected = {int(value) for value in answer}
        rule = question.interaction.get("selection_rule", "")
        if rule == "exact_correct_only":
            if len(selected) > question.points:
                raise ValueError("The multiple-selection answer has too many options.")
            if len(selected) < question.points:
                return {"score": 0, "criteria": [0],
                        "explanation": f"Select exactly {question.points} options. An incomplete answer earns 0 points."}
            score = len(selected & set(expected))
        elif not rule:
            score = max(0, len(selected & set(expected)) - len(selected - set(expected)))
        else:
            raise ValueError("The multiple-selection rule is invalid.")
        return {"score": score, "criteria": [score],
                "explanation": f"{score} of {question.points} points for the selected options."}
    if question.kind == "ordering":
        rule = question.interaction.get("scoring_rule", "")
        if rule not in ("", "exact_only", "paired_2_of_4"):
            raise ValueError("The ordering scoring rule is invalid.")
        if rule == "paired_2_of_4":
            expected = question.interaction["answers"]
            if question.points != 2 or len(expected) != 4 or len(answer) != 4 or len(question.rubric) != 1:
                raise ValueError("The ordering key or answer is invalid.")
            correct = [value == str(index) for value, index in zip(answer, expected)]
            score = 2 if all(correct) else int(all(correct[:2]) or all(correct[2:]))
            return {"score": score, "criteria": [score],
                    "explanation": f"{score} of 2 points for the order."}
        if rule == "exact_only":
            expected = question.interaction["answers"]
            if len(answer) != len(expected) or len(question.rubric) != 1:
                raise ValueError("The ordering key or answer is invalid.")
            score = question.points if answer == [str(index) for index in expected] else 0
            return {"score": score, "criteria": [score],
                    "explanation": "Correct complete order." if score else "The complete order is incorrect."}
    if question.kind == "cloze" and question.interaction.get("scoring_rule") == "exact_only":
        expected = question.interaction["answers"]
        if question.points != 1 or len(question.rubric) != 1 or len(expected) < 2 or len(answer) != len(expected):
            raise ValueError("The exact-only cloze key or answer is invalid.")
        score = int(all(value.strip().casefold() in {item.strip().casefold() for item in choices}
                        for value, choices in zip(answer, expected)))
        return {"score": score, "criteria": [score],
                "explanation": "All blanks correct." if score else "At least one blank is incorrect."}
    if question.kind == "cloze" and question.interaction.get("scoring_rule") == "grouped_cloze_v1":
        expected = question.interaction.get("answers")
        sizes = question.interaction.get("group_sizes")
        if (not isinstance(expected, list) or not isinstance(sizes, list)
                or len(answer) != len(expected) or len(sizes) != question.points
                or len(question.rubric) != question.points
                or any(type(size) is not int or size < 1 for size in sizes)
                or sum(sizes) != len(expected)
                or any(row.get("points") != 1 for row in question.rubric)
                or any(not isinstance(value, str) for value in answer)):
            raise ValueError("The grouped cloze key or answer is invalid.")
        normalize = lambda value: " ".join(value.casefold().split()).strip(".,;:!?")
        correct = [bool(value.strip()) and normalize(value) in {normalize(item) for item in choices}
                   for value, choices in zip(answer, expected)]
        scores = []
        offset = 0
        for size in sizes:
            scores.append(int(all(correct[offset:offset + size])))
            offset += size
        return {"score": sum(scores), "criteria": scores,
                "explanation": " ".join(f"Part {index}: {'correct' if score else 'incorrect'}."
                                       for index, score in enumerate(scores, 1))}
    if question.kind == "matching" and question.interaction.get("scoring_rule") == "classification_2_of_4":
        expected = question.interaction["answers"]
        if question.points != 2 or len(expected) != 4 or len(answer) != 4 or len(question.rubric) != 1:
            raise ValueError("The classification key or answer is invalid.")
        correct = sum(value == str(index) for value, index in zip(answer, expected))
        score = 2 if correct == 4 else int(correct >= 2)
        return {"score": score, "criteria": [score],
                "explanation": f"{correct} of 4 classifications correct; {score} of 2 points."}
    if len(answer) != len(question.rubric):
        raise ValueError("The saved answer does not match the question parts.")
    if question.kind == "cloze":
        expected = question.interaction["answers"]
        if len(expected) != len(answer):
            raise ValueError("The cloze key does not match the question parts.")
        normalize = lambda value: " ".join(value.casefold().split()).strip(".,;:!?")
        scores = [int(bool(value.strip()) and normalize(value) in {normalize(item) for item in choices})
                  for value, choices in zip(answer, expected)]
    elif question.kind in ("matching", "ordering"):
        expected = question.interaction["answers"]
        if len(expected) != len(answer):
            raise ValueError("The matching key does not match the question parts.")
        scores = [int(value == str(index)) for value, index in zip(answer, expected)]
    else:
        raise ValueError("Unsupported structured question type.")
    return {"score": sum(scores), "criteria": scores,
            "explanation": " ".join(f"Part {index}: {'correct' if score else 'incorrect'}."
                                   for index, score in enumerate(scores, 1))}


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
            earned = question.points if answer == str(question.correct_option) else 0
            grade = {"score": earned, "criteria": [earned],
                     "explanation": "Correct option." if earned else "The selected option is incorrect."}
        elif question.kind in ("cloze", "matching", "multiselect", "ordering"):
            grade = grade_structured(question, answer)
        elif not answer:
            grade = {"score": 0, "criteria": [0] * len(question.rubric), "explanation": "No answer was given."}
        else:
            try:
                grade = grade_open(question, answer)
            except ManualReviewRequired as exc:
                if attempt.invitation.exam.mode == Exam.Mode.FIXED:
                    raise
                grade = {"score": 0, "criteria": [0] * len(question.rubric),
                         "explanation": "Automatic grading could not be confirmed. The answer was sent to the teacher.",
                         "review_pending": True}
                review_reason = f"{AUTO_REVIEW_REASON} {exc.messages[0]}"[:500]
        # Save each result so a later API failure does not repeat paid grading calls.
        with transaction.atomic():
            locked = Attempt.objects.select_for_update().get(pk=attempt.pk)
            if str(pk) not in locked.grades:
                locked.grades = {**locked.grades, str(pk): grade}
                locked.score = sum(row["score"] for row in locked.grades.values())
                locked.save(update_fields=["grades", "score"])
                if grade.get("review_pending"):
                    if grade.get("review_reason"):
                        review_reason = f"{AUTO_REVIEW_REASON} {grade['review_reason']}"[:500]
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
        locked.save(update_fields=["status", "graded_at", "error_message"])
    attempt.refresh_from_db()
