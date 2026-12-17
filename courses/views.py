from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_safe

from exams.models import Attempt

from .chapter_media import ASSET_ID, sanitize_svg
from .chapter_progress import prepare_chapter_progress, study_status
from .jobs import check_answer
from .lesson_layout import CHAPTER_UNITS, chapter_navigation, lesson_layout, unit_design
from .mastery import MASTERY_THRESHOLD, first_pass_submitted, mark_prerequisites, unit_mastery
from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section
from .practice import prepare_structured_controls, prepare_structured_result, read_lesson_answer
from .processor.analytics import practice_needing_revision
from .templatetags.course_content import DIAGRAMS


UNIT_LABELS = {"theory": "Learn", "practice": "Practice", "mastery": "Mastery", "mixed": "Lesson"}


def _display_blocks(lesson, questions):
    """Resolve authorized diagrams and active question references for a V2 unit."""
    by_id = {question.question_id: question for question in questions if question.question_id}
    displayed = set()
    blocks = []
    for raw in lesson.content_blocks if isinstance(lesson.content_blocks, list) else []:
        if not isinstance(raw, dict):
            continue
        block = dict(raw)
        if block.get("type") in ("image", "diagram"):
            asset = block.get("asset")
            if block.pop("svg", None) and isinstance(asset, str) and ASSET_ID.fullmatch(asset):
                block["diagram_url"] = reverse("course_lesson_diagram", args=[lesson.pk, asset])
                block["diagram_alt"] = block.get("alt", "")
            else:
                slug = block.get("slug")
                diagram = DIAGRAMS.get(slug) if isinstance(slug, str) else None
                if diagram:
                    block["diagram_alt"], path = diagram
                    block["diagram_url"] = static(path)
        elif block.get("type") in ("quick_check", "question_group"):
            ids = ([block.get("question_id")] if block.get("type") == "quick_check"
                   else block.get("question_ids", []))
            block["questions"] = []
            for question_id in ids if isinstance(ids, list) else []:
                question = by_id.get(question_id) if isinstance(question_id, str) else None
                if question and question.pk not in displayed:
                    block["questions"].append(question)
                    displayed.add(question.pk)
        blocks.append(block)
    remaining = [question for question in questions if question.pk not in displayed]
    return lesson_layout(lesson, questions, blocks, remaining)


@login_required
@require_safe
@never_cache
def lesson_diagram(request, lesson_id, asset):
    lesson = get_object_or_404(
        Lesson.objects.select_related("section__course", "section__parent"),
        pk=lesson_id, section__processor_versions__isnull=True,
    )
    section, course = lesson.section, lesson.section.course
    chapter = section.parent if section.parent_id else section
    staff_preview = request.user.is_staff and (
        request.user.has_perm("courses.view_lesson") or request.user.has_perm("courses.change_lesson")
    )
    if not staff_preview:
        student = getattr(request.user, "student_profile", None)
        if (not student or student.grade != course.grade or not course.published
                or not chapter.published or chapter.parent_id or chapter.course_id != course.pk):
            raise Http404
    if not ASSET_ID.fullmatch(asset) or not isinstance(lesson.content_blocks, list):
        raise Http404

    image = next(
        (block.get("svg") for block in lesson.content_blocks
         if isinstance(block, dict) and block.get("type") == "diagram" and block.get("asset") == asset),
        None,
    )
    if not isinstance(image, str):
        raise Http404
    try:
        svg = sanitize_svg(image.encode("utf-8"))
    except ValueError as exc:
        raise Http404 from exc
    return HttpResponse(svg, content_type="image/svg+xml; charset=utf-8", headers={
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "X-Content-Type-Options": "nosniff",
    })


def _student(request):
    student = getattr(request.user, "student_profile", None)
    if not student:
        raise PermissionDenied
    return student


def _processor_id(section):
    # Only the routing key is needed. Never load the chapter's private payload here.
    return section.processor_versions.filter(active=True).values_list("pk", flat=True).first()


