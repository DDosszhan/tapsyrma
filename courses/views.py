from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .jobs import check_answer
from .models import Course, LessonAnswer, LessonProgress, LessonQuestion, Section


def _student(request):
    student = getattr(request.user, "student_profile", None)
    if not student:
        raise PermissionDenied
    return student


def _visible_section(student, course_id, section_id):
    sections = Section.objects.select_related("course", "parent").filter(Section.publication_filter())
    return get_object_or_404(sections, pk=section_id, course_id=course_id,
                             course__published=True, course__grade=student.grade)


@login_required
@require_GET
def course_list(request):
    student = _student(request)
    courses = list(Course.for_student_with_progress(student).annotate(
        section_count=Count("sections", filter=Q(sections__parent__isnull=True, sections__published=True),
                            distinct=True),
        completed_count=Count("sections__lessons__progress", filter=Section.publication_filter("sections__") & Q(
            sections__lessons__progress__student=student,
            sections__lessons__progress__completed_at__isnull=False), distinct=True),
    ))
    for course in courses:
        course.remaining_count = course.lesson_count - course.opened_count
    return render(request, "courses/list.html", {"courses": courses})


@login_required
@require_GET
def course_detail(request, course_id):
    student = _student(request)
    course = get_object_or_404(Course, pk=course_id, published=True, grade=student.grade)
    sections = list(course.sections.filter(parent__isnull=True, published=True).annotate(
        direct_lessons=Count("lessons", distinct=True),
        topic_lessons=Count("subsections__lessons", distinct=True),
        direct_opened=Count("lessons__progress", filter=Q(lessons__progress__student=student), distinct=True),
        topic_opened=Count("subsections__lessons__progress", filter=Q(
            subsections__lessons__progress__student=student), distinct=True),
        direct_completed=Count("lessons__progress", filter=Q(
            lessons__progress__student=student,
            lessons__progress__completed_at__isnull=False), distinct=True),
        topic_completed=Count("subsections__lessons__progress", filter=Q(
            subsections__lessons__progress__student=student,
            subsections__lessons__progress__completed_at__isnull=False), distinct=True),
    ))
    for section in sections:
        section.lesson_count = section.direct_lessons + section.topic_lessons
        section.opened_count = section.direct_opened + section.topic_opened
        section.completed_count = section.direct_completed + section.topic_completed
        section.remaining_count = section.lesson_count - section.opened_count
    return render(request, "courses/course.html", {"course": course, "sections": sections})


@login_required
@require_GET
def section_detail(request, course_id, section_id, lesson_id=None):
    student = _student(request)
    section = _visible_section(student, course_id, section_id)
    subsections = list(section.subsections.annotate(
        lesson_count=Count("lessons", distinct=True),
        opened_count=Count("lessons__progress", filter=Q(lessons__progress__student=student), distinct=True),
        completed_count=Count("lessons__progress", filter=Q(
            lessons__progress__student=student,
            lessons__progress__completed_at__isnull=False), distinct=True),
    ))
    for topic in subsections:
        topic.remaining_count = topic.lesson_count - topic.opened_count
    lessons = list(section.lessons.all())
    current = next((lesson for lesson in lessons if lesson.pk == lesson_id), None)
    if lesson_id is not None:
        if current is None:
            raise Http404
        LessonProgress.objects.get_or_create(student=student, lesson=current)
    progress = {row.lesson_id: row for row in LessonProgress.objects.filter(student=student, lesson__section=section)}
    for lesson in lessons:
        lesson.is_opened = lesson.pk in progress
        lesson.is_completed = lesson.is_opened and progress[lesson.pk].completed_at is not None
    opened_count = sum(lesson.is_opened for lesson in lessons) + sum(topic.opened_count for topic in subsections)
    completed_count = sum(lesson.is_completed for lesson in lessons) + sum(topic.completed_count for topic in subsections)
    lesson_total = len(lessons) + sum(topic.lesson_count for topic in subsections)
    questions = _practice_questions(student, current) if current else []
    return render(request, "courses/section.html", {"course": section.course, "section": section,
        "subsections": subsections, "lessons": lessons, "current": current, "opened_count": opened_count,
        "completed_count": completed_count, "lesson_total": lesson_total,
        "remaining_count": lesson_total - opened_count,
        "questions": questions, "has_pending": any(question.practice_pending for question in questions),
        "practice_completed": bool(current and current.is_completed)})


