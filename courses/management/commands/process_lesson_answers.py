import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from courses.jobs import check_answer, explain_answer
from courses.models import LessonAnswer


def _grading_queue(now, stale):
    # Restrict the first-response lookup to the indexed error queue. This also
    # recovers old failures even when a later submission was already graded.
    status = LessonAnswer.Status
    failed = LessonAnswer.first_mastery_answers().filter(status=status.ERROR).filter(
        Q(grading_started_at__isnull=True) | Q(grading_started_at__lte=now - timedelta(seconds=15)),
    ).order_by()
    return LessonAnswer.objects.filter(
        Q(status=status.PENDING)
        | (Q(status=status.GRADING) & (Q(grading_started_at__isnull=True) | Q(grading_started_at__lt=stale)))
        | Q(status=status.ERROR, pk__in=failed.values("pk")),
    )


def claim_job(prefer_explanation=False):
    now = timezone.now()
    stale = now - timedelta(minutes=10)
    order = ("explanation", "grading") if prefer_explanation else ("grading", "explanation")
    with transaction.atomic():
        for kind in order:
            if kind == "grading":
                answer = (_grading_queue(now, stale).select_for_update(skip_locked=True)
                          .order_by("created_at", "id").first())
                if answer:
                    if answer.review_reason == LessonAnswer.MASTERY_RECHECK:
                        # A worker disappeared during the one allowed recovery.
                        answer.status = LessonAnswer.Status.REVIEW
                        answer.review_reason = "First-pass recheck timed out. Please review the original answer."
                        answer.checked_at = now
                        answer.save(update_fields=["status", "review_reason", "checked_at"])
                        continue
                    if answer.status == LessonAnswer.Status.ERROR or (
                        answer.status == LessonAnswer.Status.GRADING
                        and LessonAnswer.first_mastery_answers().filter(pk=answer.pk).exists()
                    ):
                        answer.review_reason = LessonAnswer.MASTERY_RECHECK
                    answer.status = LessonAnswer.Status.GRADING
                    answer.grading_started_at = timezone.now()
                    answer.save(update_fields=["status", "grading_started_at", "review_reason"])
                    return answer, kind
            else:
                answer = (LessonAnswer.objects.select_for_update(skip_locked=True)
                          .filter(Q(explanation_status=LessonAnswer.ExplanationStatus.PENDING) |
                                  Q(explanation_status=LessonAnswer.ExplanationStatus.GENERATING,
                                    explanation_started_at__lt=stale))
                          .order_by("created_at", "id").first())
                if answer:
                    answer.explanation_status = LessonAnswer.ExplanationStatus.GENERATING
                    answer.explanation_started_at = timezone.now()
                    answer.save(update_fields=["explanation_status", "explanation_started_at"])
                    return answer, kind
    return None, None


class Command(BaseCommand):
    help = "Grades lesson answers and prepares requested explanations."

    def handle(self, *args, **options):
        prefer_explanation = False
        while True:
            answer, kind = claim_job(prefer_explanation)
            prefer_explanation = not prefer_explanation
            if not answer:
                time.sleep(2)
                continue
            # check_answer resets review_reason on the in-memory instance. Keep
            # the recovery flag and the existing claim timestamp across errors.
            retrying = answer.review_reason == LessonAnswer.MASTERY_RECHECK
            try:
                if kind == "grading":
                    check_answer(answer)
                else:
                    explain_answer(answer)
            except Exception as exc:
                if kind == "grading":
                    reason = type(exc).__name__
                    if retrying:
                        reason = f"First-pass grading failed again ({reason}). Please review the original answer."
                    LessonAnswer.objects.filter(pk=answer.pk, status=LessonAnswer.Status.GRADING,
                                                grading_started_at=answer.grading_started_at).update(
                        status=LessonAnswer.Status.REVIEW if retrying else LessonAnswer.Status.ERROR,
                        review_reason=reason[:500])
                else:
                    LessonAnswer.objects.filter(pk=answer.pk,
                                                explanation_status=LessonAnswer.ExplanationStatus.GENERATING,
                                                explanation_started_at=answer.explanation_started_at).update(
                        explanation_status=LessonAnswer.ExplanationStatus.ERROR)
                self.stderr.write(f"Could not process lesson answer {answer.pk}: {type(exc).__name__}")