def _visible_section(student, course_id, section_id, *, allow_processor=False):
    sections = Section.objects.select_related("course", "parent").filter(Section.publication_filter())
    if not allow_processor:
        # Index lessons have no legacy questions. An empty question set must never
        # be interpreted as full credit by the generic completion endpoint.
        sections = sections.filter(processor_versions__isnull=True)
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
            sections__lessons__progress__completed_at__isnull=False)
            & ~Q(sections__lessons__progress__pk__in=practice_needing_revision(student)), distinct=True),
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
            lessons__progress__completed_at__isnull=False)
            & ~Q(lessons__progress__pk__in=practice_needing_revision(student)), distinct=True),
        topic_completed=Count("subsections__lessons__progress", filter=Q(
            subsections__lessons__progress__student=student,
            subsections__lessons__progress__completed_at__isnull=False), distinct=True),
    ))
    for section in sections:
        section.lesson_count = section.direct_lessons + section.topic_lessons
        section.opened_count = section.direct_opened + section.topic_opened
        section.completed_count = section.direct_completed + section.topic_completed
        section.remaining_count = section.lesson_count - section.opened_count
    recent = (LessonProgress.objects.filter(student=student, lesson__section__course=course,
                                            lesson__section__published=True, lesson__section__parent__isnull=True,
                                            lesson__unit_id__in=CHAPTER_UNITS)
              .select_related("lesson").only("lesson__title", "lesson__section_id", "lesson__position",
                                              "lesson__unit_id", "lesson__lesson_type", "lesson__prerequisites", "completed_at")
              .order_by(Coalesce("last_opened_at", "opened_at").desc(), "-pk").first())
    if recent:
        mark_prerequisites(student, [recent.lesson])
        if getattr(recent.lesson, "missing_prerequisites", None):
            recent = None
    if recent:
        recent.lesson.is_opened = True
        recent.lesson.is_completed = recent.completed_at is not None
        prepare_chapter_progress(student, [recent.lesson])
    return render(request, "courses/course.html", {"course": course, "sections": sections,
                                                   "resume_lesson": recent.lesson if recent else None})


def _assessment_entry(student, section, exam):
    """Return only an authorized attempt destination, never unreleased scores."""
    attempt = (Attempt.objects.filter(invitation__student=student, invitation__exam=exam)
               .only("status", "deadline_at").order_by("-started_at", "-pk").first())
    if not attempt:
        if exam.is_chapter_assessment:
            return {"url": reverse("chapter_assessment", args=[section.course_id, section.pk]),
                    "label": "Start anytime"}
        return {"url": reverse("enter") + "#exam-heading", "label": "Enter code"}
    if attempt.status == Attempt.Status.ACTIVE:
        expired = attempt.deadline_at and attempt.deadline_at <= timezone.now()
        return {"url": reverse("exam_attempt", args=[attempt.pk]), "label": "Submitted" if expired else "Resume"}
    return {"url": reverse("exam_result_history", args=[attempt.pk]), "label": "Submitted"}


