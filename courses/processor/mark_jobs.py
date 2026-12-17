"""Background semantic marking. No provider request holds a database lock."""
from datetime import timedelta
import os
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from exams.models import Student
from . import ai_marker
from .models import ProcessorAttempt, ProcessorMarkJob
from .work import mark_progress


LEASE = timedelta(minutes=5)
RETRIES = (timedelta(seconds=15), timedelta(minutes=1))


def prepare_jobs(unit, answers, marks):
    """Run only for new submissions. Existing scores and unsubmitted groups are never queued."""
    jobs = []
    configured = bool(os.environ.get("OPENAI_API_KEY", "").strip())
    for task in unit["questions"]:
        selected = [p["id"] for p in task["parts"] if p["kind"] == "open" and p["id"] in marks]
        if not selected:
            continue
        nonempty = []
        for pid in selected:
            if not answers[pid].strip():
                marks[pid] = dict(score=0, carried=False, moderate=False, source="blank",
                                  comment="This part was left blank. Give a response to the specific prompt.")
            elif configured:
                marks[pid].update(checking=True, reason="Automatic marking in progress.")
                nonempty.append(pid)
            else:
                marks[pid].update(reason="Automatic marking is not configured. Review against this criterion.")
        if nonempty:
            jobs.append(task["id"])
    return jobs


@transaction.atomic
def claim_job():
    now = timezone.now()
    job = ProcessorMarkJob.objects.select_for_update(skip_locked=True).filter(
        available_at__lte=now,
    ).order_by("available_at", "pk").first()
    if job:
        job.lease = uuid4()
        job.runs += 1
        job.available_at = now + LEASE
        job.save(update_fields=["lease", "runs", "available_at"])
    return job


def _unresolved(unit, task, attempt):
    group = next(q for q in unit["questions"] if q["id"] == task)
    return {p["id"] for p in group["parts"] if p["kind"] == "open"
            and attempt.marks[p["id"]].get("checking") and attempt.marks[p["id"]]["score"] is None}


def _manual(reason):
    return dict(score=None, carried=False, moderate=True, reason=reason, comment="", evidence="")


def _eligible(chapter, student):
    return (chapter.active and chapter.section.published and chapter.section.course.published
            and not student.anonymized_at and student.grade == chapter.section.course.grade == 10)


@transaction.atomic
def _commit(job, student_id, decisions):
    # A timeout or a teacher decision may supersede this worker while it waits for the provider.
    student = Student.objects.select_for_update().filter(pk=student_id).first()
    current = ProcessorMarkJob.objects.select_for_update().filter(pk=job.pk, lease=job.lease).first()
    if not student or not current or not current.lease:
        return
    attempt = ProcessorAttempt.objects.select_related("chapter__section__course").get(pk=current.attempt_id)
    unit = attempt.chapter.unit(attempt.position, attempt.form)
    remaining = _unresolved(unit, current.task, attempt)
    if not _eligible(attempt.chapter, student):
        decisions = {pid: _manual("Check this response manually before release.") for pid in remaining}
    current.lease = None
    current.available_at = None
    if not remaining:
        current.outcome = "superseded"
    else:
        decisions = decisions or {}
        retry = bool(remaining - decisions.keys()) and current.runs <= len(RETRIES)
        for pid in remaining:
            if retry and pid not in decisions:
                continue
            row = decisions.get(pid) or _manual(
                "Automatic marking could not verify a decision. Review this response.")
            attempt.marks[pid] = attempt.automatic_marks[pid] = {**row, "source": "ai"}
        if retry:
            current.available_at = timezone.now() + RETRIES[current.runs - 1]
        else:
            group = next(q for q in unit["questions"] if q["id"] == current.task)
            review = any(attempt.marks[p["id"]]["moderate"] for p in group["parts"] if p["kind"] == "open")
            current.outcome = "review" if review else "scored"
        if decisions or not retry:
            attempt.save(update_fields=["marks", "automatic_marks"])
        if attempt.completed:
            mark_progress(attempt)
    current.save(update_fields=["outcome", "lease", "available_at"])


def process_job(job):
    attempt = ProcessorAttempt.objects.select_related("chapter__section__course", "student").get(pk=job.attempt_id)
    chapter = attempt.chapter
    unit = chapter.unit(attempt.position, attempt.form)
    fields = _unresolved(unit, job.task, attempt)
    decisions = {}
    if fields:
        if not _eligible(chapter, attempt.student) or job.runs > len(RETRIES) + 1:
            decisions = {pid: _manual("Check this response manually before release.") for pid in fields}
        else:
            try:
                decisions = ai_marker.mark_group(unit, job.task, attempt.responses, part_ids=fields)
            except ai_marker.MarkerUnavailable as error:
                decisions = error.verified
    _commit(job, attempt.student_id, decisions)


def retry_after_error(job):
    """Bound unexpected failures too. Never log the provider response or any learner text."""
    _commit(job, job.attempt.student_id, None)
