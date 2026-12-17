"""Learner routes. A template never receives a grader key or an unassigned task."""
import json

from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from courses.models import LessonProgress
from . import analytics, work
from .access import (
    active_work, learner_chapter, needs_mastery_start, progress, released, require_entry, sitting, teacher_chapter,
)
from .assets import links
from .models import ProcessorAppeal, ProcessorAssignment, ProcessorAttempt, ProcessorDraft, ProcessorExtra
from .presentation import present


SECTION_TITLES = {
    "4.1": "4.1 · CPU architecture",
    "4.2": "4.2 · Assembly language",
    "4.3": "4.3 · Bit manipulation",
    "chapter": "Chapter review and assessment",
}
MAP_ICONS = {"learn": "theory", "practice": "practice", "mastery": "mastery", "assessment": "time"}


def page(request, name, chapter, **context):
    # Do not hand a template the revision's private payload or archive relation.
    index = {"pk": chapter.pk, "section": {
        "course_id": chapter.section.course_id, "course": {"title": chapter.section.course.title},
        "published": chapter.section.published,
    }}
    learner_layout = name in {"overview", "unit", "mastery_start", "sitting", "analytics", "revision"}
    return render(request, "courses/processor/" + name + ".html",
                  {"chapter": index, "chapter_design": learner_layout, **context})


def rows(chapter, student=None, *, attempts=None):
    unlocked_by = progress(chapter, student) if student else set()
    units = chapter.payload["units"]
    labels = {unit["meta"]["id"]: f'Unit {unit["position"]:02d}' for unit in units}
    opened = set()
    practice = {}
    if student:
        opened = set(LessonProgress.objects.filter(
            student=student, lesson__section=chapter.section, completed_at__isnull=True,
        ).values_list("lesson__unit_id", flat=True))
        if attempts is None:
            attempts = analytics.practice_attempts(chapter, student)
        practice = analytics.practice_results(units, attempts)
    result = []
    for unit in units:
        m = unit["meta"]
        current = practice.get(unit["position"])
        granted = m["id"] in unlocked_by
        done = granted and (not current or current.full_credit_date is not None)
        missing = [labels.get(key, "previous unit") for key in m["prerequisites"] if key not in unlocked_by]
        result.append(dict(position=unit["position"], title=m["title"], kind=m["type"], section=m["section"],
                           heading=SECTION_TITLES.get(m["section"], m["section"]), icon=MAP_ICONS[m["type"]],
                           requires=", ".join(missing), opened=granted or m["id"] in opened,
                           marks=m["marks"], done=done, count=len(unit["questions"]),
                           score=current.score if current else None, revised=granted and not done,
                           locked=bool(student and missing)))
    return result


def overview(request, chapter_id):
    chapter, student = learner_chapter(request.user, chapter_id)
    work.expire(chapter, student)
    current = active_work(chapter, student)
    if current:
        return redirect("processor_unit", chapter.pk, current)
    attempts = analytics.practice_attempts(chapter, student)
    lessons = rows(chapter, student, attempts=attempts)
    target = next((item for item in lessons if not item["locked"] and not item["done"]), None)
    return page(request, "overview", chapter, subject=chapter.section.course.subject,
                rows=lessons, target=target, started=any(item["opened"] for item in lessons),
                completed_count=sum(item["done"] for item in lessons),
                due_count=analytics.due_count(chapter, student, attempts=attempts))


def _result(unit, attempt):
    if not attempt.completed:
        return {"pending": True, "checking": any(row.get("checking") for row in attempt.marks.values()),
                "score": None, "points": attempt.points, "parts": {}}
    fields = {p["id"]: p for q in unit["questions"] for p in q["parts"]}
    traces = {p["id"]: q["id"] for q in unit["questions"] if "trace" in q for p in q["parts"]}
    feedback = {p["id"]: p.get("feedback", "") for key in unit["keys"] for p in key["parts"]}
    parts = {}
    for pid, row in attempt.marks.items():
        text = row.get("comment", "")
        if not text and fields[pid]["kind"] != "open":
            text = feedback.get(pid, "")
        parts[pid] = {"score": row["score"], "carried": row.get("carried", False), "feedback": text}
        if pid in traces:
            parts[pid].update(prompt=fields[pid]["prompt"], trace_id=traces[pid])
    return dict(pending=False, checking=False, score=attempt.score, points=attempt.points, parts=parts)


def _review_state(unit, attempt):
    return dict(
        result=_result(unit, attempt), retry=work.retry_allowed(attempt),
        appeal_url=reverse("processor_appeal", args=[attempt.chapter_id, attempt.pk])
        if attempt.completed and not attempt.appeals.filter(resolved_by=None).exists() else "",
    )