@login_required
@require_GET
@never_cache
def section_detail(request, course_id, section_id, lesson_id=None):
    student = _student(request)
    section = _visible_section(student, course_id, section_id, allow_processor=True)
    processor_id = _processor_id(section)
    if processor_id:
        if lesson_id is None:
            return redirect("processor_overview", processor_id)
        lesson = get_object_or_404(section.lessons.only("position"), pk=lesson_id)
        return redirect("processor_unit", processor_id, lesson.position)
    subsections = list(section.subsections.annotate(
        lesson_count=Count("lessons", distinct=True),
        opened_count=Count("lessons__progress", filter=Q(lessons__progress__student=student), distinct=True),
        completed_count=Count("lessons__progress", filter=Q(
            lessons__progress__student=student,
            lessons__progress__completed_at__isnull=False), distinct=True),
    ))
    for topic in subsections:
        topic.remaining_count = topic.lesson_count - topic.opened_count
    lessons = list(section.lessons.defer("content", "content_blocks", "objective_ids"))
    mark_prerequisites(student, lessons)
    current = next((lesson for lesson in lessons if lesson.pk == lesson_id), None)
    if lesson_id is not None:
        if current is None or getattr(current, "missing_prerequisites", None):
            raise Http404
        if current.unit_id in CHAPTER_UNITS:
            visited_at = timezone.now()
            visit, created = LessonProgress.objects.get_or_create(
                student=student, lesson=current, defaults={"last_opened_at": visited_at},
            )
            if not created:
                LessonProgress.objects.filter(pk=visit.pk).filter(
                    Q(last_opened_at__lt=visited_at) | Q(last_opened_at__isnull=True)
                ).update(last_opened_at=visited_at)
        else:
            LessonProgress.objects.get_or_create(student=student, lesson=current)
    progress = {row.lesson_id: row for row in LessonProgress.objects.filter(student=student, lesson__section=section)}
    for lesson in lessons:
        lesson.is_opened = lesson.pk in progress
        lesson.is_completed = lesson.is_opened and progress[lesson.pk].completed_at is not None
        lesson.unit_label = UNIT_LABELS.get(lesson.lesson_type, "Lesson")
    opened_count = sum(lesson.is_opened for lesson in lessons) + sum(topic.opened_count for topic in subsections)
    completed_count = sum(lesson.is_completed for lesson in lessons) + sum(topic.completed_count for topic in subsections)
    lesson_total = len(lessons) + sum(topic.lesson_count for topic in subsections)
    assessment = (section.assessment if section.assessment_id and section.assessment.published
                  and section.assessment.grade == student.grade else None)
    questions, mastery = _practice_state(student, current) if current else ([], None)
    layout = _display_blocks(current, questions) if current else {}
    navigation = chapter_navigation(section, lessons, current)
    if assessment:
        navigation["exam_entry"] = _assessment_entry(student, section, assessment)
    template = "courses/section.html"
    if navigation.get("chapter_design"):
        prepare_chapter_progress(student, lessons)
        if not current:
            template = "courses/unit/map.html"
            latest = max(progress.values(), key=lambda row: (row.last_opened_at or row.opened_at, row.pk), default=None)
            navigation["resume_lesson"] = next(
                (lesson for lesson in lessons if latest and latest.lesson_id == lesson.pk
                 and not getattr(lesson, "missing_prerequisites", None)), None,
            )
    return render(request, template, {"course": section.course, "section": section, **navigation,
        "subsections": subsections, "lessons": lessons, "assessment": assessment,
        "current": current, "opened_count": opened_count,
        "completed_count": completed_count, "lesson_total": lesson_total,
        "remaining_count": lesson_total - opened_count,
        "questions": questions, **layout,
        "mastery": mastery, "mastery_threshold": MASTERY_THRESHOLD,
        "has_pending": any(question.practice_pending for question in questions),
        "practice_completed": bool(current and current.is_completed)})


@login_required
@require_POST
@never_cache
def complete_theory_unit(request, course_id, section_id, lesson_id):
    student = _student(request)
    section = _visible_section(student, course_id, section_id)
    lesson = get_object_or_404(section.lessons, pk=lesson_id, lesson_type=Lesson.Type.THEORY)
    questions = set(lesson.questions.filter(active=True).values_list("pk", "revision"))
    correct = set(LessonAnswer.objects.filter(
        student=student, question__lesson=lesson, question__active=True,
        question_revision=F("question__revision"), status=LessonAnswer.Status.CORRECT,
    ).values_list("question_id", "question_revision"))
    if not questions <= correct:
        return _lesson_response(request, course_id, section_id, lesson_id,
                                error="Complete the quick checks before finishing this Learn unit.")
    else:
        progress, _ = LessonProgress.objects.get_or_create(student=student, lesson=lesson)
        if progress.completed_at is None:
            progress.completed_at = timezone.now()
            progress.save(update_fields=["completed_at"])
    return _lesson_response(request, course_id, section_id, lesson_id)


