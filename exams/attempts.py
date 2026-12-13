"""Prepare a student's fixed paper and start its timer inside the caller's transaction."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import Attempt, Exam, Invitation, Question


def prepare_fixed_invitation(invitation):
    """The caller holds the exam lock and owns or has locked this invitation."""
    exam = invitation.exam
    source = list(exam.questions.filter(invitation__isnull=True).order_by("slot"))
    if (exam.mode != Exam.Mode.FIXED or len(source) != exam.question_count
            or [q.slot for q in source] != list(range(1, exam.question_count + 1))
            or sum(q.points for q in source) != exam.total_points):
        raise ValidationError("The uploaded question set does not match the exam totals.")
    if invitation.questions.exists():
        raise ValidationError("This invitation already has a question set.")
    fields = ("slot", "kind", "points", "subtopic", "stem", "options", "interaction", "correct_option",
              "rubric", "model_answer", "subtopic_explanation", "answer_explanation", "image",
              "grading_mode", "requires_image", "portable_data")
    Question.objects.bulk_create([
        Question(exam=exam, invitation=invitation, **{field: getattr(q, field) for field in fields})
        for q in source
    ])
    invitation.variant_status = Invitation.VariantStatus.READY
    invitation.generation_error = ""
    invitation.save(update_fields=["variant_status", "generation_error"])


def start_attempt(invitation, exam):
    ids = list(invitation.questions.order_by("slot").values_list("id", flat=True))
    if invitation.variant_status != Invitation.VariantStatus.READY or len(ids) != exam.question_count:
        raise ValidationError("Your question set is not ready yet.")
    attempt, _ = Attempt.objects.get_or_create(
        invitation=invitation,
        defaults={"question_ids": ids, "deadline_at": timezone.now() + timedelta(minutes=exam.duration_minutes)},
    )
    return attempt