def status(request, chapter_id, attempt_id):
    chapter, student = learner_chapter(request.user, chapter_id)
    attempt = get_object_or_404(ProcessorAttempt, chapter=chapter, student=student,
                                position__lt=39, form="", pk=attempt_id)
    require_entry(chapter, student, attempt.position)
    if active_work(chapter, student):
        raise Http404
    scope = dict(chapter=chapter, student=student, position=attempt.position, task=attempt.task)
    if (ProcessorDraft.objects.filter(**scope).exists()
            or ProcessorAttempt.objects.filter(**scope, number__gt=attempt.number).exists()):
        raise Http404
    return JsonResponse(_review_state(chapter.unit(attempt.position), attempt))


def _sessions(chapter, student, unit):
    pos, form = unit["position"], unit["form"]
    scope = dict(chapter=chapter, student=student, position=pos, form=form)
    drafts = {d.task: d for d in ProcessorDraft.objects.filter(**scope)}
    attempts = {a.task: a for a in ProcessorAttempt.objects.filter(**scope).order_by("number")}
    sessions = {}
    for task in work.task_ids(unit):
        draft = drafts.get(task)
        last = attempts.get(task)
        submitted = last and not draft
        record = draft or last
        url = reverse("processor_save", args=[chapter.pk, pos, form or "main", task or "all"])
        state = _review_state(unit, last) if submitted else dict(result=None, retry=False, appeal_url="")
        checking = submitted and pos < 39 and state["result"]["checking"]
        sessions[task] = dict(
            url=url, version=draft.version if draft else 0, attempt=record.number if record else 1,
            storage_key=work.storage_key(chapter, student, pos, form, task),
            last_operation=str(record.last_operation) if record and record.last_operation else "",
            status_url=reverse("processor_status", args=[chapter.pk, last.pk]) if checking else "",
            responses=record.responses if record else {}, scratch=record.scratch if record else {},
            hints=record.hints if record else [], submitted=bool(submitted), locked=bool(submitted),
            closed=bool(submitted and not task and hasattr(last, "closure")),
            timed_out=bool(submitted and last.timed_out),
            **state,
        )
    return sessions, drafts.get("").deadline_at if form and drafts.get("") else None


def unit_view(request, chapter_id, position, form="", *, preview=False):
    if not 1 <= position <= 39 or (position != 39 and form) or form not in ("", "A", "B"):
        raise Http404
    deadline, sessions = None, {}
    if preview:
        chapter = teacher_chapter(request.user, chapter_id)
        if position == 39 and not form:
            form = "A"
    else:
        chapter, student = learner_chapter(request.user, chapter_id)
        require_entry(chapter, student, position)
        work.expire(chapter, student)
        current = active_work(chapter, student)
        if current and current != position:
            return redirect("processor_unit", chapter.pk, current)
        if needs_mastery_start(chapter, student, position, current):
            unit = chapter.unit(position)
            return page(request, "mastery_start", chapter, position=position, title=unit["meta"]["title"],
                        marks=unit["meta"]["marks"], count=len(unit["questions"]))
        if position == 39:
            if not form:
                assignment = ProcessorAssignment.objects.filter(chapter=chapter, student=student).first()
                papers = ProcessorAttempt.objects.filter(
                    chapter=chapter, student=student, position=39,
                ).values_list("form", "closure__pk", "timed_out")
                submissions = {code: (closure_id is not None, timed_out) for code, closure_id, timed_out in papers}
                forms = []
                for code in ("A", "B"):
                    try:
                        state = sitting(chapter, student, code)
                    except Http404:
                        continue
                    closed, timed_out = submissions.get(code, (False, False))
                    forms.append(dict(code=code, state=state, timed=getattr(assignment, code.lower() + "_timed"),
                                      closed=closed, timed_out=timed_out))
                # A teacher or clock may submit an older server copy. Only clear
                # the browser backup for a confirmed learner submission.
                received = [work.storage_key(chapter, student, 39, item["code"], "") for item in forms
                            if item["state"] in ("receipt", "released")
                            and submissions.get(item["code"]) == (False, False)]
                return page(request, "sitting", chapter, forms=forms, received=received)
            state = sitting(chapter, student, form)
            if state != "running" and state != "released":
                return redirect("processor_unit", chapter.pk, 39)
        lesson = chapter.section.lessons.get(position=position)
        LessonProgress.objects.update_or_create(student=student, lesson=lesson, defaults={"last_opened_at": timezone.now()})
    unit = chapter.unit(position, form)
    if not preview:
        sessions, deadline = _sessions(chapter, student, unit)
        # A submission in another tab can finish between the access and session queries.
        if position == 39 and sessions[""]["submitted"] and not released(chapter, student):
            return redirect("processor_unit", chapter.pk, 39)
    independent = unit["meta"]["type"] in ("mastery", "assessment")
    asset_url, labs = links(chapter, unit, preview)
    data = present(unit, asset_url, independent=independent, sessions=sessions, preview=preview)
    paper = "paper.pdf" if position >= 38 else "paper.md"
    if not independent and not preview:
        for task in data["tasks"]:
            task["submitted"] = sessions[task["id"]]["submitted"]
    return page(request, "unit", chapter, position=position, form=form, **data, preview=preview, labs=labs,
                sessions=sessions, deadline=deadline, independent=independent,
                unit_badge={"lesson_type": MAP_ICONS[unit["meta"]["type"]]},
                submitted_count=sum(task.get("submitted", False) for task in data["tasks"]),
                independent_session=sessions.get(""),
                meta={k: unit["meta"][k] for k in ("title", "type", "id", "marks")},
                index_url=reverse("processor_teacher" if preview else "processor_overview", args=[chapter.pk]),
                paper_url=asset_url(paper) if independent else "",
                sheet_url=asset_url("trace-sheet.csv") if position >= 38 else "")


