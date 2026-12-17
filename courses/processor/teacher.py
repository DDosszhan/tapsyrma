"""Owner-scoped assessment windows and audited per-part moderation."""
import csv
from io import BytesIO
import json
from zipfile import ZipFile

from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone

from exams.models import Student
from . import analytics, work
from .access import teacher_chapter
from .assets import links
from .models import ProcessorAssignment, ProcessorAttempt, ProcessorDraft, ProcessorReview
from .views import page, rows


def _students():
    return Student.objects.filter(grade=10, anonymized_at=None, user__is_active=True)


def _back(chapter, student):
    return redirect(reverse("processor_teacher", args=[chapter.pk]) + f"?learner={student.pk}#work")


def dashboard(request, chapter_id):
    chapter = teacher_chapter(request.user, chapter_id)
    selected = request.GET.get("learner")
    student, assignment = None, None
    attempts = ProcessorAttempt.objects.filter(chapter=chapter).select_related("student", "closure").prefetch_related(
        "appeals").defer("automatic_marks", "responses", "scratch").order_by("-submitted_at")
    drafts = ProcessorDraft.objects.filter(chapter=chapter, task="", student__in=_students())
    if selected:
        if not selected.isdecimal() or len(selected) > 16:
            raise Http404
        student = get_object_or_404(_students(), pk=selected)
        work.expire(chapter, student)
        assignment = ProcessorAssignment.objects.filter(student=student, chapter=chapter).first()
        attempts = attempts.filter(student=student)
        drafts = drafts.filter(student=student)
    # Show the time and extent of the saved work, not the student's live answers.
    drafts = drafts.select_related("student").defer("scratch", "hints").order_by("updated_at")
    if not student:
        drafts = drafts.defer("responses")
    active = []
    for draft in drafts:
        filled = sum(bool(v.strip() if isinstance(v, str) else v) for v in draft.responses.values()) if student else None
        active.append(dict(pk=draft.pk, learner=draft.student, position=draft.position, form=draft.form,
                           version=draft.version, started=draft.started_at, saved=draft.updated_at,
                           deadline=draft.deadline_at, filled=filled))
    queue = []
    for attempt in attempts:
        appeal = any(not a.resolved_by_id for a in attempt.appeals.all())
        attempt.checking = any(row.get("checking") for row in attempt.marks.values())
        needs_review = any(row.get("moderate") and not row.get("checking") for row in attempt.marks.values())
        if student or appeal or needs_review:
            queue.append((attempt, appeal))
    return page(request, "teacher", chapter, preview=True, rows=rows(chapter), learners=_students(),
                learner=student, window=assignment, queue=queue, active=active,
                assessment_running=any(d["form"] for d in active),
                live=chapter.section.published and chapter.section.course.published)


def insights(request, chapter_id):
    chapter = teacher_chapter(request.user, chapter_id)
    return page(request, "insights", chapter, preview=True, **analytics.insights(chapter))


@transaction.atomic
def _change_window(chapter, student, user, action, timed):
    work.lock_student(student.pk)
    scope = dict(chapter=chapter, student=student)
    window = ProcessorAssignment.objects.filter(**scope).first()
    if not window:
        if action != "open_a":
            raise Http404
        window = ProcessorAssignment(**scope)
    attempts = list(ProcessorAttempt.objects.filter(**scope, position=39))
    drafts = ProcessorDraft.objects.filter(**scope, position=39)
    has_a = any(a.form == "A" for a in attempts)
    if window.approved_at:
        raise Http404
    if action == "open_a" and window.a_state == "unassigned" and not attempts:
        window.a_state, window.a_timed = "open", timed
    elif action == "close_a" and window.a_state == "open" and has_a and not drafts.exists():
        window.a_state = "closed"
    elif (action == "authorise_b" and window.b_state == "unassigned"
          and has_a and window.a_state == "closed"):
        window.b_state, window.b_timed, window.b_authorised = "open", timed, True
    elif (action == "close_b" and window.a_state == "closed" and window.b_state in ("unassigned", "open")
          and not drafts.exists()):
        # A deliberately unused retake still needs an explicit closure.
        window.b_state = "closed"
    elif (action in ("reviewed", "approve") and window.a_state == window.b_state == "closed"
          and has_a and not drafts.exists() and all(a.completed for a in attempts)
          and all(a.form == "A" or window.b_authorised for a in attempts)):
        if action == "reviewed" and not window.reviewed_at:
            window.reviewed_at = timezone.now()
        elif action == "approve" and window.reviewed_at:
            window.approved_at, window.approved_by = timezone.now(), user
        else:
            raise Http404
    else:
        return False
    window.history = [*window.history, dict(teacher=user.pk, at=timezone.now().isoformat(),
                                          action=action, timed=timed)]
    window.save()
    return True