def _practice_state(student, lesson):
    latest = LessonAnswer.objects.filter(
        student=student, question_id=OuterRef("pk"), question_revision=OuterRef("revision"),
    ).order_by("-created_at", "-id")
    questions = list(lesson.questions.filter(active=True).annotate(
        latest_answer_id=Subquery(latest.values("pk")[:1]),
    ))
    mastery = unit_mastery(student, lesson, questions)
    # A concurrent submission may be newer than the answer snapshot above. Unlock
    # feedback only when this rendered page also has all the students' submissions.
    hold_feedback = mastery is not None and (
        not mastery.first_pass_submitted or not all(question.latest_answer_id for question in questions)
        or (bool(lesson.prerequisites) and mastery.first_points is None)
    )
    answers = LessonAnswer.objects.in_bulk([question.latest_answer_id for question in questions if question.latest_answer_id])
    for question in questions:
        answer = question.latest_answer = answers.get(question.latest_answer_id)
        question.can_answer = True
        question.practice_pending = False
        question.hold_feedback = hold_feedback
        prepare_structured_controls(question)
        if not answer:
            continue
        answer.question = question
        rows = question.student_marking_rows()
        scores = answer.criteria_scores if answer.status in (
            LessonAnswer.Status.CORRECT, LessonAnswer.Status.INCORRECT) else []
        if question.has_portable_marking:
            scores = [answer.score]
        elif answer.reviewed_by_teacher and answer.score in (0, question.points):
            # Older teacher actions changed only the total.
            scores = [row["points"] if answer.score else 0 for row in rows]
        question.marking_rows_display = [
            {**row, "earned": scores[index] if index < len(scores) else None}
            for index, row in enumerate(rows)
        ]
        question.can_answer = not hold_feedback and answer.can_retry
        if question.is_structured:
            prepare_structured_result(question, answer)
        else:
            question.latest_answer_display = (question.options[int(answer.answer) - 1]
                                              if question.kind == LessonQuestion.Kind.MCQ
                                              and answer.answer in ("1", "2", "3", "4") else answer.answer)
        poll_first_pass = mastery and mastery.first_pass_submitted and bool(lesson.prerequisites)
        question.practice_pending = (not hold_feedback or poll_first_pass) and (
            answer.status in (LessonAnswer.Status.PENDING, LessonAnswer.Status.GRADING)
            # The original submission may still be grading behind a scored retry.
            or (mastery is not None and question.pk in mastery.pending_first_ids)
            or answer.explanation_status in (LessonAnswer.ExplanationStatus.PENDING,
                                              LessonAnswer.ExplanationStatus.GENERATING)
        )
    return questions, mastery


@login_required
@require_GET
@never_cache
def lesson_practice(request, course_id, section_id, lesson_id):
    return _practice_fragment(request, course_id, section_id, lesson_id)


def _require_prerequisites(student, lesson):
    mark_prerequisites(student, [lesson])
    if getattr(lesson, "missing_prerequisites", None):
        raise Http404


def _practice_fragment(request, course_id, section_id, lesson_id):
    student = _student(request)
    section = _visible_section(student, course_id, section_id)
    lesson = get_object_or_404(section.lessons, pk=lesson_id)
    _require_prerequisites(student, lesson)
    questions, mastery = _practice_state(student, lesson)
    completed = LessonProgress.objects.filter(student=student, lesson=lesson, completed_at__isnull=False).exists()
    states = [q.latest_answer.status if q.latest_answer else None for q in questions]
    return render(request, "courses/_practice_questions.html", {
        "study_status": study_status(lesson, states, completed, mastery),
        "course": section.course, "section": section, "current": lesson, "questions": questions,
        "unit_design": unit_design(lesson, questions),
        "has_pending": any(question.practice_pending for question in questions), "practice_completed": completed,
        "mastery": mastery, "mastery_threshold": MASTERY_THRESHOLD,
    })


def _question_for_student(student, course_id, section_id, lesson_id, question_id):
    visible_questions = LessonQuestion.objects.filter(Section.publication_filter("lesson__section__"))
    question = get_object_or_404(visible_questions.select_related("lesson"),
                                 pk=question_id, lesson_id=lesson_id, lesson__section_id=section_id,
                                 lesson__section__course_id=course_id, lesson__section__course__published=True,
                                 lesson__section__course__grade=student.grade,
                                 lesson__section__processor_versions__isnull=True, active=True)
    _require_prerequisites(student, question.lesson)
    return question


