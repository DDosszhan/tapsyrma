"""One transaction per draft update or submission. Lock the learner before touching work or windows."""
from datetime import timedelta
from hashlib import sha256
import json
from uuid import UUID

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import salted_hmac

from courses.models import LessonProgress
from exams.models import Student
from .access import active_work, permitted, require_entry
from .grading import grade, response_ids, validate_responses
from .models import ProcessorAssignment, ProcessorAttempt, ProcessorClosure, ProcessorDraft


class Conflict(ValueError):
    pass


def lock_student(pk):
    return get_object_or_404(Student.objects.select_for_update(), pk=pk, grade=10)


def storage_key(chapter, student, position, form, task):
    """An opaque, account-bound key for encrypted recovery across browser restarts."""
    scope = [chapter.pk, chapter.revision, chapter.sha256, student.pk, student.user_id, position, form, task]
    return salted_hmac("processor-recovery-v1", json.dumps(scope), algorithm="sha256").hexdigest()


def _operation(body):
    if "operation_id" not in body:  # Internal, synchronous callers.
        return None, ""
    value = body["operation_id"]
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("Invalid operation.")
    token = UUID(value)
    digest = sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return token, digest


def task_ids(unit):
    if unit["meta"]["type"] in ("learn", "practice"):
        return [q["id"] for q in unit["questions"]]
    return [""]


@transaction.atomic
def start_mastery(chapter, student, position):
    """Create one untimed, whole-unit draft before disclosing the paper."""
    lock_student(student.pk)
    require_entry(chapter, student, position)
    if chapter.unit(position)["meta"]["type"] != "mastery" or active_work(chapter, student) not in (None, position):
        raise Http404
    scope = dict(chapter=chapter, student=student, position=position, form="", task="")
    if ProcessorAttempt.objects.filter(**scope).exists():
        raise Http404
    return ProcessorDraft.objects.get_or_create(**scope)[0]


@transaction.atomic
def start(chapter, student, form):
    lock_student(student.pk)
    require_entry(chapter, student, 39)
    if active_work(chapter, student) not in (None, 39):
        raise Http404
    assignment = ProcessorAssignment.objects.filter(chapter=chapter, student=student).first()
    scope = dict(chapter=chapter, student=student, position=39, form=form)
    if not permitted(assignment, form) or ProcessorAttempt.objects.filter(**scope).exists():
        raise Http404
    timed = assignment.a_timed if form == "A" else assignment.b_timed
    deadline = timezone.now() + timedelta(minutes=55) if timed else None
    return ProcessorDraft.objects.get_or_create(**scope, task="", defaults={"deadline_at": deadline})[0]


def mark_progress(attempt):
    from .analytics import practice_results

    chapter, student, pos = attempt.chapter, attempt.student, attempt.position
    lesson = chapter.section.lessons.get(position=pos)
    # completed_at is the first time this unit granted access and scheduled
    # recall. Regrading changes the current score without rewriting history.
    progress, _ = LessonProgress.objects.get_or_create(student=student, lesson=lesson)
    if progress.completed_at is not None:
        return
    work = ProcessorAttempt.objects.filter(chapter=chapter, student=student, position=pos)
    unit = chapter.unit(pos)
    kind = unit["meta"]["type"]
    if kind == "practice":
        attempts = work.only("position", "task", "marks", "points", "submitted_at")
        complete = practice_results([unit], attempts)[pos].full_credit_date is not None
    elif kind == "learn":
        complete = set(task_ids(unit)).issubset(set(work.values_list("task", flat=True)))
    else:
        complete = True  # Completion records independent submission, not mastery or a pass.
    if complete:
        progress.completed_at = timezone.now()
        progress.save(update_fields=["completed_at"])