def assignment(request, chapter_id, student_id):
    chapter = teacher_chapter(request.user, chapter_id)
    if not chapter.section.published or not chapter.section.course.published:
        raise Http404
    student = get_object_or_404(_students(), pk=student_id)
    work.expire(chapter, student)
    if not _change_window(chapter, student, request.user, request.POST.get("action"), "timed" in request.POST):
        messages.error(request, "Cannot change this window. Check submissions, open drafts and pending marks.")
    return _back(chapter, student)


def close_draft(request, chapter_id, student_id, draft_id):
    chapter = teacher_chapter(request.user, chapter_id)
    if not chapter.section.published or not chapter.section.course.published:
        raise Http404
    student = get_object_or_404(_students(), pk=student_id)
    reason = request.POST.get("reason", "").strip()
    if request.POST.get("confirm") != "on" or not reason or len(reason) > 500 or "\0" in reason:
        return HttpResponse("Give a reason and confirm submission of the saved work.", status=400)
    try:
        attempt = work.close_draft(chapter, student, draft_id, teacher=request.user,
                                   version=request.POST.get("version"), reason=reason)
    except work.Conflict as error:
        messages.warning(request, str(error))
    else:
        if attempt.timed_out:
            messages.info(request, "The time limit had been reached. The server submitted the last saved work.")
        else:
            messages.success(request, "Attempt closed. The last saved work was submitted for marking.")
    return _back(chapter, student)


def review(request, chapter_id, attempt_id):
    chapter = teacher_chapter(request.user, chapter_id)
    attempt = get_object_or_404(ProcessorAttempt, chapter=chapter, pk=attempt_id)
    unit = chapter.unit(attempt.position, attempt.form)
    asset_url, _ = links(chapter, unit, preview=True)
    figures = {img["slug"]: img for img in unit["meta"]["images"]}
    groups = []
    for q, key in zip(unit["questions"], unit["keys"]):
        if attempt.task and q["id"] != attempt.task:
            continue
        parts = []
        for part, scheme in zip(q["parts"], key["parts"]):
            pid = part["id"]
            parts.append(dict(part=part, scheme=scheme, response=attempt.responses.get(pid),
                              mark=attempt.marks[pid], original=attempt.automatic_marks[pid]))
        image = figures.get(q.get("diagram"))
        figure = dict(src=asset_url(image["file"]), alt=image["alt"]) if image else None
        groups.append(dict(question=q, parts=parts, figure=figure, grid=attempt.responses.get(q["id"]),
                           reference=key.get("trace_key", {}).get("rows")))
    return page(request, "review", chapter, preview=True, attempt=attempt, groups=groups,
                appeals=attempt.appeals.filter(resolved_by=None), decisions=attempt.decisions.order_by("-pk"))


