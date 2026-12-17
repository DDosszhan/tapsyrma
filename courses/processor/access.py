"""Every page, download and POST resolves the current, trusted course and sitting."""
from django.http import Http404
from django.shortcuts import get_object_or_404

from courses.models import LessonProgress
from .models import ProcessorAssignment, ProcessorAttempt, ProcessorChapter, ProcessorDraft


def teacher_chapter(user, chapter_id):
    if not user.is_staff:
        raise Http404
    chapters = ProcessorChapter.objects.select_related("section__course").filter(active=True)
    if not user.is_superuser:
        chapters = chapters.filter(section__course__created_by=user)
    return get_object_or_404(chapters, pk=chapter_id)


def learner_chapter(user, chapter_id):
    student = getattr(user, "student_profile", None)
    if not student or student.grade != 10:
        raise Http404
    chapter = get_object_or_404(
        ProcessorChapter.objects.select_related("section__course"), pk=chapter_id, active=True,
        section__published=True, section__parent=None, section__position=4,
        section__course__grade=student.grade, section__course__published=True,
    )
    return chapter, student


def progress(chapter, student):
    return set(LessonProgress.objects.filter(
        lesson__section=chapter.section, student=student, completed_at__isnull=False,
    ).values_list("lesson__unit_id", flat=True))


def require_entry(chapter, student, position):
    if not 1 <= position <= 39:
        raise Http404
    required = chapter.unit(position)["meta"]["prerequisites"]
    if required and not set(required).issubset(progress(chapter, student)):
        raise Http404


def active_work(chapter, student):
    return ProcessorDraft.objects.filter(chapter=chapter, student=student, task="").values_list(
        "position", flat=True).first()


def needs_mastery_start(chapter, student, position, current):
    """Only a real draft or submission grants access to an independent paper."""
    if current == position or chapter.unit(position)["meta"]["type"] != "mastery":
        return False
    return not ProcessorAttempt.objects.filter(
        chapter=chapter, student=student, position=position, form="", task="",
    ).exists()


def released(chapter, student):
    assignment = ProcessorAssignment.objects.filter(chapter=chapter, student=student, a_state="closed",
        b_state="closed", reviewed_at__isnull=False, approved_at__isnull=False, approved_by__isnull=False).first()
    if not assignment:
        return False
    attempts = list(ProcessorAttempt.objects.filter(chapter=chapter, student=student, position=39))
    return (not active_work(chapter, student) and any(a.form == "A" for a in attempts)
            and all(a.completed for a in attempts)
            and all(a.form == "A" or assignment.b_authorised for a in attempts))


def permitted(assignment, form):
    if not assignment:
        return False
    if form == "B":
        return assignment.b_state == "open" and assignment.b_authorised
    return form == "A" and assignment.a_state == "open"


def sitting(chapter, student, form):
    if form not in ("A", "B"):
        raise Http404
    lookup = dict(chapter=chapter, student=student, position=39, form=form)
    assignment = ProcessorAssignment.objects.filter(chapter=chapter, student=student).first()
    if form == "B" and not (assignment and assignment.b_authorised):
        raise Http404
    submitted = ProcessorAttempt.objects.filter(**lookup).exists()
    if not submitted and not permitted(assignment, form):
        raise Http404
    if submitted:
        return "released" if released(chapter, student) else "receipt"
    return "running" if ProcessorDraft.objects.filter(**lookup).exists() else "ready"
