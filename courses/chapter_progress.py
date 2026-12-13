"""Student-only chapter map. Use current question revisions and the first-pass policy."""

from collections import defaultdict

from django.db.models import OuterRef, Subquery

from .mastery import unit_mastery
from .models import Lesson, LessonAnswer, LessonQuestion


def study_status(lesson, states, completed, mastery):
    """Do not reveal grades or pending states before the Mastery lock opens."""
    answered = len(states) - states.count(None)
    if not answered:
        return "Completed" if completed else "Opened"
    if answered < len(states):
        return f"In progress · {answered}/{len(states)}"
    status = LessonAnswer.Status
    if (mastery and mastery.first_reviews) or status.REVIEW in states:
        return "With teacher"
    if (mastery and mastery.pending_first_ids) or status.PENDING in states or status.GRADING in states:
        return "Awaiting grading"
    if status.ERROR in states:
        return "Retry needed"
    if mastery and mastery.first_points is not None:
        if completed:
            return "Completed" if mastery.mastered else "Completed · revise"
        return "Mastered · 80%+" if mastery.mastered else "Review needed"
    if completed:
        return "Completed"
    if lesson.lesson_type == Lesson.Type.THEORY and all(s == status.CORRECT for s in states):
        return "Finish reading"
    return "Can improve"


def prepare_chapter_progress(student, lessons):
    """Use a single projection for the picker and map, without reading answer text."""
    opened = {lesson.pk: lesson for lesson in lessons if lesson.is_opened}
    latest = LessonAnswer.objects.filter(
        student=student, question_id=OuterRef("pk"), question_revision=OuterRef("revision"),
    ).order_by("-created_at", "-pk")
    by_lesson = defaultdict(list)
    questions = (LessonQuestion.objects.filter(lesson_id__in=opened, active=True)
                 .only("lesson_id", "position", "revision", "points", "active")
                 .annotate(last_status=Subquery(latest.values("status")[:1]))
                 .order_by("lesson_id", "position"))
    for question in questions:
        by_lesson[question.lesson_id].append(question)
    for lesson in opened.values():
        cards = by_lesson[lesson.pk]
        states = [q.last_status for q in cards]
        mastery = unit_mastery(student, lesson, cards) if cards and all(states) else None
        lesson.study_status = study_status(lesson, states, lesson.is_completed, mastery)
        if any(states) and None in states:
            lesson.resume_anchor = f"#question-{cards[states.index(None)].pk}"
        elif cards and all(states) and lesson.lesson_type != Lesson.Type.THEORY:
            lesson.resume_anchor = "#unit-result"