def finish(draft, *, timed_out=False, closed_by=None, reason=""):
    from .mark_jobs import prepare_jobs

    unit = draft.chapter.unit(draft.position, draft.form)
    raw = draft.responses.copy()
    if timed_out or closed_by:
        grids = {q["id"] for q in unit["questions"] if "trace" in q}
        for key in response_ids(unit):
            raw.setdefault(key, [] if key in grids else "")
    answers = validate_responses(unit, raw, task=draft.task, final=True)
    marks = grade(unit, answers)
    expected = sum(q["points"] for q in unit["questions"] if not draft.task or q["id"] == draft.task)
    if len(marks) != expected:
        raise ValueError("Missing marking criteria.")
    jobs = prepare_jobs(unit, answers, marks)
    attempt = ProcessorAttempt.objects.create(
        student=draft.student, chapter=draft.chapter, position=draft.position, task=draft.task, form=draft.form,
        number=draft.number, responses=answers, marks=marks, automatic_marks=marks, points=expected,
        hints=draft.hints, scratch=draft.scratch, timed_out=timed_out,
        last_operation=draft.last_operation, operation_hash=draft.operation_hash,
    )
    if closed_by:
        ProcessorClosure.objects.create(
            attempt=attempt, teacher=closed_by, reason=reason,
            started_at=draft.started_at, saved_at=draft.updated_at, version=draft.version,
        )
    for task in jobs:
        attempt.mark_jobs.create(task=task)
    if draft.pk:
        draft.delete()
    mark_progress(attempt)
    return attempt


@transaction.atomic
def expire(chapter, student):
    student = lock_student(student.pk)
    drafts = ProcessorDraft.objects.filter(chapter=chapter, student=student, position=39, deadline_at__lte=timezone.now())
    for draft in drafts:
        draft.chapter, draft.student = chapter, student
        finish(draft, timed_out=True)


@transaction.atomic
def close_draft(chapter, student, draft_id, *, teacher, version, reason):
    """Finish only the exact independent draft the teacher confirmed on screen."""
    student = lock_student(student.pk)
    if student.anonymized_at or not student.user.is_active:
        raise Http404
    scope = dict(chapter=chapter, student=student, task="")
    draft = get_object_or_404(ProcessorDraft, pk=draft_id, **scope)
    draft.chapter, draft.student = chapter, student
    if draft.position == 39:
        window = ProcessorAssignment.objects.filter(chapter=chapter, student=student).first()
        if not permitted(window, draft.form) or window.approved_at:
            raise Http404
    elif draft.form or chapter.unit(draft.position)["meta"]["type"] != "mastery":
        raise Http404
    if ProcessorAttempt.objects.filter(**scope, position=draft.position, form=draft.form).exists():
        raise Conflict("The work has already been submitted.")
    # Expiration takes precedence, even when a save raced the confirmation.
    if draft.deadline_at and timezone.now() >= draft.deadline_at:
        return finish(draft, timed_out=True)
    if str(draft.version) != version:
        raise Conflict("The student saved newer work. Check the latest save before trying again.")
    return finish(draft, closed_by=teacher, reason=reason)


def _scratch(unit, task, values):
    allowed = {q["id"] for q in unit["questions"] if q.get("scratch_workspace") and (not task or q["id"] == task)}
    if not isinstance(values, dict) or values.keys() - allowed:
        raise ValueError("Unexpected working space.")
    for rows in values.values():
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("Invalid working grid.")
        for row in rows:
            if not isinstance(row, list) or len(row) != 7 or not all(
                isinstance(cell, str) and len(cell) <= 80 and "\x00" not in cell for cell in row
            ):
                raise ValueError("Invalid working row.")
            "".join(row).encode()
        while rows and not any(cell.strip() for cell in rows[-1]):
            rows.pop()
    return values


def retry_allowed(attempt):
    return bool(attempt.task and attempt.completed and not attempt.appeals.filter(resolved_by=None).exists())