def begin(request, chapter_id, form):
    chapter, student = learner_chapter(request.user, chapter_id)
    work.start(chapter, student, form)
    return redirect("processor_form", chapter_id, 39, form)


def begin_mastery(request, chapter_id, position):
    chapter, student = learner_chapter(request.user, chapter_id)
    work.start_mastery(chapter, student, position)
    return redirect("processor_unit", chapter.pk, position)


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("Duplicate answer identifier.")
    return dict(pairs)


def save(request, chapter_id, position, form, task):
    chapter, student = learner_chapter(request.user, chapter_id)
    form = "" if form == "main" else form
    task = "" if task == "all" else task
    if request.content_type != "application/json" or len(request.body) > 1_000_000:
        return JsonResponse({"error": "Invalid request."}, status=400)
    try:
        payload = json.loads(request.body, object_pairs_hook=_unique)
        if not isinstance(payload, dict) or "operation_id" not in payload:
            raise ValueError("Missing operation.")
        key = payload.pop("storage_key", None)
        if not isinstance(key, str) or not constant_time_compare(
            key, work.storage_key(chapter, student, position, form, task)
        ):
            raise Http404
        result = work.write(chapter, student, position, form, task, payload)
    except work.Conflict as exc:
        return JsonResponse({"code": "conflict", "error": str(exc)}, status=409)
    except (ValueError, RecursionError):
        return JsonResponse({"error": "Check the response format and complete the task."}, status=400)
    except Http404:
        return JsonResponse({"error": "This task is unavailable."}, status=403)
    if result.get("expired"):
        return JsonResponse({"error": "Time ended. Your last saved work was submitted."}, status=410)
    result["redirect"] = ""
    if payload["action"] == "submit":
        result["submitted"] = True
    if payload["action"] in ("submit", "retry"):
        result["redirect"] = reverse("processor_unit", args=[chapter_id, position])
        if task:
            order = work.task_ids(chapter.unit(position))
            result["redirect"] += f"#question-{order.index(task)+1}"
    return JsonResponse(result)


def study(request, chapter_id, report):
    chapter, student = learner_chapter(request.user, chapter_id)
    work.expire(chapter, student)
    if active_work(chapter, student):
        raise Http404
    context = getattr(analytics, report)(chapter, student)
    return page(request, report, chapter, **context)


@transaction.atomic
def extra(request, chapter_id, extra_id):
    chapter, student = learner_chapter(request.user, chapter_id)
    work.lock_student(student.pk)
    if active_work(chapter, student) or not analytics.extra_available(chapter, student, extra_id):
        raise Http404
    response = request.POST.get("response", "")
    if not response.strip() or len(response) > 8000 or "\0" in response:
        raise Http404
    ProcessorExtra.objects.get_or_create(chapter=chapter, student=student, extra_id=extra_id, defaults={"response": response})
    return redirect(reverse("processor_revision", args=[chapter.pk]) + f"?review={extra_id}#extra-{extra_id}")


@transaction.atomic
def appeal(request, chapter_id, attempt_id):
    chapter, student = learner_chapter(request.user, chapter_id)
    work.lock_student(student.pk)
    if active_work(chapter, student):
        raise Http404
    a = get_object_or_404(ProcessorAttempt, chapter=chapter, student=student, pk=attempt_id)
    if not a.completed or (a.position == 39 and not released(chapter, student)):
        raise Http404
    reason = request.POST.get("reason", "").strip()
    if not 1 <= len(reason) <= 2000 or "\0" in reason:
        raise Http404
    ProcessorAppeal.objects.get_or_create(attempt=a, resolved_by=None, defaults={"reason": reason})
    return redirect("processor_unit", chapter.pk, a.position)
