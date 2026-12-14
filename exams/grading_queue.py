"""Persistent backoff shared by the course and exam workers."""

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from .models import Attempt


RETRY_DELAYS = (30, 120, 600, 1800, 3600)


def ready_for_grading(now):
    return Q(grading_retry_at__isnull=True) | Q(grading_retry_at__lte=now)


def retry_fields(job):
    failures = min((job.grading_failures or 0) + 1, len(RETRY_DELAYS))
    return {
        "status": job.Status.PENDING,
        "grading_failures": failures,
        "grading_retry_at": timezone.now() + timedelta(seconds=RETRY_DELAYS[failures - 1]),
        "grading_started_at": None,
    }


def live_grading_active():
    return Attempt.objects.filter(
        Q(status=Attempt.Status.GRADING) |
        (Q(status=Attempt.Status.PENDING) & ready_for_grading(timezone.now()))
    ).exists()