@transaction.atomic
def write(chapter, student, position, form, task, body):
    lock_student(student.pk)
    require_entry(chapter, student, position)
    if active_work(chapter, student) not in (None, position):
        raise Http404
    if (position == 39 and form not in ("A", "B")) or (position != 39 and form):
        raise Http404
    unit = chapter.unit(position, form)
    if task not in task_ids(unit):
        raise Http404
    if not isinstance(body, dict) or body.keys() - {
        "action", "version", "attempt", "responses", "hint", "scratch", "operation_id",
    }:
        raise ValueError("Unexpected submission data.")
    action = body.get("action")
    if action not in ("save", "submit", "hint", "retry") or any(
        type(body.get(k)) is not int for k in ("version", "attempt")
    ):
        raise ValueError("Unknown operation or missing version.")
    token, digest = _operation(body)
    scope = dict(chapter=chapter, student=student, position=position, form=form, task=task)
    draft = ProcessorDraft.objects.filter(**scope).first()
    last = ProcessorAttempt.objects.filter(**scope).order_by("-number").first()
    if last and not task and hasattr(last, "closure"):
        raise Conflict("Your teacher submitted the last saved version. Reload to see the submission.")
    if not draft and not last and unit["meta"]["type"] == "mastery":
        raise Http404
    record = draft or last
    replay = token and record and token == record.last_operation
    if replay and digest != record.operation_hash:
        raise Conflict("This operation has already been used for a different change.")
    if position == 39:
        window = ProcessorAssignment.objects.filter(chapter=chapter, student=student).first()
        if last and last.timed_out:
            return {"expired": True}
        if not permitted(window, form):
            raise Http404
        if last:
            # A lost acknowledgement may trigger a second POST. Return a receipt
            # only, without exposing scores or changing the first submission.
            if action == "submit" and body["attempt"] == last.number:
                if (last.responses == validate_responses(unit, body.get("responses"), final=True)
                        and last.scratch == _scratch(unit, task, body.get("scratch", last.scratch))):
                    return {"version": 0}
                raise Conflict("Already submitted. Reload to see the receipt.")
            raise Http404
        if not draft:
            raise Http404
        if draft.deadline_at and timezone.now() >= draft.deadline_at:
            finish(draft, timed_out=True)
            return {"expired": True}
    if draft and replay:
        result = {"version": draft.version}
        if action == "hint":
            result["hint"] = next(p["hint"] for q in unit["questions"] if q["id"] == task
                                  for p in q["parts"] if p["id"] == body["hint"])
        return result
    if action == "retry":
        if not last or not retry_allowed(last) or draft or body["attempt"] != last.number or body["version"] != 0:
            raise Conflict("A new attempt cannot be started.")
        ProcessorDraft.objects.create(**scope, number=last.number + 1, last_operation=token, operation_hash=digest)
        return {"version": 0}
    if not draft:
        if last:
            if (action == "submit" and body["attempt"] == last.number
                    and last.responses == validate_responses(unit, body.get("responses"), task=task, final=True)
                    and last.scratch == _scratch(unit, task, body.get("scratch", last.scratch))):
                return {"version": 0}
            raise Conflict("Already submitted. Reload before continuing.")
        draft = ProcessorDraft(**scope)
    if body["attempt"] != draft.number or body["version"] != draft.version:
        raise Conflict("Newer work exists. Copy any unsaved text and reload this page.")
    result = {}
    if action == "hint":
        if not task:
            raise Http404
        hints = {p["id"]: p["hint"] for q in unit["questions"] if q["id"] == task
                 for p in q["parts"] if p.get("hint")}
        key = body.get("hint")
        if not isinstance(key, str) or key not in hints:
            raise ValueError("Unknown hint.")
        if key not in draft.hints:
            draft.hints = [*draft.hints, key]
        result["hint"] = hints[key]
    if action != "hint" or "responses" in body:
        answers = validate_responses(unit, body.get("responses"), task=task, final=action == "submit")
        draft.responses = {**draft.responses, **answers}
    if "scratch" in body:
        draft.scratch = _scratch(unit, task, body["scratch"])
    draft.last_operation, draft.operation_hash = token, digest
    draft.version += 1
    result["version"] = draft.version
    if action == "submit":
        if task and not all(v.strip() for v in draft.responses.values()):
            raise ValueError("Submit every part of the task.")
        if not any(v.strip() if isinstance(v, str) else v for v in draft.responses.values()):
            raise ValueError("Enter at least one response before submitting.")
        finish(draft)
    else:
        draft.save()
    return result