def _feedback_available(student, lesson):
    if lesson.lesson_type != Lesson.Type.MASTERY:
        return True
    if lesson.prerequisites:
        return unit_mastery(student, lesson).first_points is not None
    return first_pass_submitted(student, lesson)


def _lesson_response(request, course_id, section_id, lesson_id, question_id=None, *, error=None, conflict=False):
    """Enhanced forms use the same student-safe snapshot as grading updates."""
    if request.headers.get("X-Practice-Update") == "1":
        if error:
            return HttpResponse(error, status=409 if conflict else 422, content_type="text/plain; charset=utf-8")
        return _practice_fragment(request, course_id, section_id, lesson_id)
    if error:
        messages.add_message(request, messages.INFO if conflict else messages.ERROR, error)
    anchor = f"#question-{question_id}" if question_id else ""
    return redirect(reverse("lesson_detail", args=[course_id, section_id, lesson_id]) + anchor)


@login_required
@require_POST
@never_cache
def submit_lesson_answer(request, course_id, section_id, lesson_id, question_id):
    student = _student(request)
    question = _question_for_student(student, course_id, section_id, lesson_id, question_id)
    with transaction.atomic():
        question = LessonQuestion.objects.select_for_update().get(pk=question.pk)
        if not question.active:
            raise Http404
        if request.POST.get("revision") != str(question.revision):
            return _lesson_response(request, course_id, section_id, lesson_id, question_id,
                                    error="The question has changed. Reopen it and submit your answer again.",
                                    conflict=True)
        try:
            answer_text = read_lesson_answer(request.POST, question)
        except ValueError as exc:
            return _lesson_response(request, course_id, section_id, lesson_id, question_id, error=str(exc))
        latest = (LessonAnswer.objects.filter(student=student, question=question,
                                              question_revision=question.revision).order_by("-created_at", "-id").first())
        previous_id = str(latest.pk) if latest else "0"
        if request.POST.get("previous_answer_id", "0") != previous_id or (latest and not latest.can_retry):
            return _lesson_response(request, course_id, section_id, lesson_id, question_id,
                                    error="An answer was already submitted. Check the latest answer before trying again.",
                                    conflict=True)
        if latest and not _feedback_available(student, question.lesson):
            return _lesson_response(request, course_id, section_id, lesson_id, question_id,
                                    error="Finish the first pass and wait for grading before trying again.", conflict=True)
        LessonProgress.objects.get_or_create(student=student, lesson_id=lesson_id)
        inline = question.kind != LessonQuestion.Kind.OPEN
        answer = LessonAnswer.objects.create(
            student=student, question=question, question_revision=question.revision, answer=answer_text,
            status=LessonAnswer.Status.GRADING if inline else LessonAnswer.Status.PENDING,
            grading_started_at=timezone.now() if inline else None,
        )
        if question.is_structured:
            check_answer(answer)
    if inline and not question.is_structured:
        check_answer(answer)
    return _lesson_response(request, course_id, section_id, lesson_id, question_id)


@login_required
@require_POST
@never_cache
def request_lesson_explanation(request, course_id, section_id, lesson_id, question_id, answer_id):
    student = _student(request)
    question = _question_for_student(student, course_id, section_id, lesson_id, question_id)
    get_object_or_404(LessonAnswer, pk=answer_id, student=student, question=question)
    if question.is_structured or not _feedback_available(student, question.lesson):
        return _lesson_response(request, course_id, section_id, lesson_id, question_id)
    LessonAnswer.objects.filter(pk=answer_id, student=student, question=question,
                                question_revision=question.revision, status=LessonAnswer.Status.INCORRECT,
                                explanation_status__in=[LessonAnswer.ExplanationStatus.NONE,
                                                        LessonAnswer.ExplanationStatus.ERROR]).exclude(
        review_reason=LessonAnswer.TEACHER_REVIEWED).update(
            explanation_status=LessonAnswer.ExplanationStatus.PENDING, explanation="")
    return _lesson_response(request, course_id, section_id, lesson_id, question_id)