def _practice_questions(student, lesson):
    latest = LessonAnswer.objects.filter(
        student=student, question_id=OuterRef("pk"), question_revision=OuterRef("revision"),
    ).order_by("-created_at", "-id")
    questions = list(lesson.questions.filter(active=True).annotate(
        latest_answer_id=Subquery(latest.values("pk")[:1]),
    ))
    answers = LessonAnswer.objects.in_bulk([question.latest_answer_id for question in questions if question.latest_answer_id])
    for question in questions:
        answer = question.latest_answer = answers.get(question.latest_answer_id)
        question.can_answer = True
        question.practice_pending = False
        if not answer:
            continue
        answer.question = question
        rows = question.student_marking_rows()
        scores = answer.criteria_scores if answer.status in (
            LessonAnswer.Status.CORRECT, LessonAnswer.Status.INCORRECT) else []
        if answer.reviewed_by_teacher and answer.score in (0, question.points):
            # Older teacher actions changed only the total.
            scores = [row["points"] if answer.score else 0 for row in rows]
        question.marking_rows_display = [
            {**row, "earned": scores[index] if index < len(scores) else None}
            for index, row in enumerate(rows)
        ]
        question.can_answer = answer.can_retry
        question.latest_answer_display = (question.options[int(answer.answer) - 1]
                                          if question.kind == LessonQuestion.Kind.MCQ
                                          and answer.answer in ("1", "2", "3", "4") else answer.answer)
        question.practice_pending = (
            answer.status in (LessonAnswer.Status.PENDING, LessonAnswer.Status.GRADING)
            or answer.explanation_status in (LessonAnswer.ExplanationStatus.PENDING,
                                              LessonAnswer.ExplanationStatus.GENERATING)
        )
    return questions


@login_required
@require_GET
@never_cache
def lesson_practice(request, course_id, section_id, lesson_id):
    student = _student(request)
    section = _visible_section(student, course_id, section_id)
    lesson = get_object_or_404(section.lessons, pk=lesson_id)
    questions = _practice_questions(student, lesson)
    completed = LessonProgress.objects.filter(student=student, lesson=lesson, completed_at__isnull=False).exists()
    return render(request, "courses/_practice_questions.html", {
        "course": section.course, "section": section, "current": lesson, "questions": questions,
        "has_pending": any(question.practice_pending for question in questions), "practice_completed": completed,
    })


def _question_for_student(student, course_id, section_id, lesson_id, question_id):
    visible_questions = LessonQuestion.objects.filter(Section.publication_filter("lesson__section__"))
    return get_object_or_404(visible_questions,
                             pk=question_id, lesson_id=lesson_id, lesson__section_id=section_id,
                             lesson__section__course_id=course_id, lesson__section__course__published=True,
                             lesson__section__course__grade=student.grade, active=True)


def _lesson_redirect(course_id, section_id, lesson_id, question_id):
    return redirect(reverse("lesson_detail", args=[course_id, section_id, lesson_id]) + f"#question-{question_id}")


@login_required
@require_POST
def submit_lesson_answer(request, course_id, section_id, lesson_id, question_id):
    student = _student(request)
    question = _question_for_student(student, course_id, section_id, lesson_id, question_id)
    answer_text = request.POST.get("answer", "").strip()
    limit = 2000 if question.kind == LessonQuestion.Kind.OPEN else 500
    if not answer_text or len(answer_text) > limit or (question.kind == LessonQuestion.Kind.MCQ
                                                       and answer_text not in ("1", "2", "3", "4")):
        messages.error(request, "Enter an answer of the allowed length and choose a valid option.")
        return _lesson_redirect(course_id, section_id, lesson_id, question_id)
    with transaction.atomic():
        question = LessonQuestion.objects.select_for_update().get(pk=question.pk)
        if not question.active:
            raise Http404
        if request.POST.get("revision") != str(question.revision):
            messages.error(request, "The question has changed. Reopen it and submit your answer again.")
            return _lesson_redirect(course_id, section_id, lesson_id, question_id)
        latest = (LessonAnswer.objects.filter(student=student, question=question,
                                              question_revision=question.revision).order_by("-created_at", "-id").first())
        previous_id = str(latest.pk) if latest else "0"
        if request.POST.get("previous_answer_id", "0") != previous_id:
            messages.info(request, "An answer was already submitted. Check the latest answer before trying again.")
            return _lesson_redirect(course_id, section_id, lesson_id, question_id)
        if latest and not latest.can_retry:
            return _lesson_redirect(course_id, section_id, lesson_id, question_id)
        LessonProgress.objects.get_or_create(student=student, lesson_id=lesson_id)
        inline = question.kind != LessonQuestion.Kind.OPEN
        answer = LessonAnswer.objects.create(
            student=student, question=question, question_revision=question.revision, answer=answer_text,
            status=LessonAnswer.Status.GRADING if inline else LessonAnswer.Status.PENDING,
            grading_started_at=timezone.now() if inline else None,
        )
    if inline:
        check_answer(answer)
    return _lesson_redirect(course_id, section_id, lesson_id, question_id)


@login_required
@require_POST
def request_lesson_explanation(request, course_id, section_id, lesson_id, question_id, answer_id):
    student = _student(request)
    question = _question_for_student(student, course_id, section_id, lesson_id, question_id)
    get_object_or_404(LessonAnswer, pk=answer_id, student=student, question=question)
    LessonAnswer.objects.filter(pk=answer_id, student=student, question=question,
                                question_revision=question.revision, status=LessonAnswer.Status.INCORRECT,
                                explanation_status__in=[LessonAnswer.ExplanationStatus.NONE,
                                                        LessonAnswer.ExplanationStatus.ERROR]).exclude(
        review_reason=LessonAnswer.TEACHER_REVIEWED).update(
            explanation_status=LessonAnswer.ExplanationStatus.PENDING, explanation="")
    return _lesson_redirect(course_id, section_id, lesson_id, question_id)
