from datetime import timedelta

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST

from courses.models import LessonQuestion, Section
from exams.models import Attempt, Exam, Question, Student

from .models import QuestionReport


REPORTS_PER_MINUTE = 8


def _lesson_target(student, question_id, revision):
    question = LessonQuestion.objects.filter(
        Section.publication_filter("lesson__section__"), pk=question_id, active=True,
        lesson__section__course__published=True, lesson__section__course__grade=student.grade,
    ).only("revision").first()
    if question and (not revision or revision == str(question.revision)):
        return {"lesson_question": question, "lesson_revision": question.revision}


def _exam_target(student, question_id, attempt_id):
    if not (attempt_id.isascii() and attempt_id.isdecimal() and len(attempt_id) <= 19):
        return None
    attempt = (Attempt.objects.filter(pk=int(attempt_id), invitation__student=student)
               .select_related("invitation__exam").first())
    if not attempt or question_id not in attempt.question_ids:
        return None
    exam = attempt.invitation.exam
    if attempt.status == Attempt.Status.ACTIVE:
        if attempt.deadline_at and attempt.deadline_at <= timezone.now():
            return None
    elif exam.feedback_waits_for_release or (exam.mode == Exam.Mode.FIXED and attempt.status != Attempt.Status.DONE):
        # Match the question visibility rules on the results page.
        return None
    if Question.objects.filter(pk=question_id, invitation_id=attempt.invitation_id, exam=exam).exists():
        return {"exam_question_id": question_id}


@require_POST
@transaction.atomic
def report_question(request, source, question_id):
    """Accept feedback separately from answer submission, grading and appeals."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to report a problem."}, status=401)
    category = request.POST.get("category")
    comment = request.POST.get("comment", "").strip()
    if category not in QuestionReport.Category.values:
        return JsonResponse({"error": "Choose a problem type."}, status=400)
    if len(comment) > 1000 or "\x00" in comment:
        return JsonResponse({"error": "Enter a valid comment of up to 1,000 characters."}, status=400)

    # Serialize rate limiting and duplicate detection across the student's tabs.
    student = Student.objects.select_for_update().filter(user=request.user, anonymized_at__isnull=True).first()
    if not student:
        return JsonResponse({"error": "A student account is required."}, status=403)
    target = None
    if source == "lesson":
        target = _lesson_target(student, question_id, request.POST.get("revision"))
    elif source == "exam":
        target = _exam_target(student, question_id, request.POST.get("attempt_id", ""))
    if not target:
        return JsonResponse({"error": "This question is unavailable. Refresh the page."}, status=404)

    reports = QuestionReport.objects.filter(student=student)
    existing = reports.filter(**target, category=category, resolved=False).first()
    if existing:
        if existing.comment == comment:
            return JsonResponse({"ok": True})
        return JsonResponse({"error": "You already reported this problem."}, status=409)
    if reports.filter(created_at__gte=timezone.now() - timedelta(minutes=1)).count() >= REPORTS_PER_MINUTE:
        return JsonResponse({"error": "Please wait a minute before reporting another problem."}, status=429)
    QuestionReport.objects.create(student=student, **target, category=category, comment=comment)
    return JsonResponse({"ok": True})