@transaction.atomic
def decide(request, chapter_id, attempt_id):
    chapter = teacher_chapter(request.user, chapter_id)
    attempt = get_object_or_404(ProcessorAttempt, chapter=chapter, pk=attempt_id)
    work.lock_student(attempt.student_id)
    attempt.refresh_from_db()
    if request.POST.get("revision") != str(attempt.decisions.count()):
        return HttpResponse("The marking has changed. Reload before continuing.", status=409)
    reason = request.POST.get("reason", "").strip()
    if not reason or len(reason) > 4000 or "\0" in reason:
        return HttpResponse("Give the evidence for your decision.", status=400)
    changes = {}
    for pid, mark in attempt.marks.items():
        value = request.POST.get("mark:" + pid, "")
        comment = request.POST.get("comment:" + pid, "").strip()
        if not value and not comment:
            continue
        if value not in ("0", "1") or len(comment) > 1000 or "\0" in comment:
            return HttpResponse("Select the mark for each comment.", status=400)
        score = int(value)
        # An old AI explanation may contradict a correction. Keep it in the
        # original audit record, never next to a different mark.
        updated = {**mark, "score": score, "moderate": False, "source": "teacher", "checking": False,
                   "comment": comment or (mark.get("comment", "") if score == mark["score"] else ""),
                   "carried": bool(mark.get("carried") and score)}
        changes[pid] = {"before": mark, "after": updated}
        attempt.marks[pid] = updated
    if not changes:
        return HttpResponse("Select at least one part to review.", status=400)
    decision = ProcessorReview.objects.create(attempt=attempt, teacher=request.user, changes=changes, reason=reason)
    attempt.appeals.filter(resolved_by=None).update(resolved_by=decision)
    attempt.save(update_fields=["marks"])
    if attempt.position == 39:
        # A corrected paper must be explicitly approved again, even after an appeal.
        ProcessorAssignment.objects.filter(chapter=chapter, student=attempt.student).update(
            reviewed_at=None, approved_at=None, approved_by=None)
    work.mark_progress(attempt)
    messages.success(request, "Decision saved. The submitted answers and initial marking were preserved.")
    return _back(chapter, attempt.student)


def _cell(value):
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export(request, chapter_id, student_id):
    chapter = teacher_chapter(request.user, chapter_id)
    student = get_object_or_404(_students(), pk=student_id)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="processor-attempts.csv"'
    out = csv.writer(response)
    out.writerow(["revision", "unit", "form", "group", "part", "attempt", "submitted", "response",
                  "hint", "carried", "mark", "status"])
    for attempt in ProcessorAttempt.objects.filter(chapter=chapter, student=student).order_by("submitted_at"):
        unit = chapter.unit(attempt.position, attempt.form)
        for q in unit["questions"]:
            for p in q["parts"]:
                pid = p["id"]
                if pid not in attempt.marks:
                    continue
                m = attempt.marks[pid]
                value = attempt.responses.get(pid, attempt.responses.get(q["id"]))
                out.writerow([chapter.revision, unit["meta"]["id"], attempt.form, q["id"], pid, attempt.number,
                              attempt.submitted_at.isoformat(), _cell(value), pid in attempt.hints,
                              m.get("carried", False), m["score"], "pending" if m.get("moderate") else "scored"])
    return response


def resource(request, chapter_id, filename):
    chapter = teacher_chapter(request.user, chapter_id)
    files = {
        "Student-Recall.pdf": "teacher/follow-up/Student-Recall.pdf",
        "Private-Guide.pdf": "teacher/follow-up/Private-Guide.pdf",
        "mastery-38.pdf": "teacher/units/38/Unit-38-Private-Mark-Scheme.pdf",
        **{f"mastery-{n}.md": f"teacher/units/{n}/teacher-mark-scheme.md" for n in (13, 28, 37)},
        **{f"assessment-{form}.pdf": chapter.payload["assessment"]["forms"][form]["mark_scheme"]
           for form in ("A", "B")},
    }
    if filename not in files:
        raise Http404
    media = "application/pdf" if filename.endswith(".pdf") else "text/plain; charset=utf-8"
    with ZipFile(BytesIO(chapter.archive.content)) as archive:
        return HttpResponse(archive.read(files[filename]), content_type=media)
