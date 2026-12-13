from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student

from .jobs import check_answer, sync_lesson_completion
from .management.commands.process_lesson_answers import claim_job
from .mastery import objective_mastery, unit_mastery
from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section


class MasteryRecoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.teacher = users.create_superuser("teacher@example.invalid", "teacher@example.invalid")
        cls.student = Student.objects.create(
            user=users.create_user("learner@example.invalid"), name="Test learner", grade=10,
            password_change_required=False,
        )
        course = Course.objects.create(
            created_by=cls.teacher, title="Computing", subject="Computer Science", grade=10, published=True,
        )
        cls.section = Section.objects.create(course=course, title="Chapter", published=True)
        cls.lesson = Lesson.objects.create(
            section=cls.section, title="Mastery", lesson_type=Lesson.Type.MASTERY, unit_id="9618-5-u18",
        )
        cls.question = LessonQuestion.objects.create(
            lesson=cls.lesson, position=1, kind=LessonQuestion.Kind.OPEN, points=3, prompt="Explain the concept.",
            grading_criterion="A reasoned explanation", model_answer="Private model", objective_ids=["LT01"],
        )
        cls.args = [course.pk, cls.section.pk, cls.lesson.pk]

    def setUp(self):
        self.client.force_login(self.student.user)

    def answer(self, status, *, score=None, text="Original response"):
        return LessonAnswer.objects.create(
            student=self.student, question=self.question, question_revision=self.question.revision,
            status=status, score=score, answer=text,
        )

    def run_failing_worker(self):
        with patch("courses.jobs.grade_open", side_effect=RuntimeError("private detail")) as grade, patch(
            "courses.management.commands.process_lesson_answers.time.sleep", side_effect=StopIteration,
        ), self.assertRaises(StopIteration):
            call_command("process_lesson_answers", stderr=StringIO())
        grade.assert_called_once()

    def make_stale(self, answer):
        LessonAnswer.objects.filter(pk=answer.pk).update(grading_started_at=timezone.now() - timedelta(minutes=11))

    def test_failed_first_answer_is_rechecked_in_place_then_sent_to_teacher_on_second_failure(self):
        original = self.answer(LessonAnswer.Status.PENDING)
        self.run_failing_worker()
        original.refresh_from_db()
        self.assertEqual(original.status, LessonAnswer.Status.ERROR)
        self.assertFalse(original.can_retry)
        self.assertEqual(claim_job(), (None, None))
        for route in ("lesson_detail", "lesson_practice"):
            page = self.client.get(reverse(route, args=self.args))
            self.assertContains(page, "First pass saved.")
            self.assertContains(page, "No need to resubmit.")
            self.assertContains(page, "data-practice-pending")
            self.assertContains(page, 'data-state="pending"')
            for private in ("RuntimeError", "private detail", "Private model", "Resubmit question", "Try again"):
                self.assertNotContains(page, private)
        self.client.post(reverse("lesson_answer", args=[*self.args, self.question.pk]), {
            "answer": "Replacement", "revision": self.question.revision, "previous_answer_id": original.pk,
        })
        self.assertEqual(LessonAnswer.objects.count(), 1)
        self.make_stale(original)
        self.run_failing_worker()
        original.refresh_from_db()
        self.assertEqual(original.status, LessonAnswer.Status.REVIEW)
        self.assertEqual(original.answer, "Original response")
        self.assertIsNone(original.score)
        self.assertEqual(claim_job(), (None, None))
        page = self.client.get(reverse("lesson_practice", args=self.args))
        self.assertContains(page, "First pass awaiting teacher review.")
        self.assertNotContains(page, "data-practice-pending")
        self.assertNotContains(page, "RuntimeError")
        self.client.force_login(self.teacher)
        self.client.post(reverse("admin:courses_lessonanswer_changelist"), {
            "action": "mark_correct", "_selected_action": [original.pk],
        })
        report = unit_mastery(self.student, self.lesson)
        self.assertEqual((report.first_points, report.best_points, report.submissions), (3, 3, 1))
        self.assertFalse(report.first_reviews)

    def test_coexisting_legacy_error_and_better_retry_preserve_independent_and_best_scores(self):
        original = self.answer(LessonAnswer.Status.ERROR)
        retry = self.answer(LessonAnswer.Status.CORRECT, score=3, text="Improved submission")
        sync_lesson_completion(self.student.pk, self.lesson.pk)
        progress = LessonProgress.objects.get(lesson=self.lesson)
        for route in ("lesson_detail", "lesson_practice"):
            page = self.client.get(reverse(route, args=self.args))
            self.assertContains(page, "First pass saved.")
            self.assertContains(page, "data-practice-pending")
            self.assertContains(page, "Improved submission")
            self.assertNotContains(page, "Original response")
            self.assertContains(page, "<dd>3/3</dd>", count=1, html=True)
        job, kind = claim_job()
        self.assertEqual((job.pk, kind), (original.pk, "grading"))
        self.assertEqual(claim_job(), (None, None))
        page = self.client.get(reverse("lesson_practice", args=self.args))
        self.assertContains(page, "data-practice-pending")
        with patch("courses.jobs.grade_open", return_value={
            "score": 2, "criteria": [2], "feedback": "One omission", "suggestion": "Add detail",
        }) as grade:
            check_answer(job)
        self.assertEqual(grade.call_args.args[1], original.answer)
        page = self.client.get(reverse("lesson_practice", args=self.args))
        self.assertNotContains(page, "data-practice-pending")
        self.assertContains(page, "<dd>2/3</dd>", html=True)
        self.assertContains(page, "<dd>3/3</dd>", html=True)
        self.assertContains(page, "Revision recommended.")
        retry.refresh_from_db()
        self.assertEqual((retry.status, retry.score), (LessonAnswer.Status.CORRECT, 3))
        report = unit_mastery(self.student, self.lesson)
        self.assertEqual((report.first_points, report.best_points, report.submissions), (2, 3, 2))
        self.assertEqual(objective_mastery(self.section).objectives[0].earned_points, 2)
        self.assertEqual(LessonProgress.objects.get(pk=progress.pk).completed_at, progress.completed_at)

    def test_stale_worker_cannot_overwrite_recovery_or_reclaim_forever(self):
        original = self.answer(LessonAnswer.Status.GRADING)
        # A missing timestamp on an old interrupted job is also stale.
        second, kind = claim_job()
        self.assertEqual((second.pk, kind), (original.pk, "grading"))
        self.assertEqual(claim_job(), (None, None))
        with patch("courses.jobs.grade_open", return_value={"score": 3}):
            check_answer(original)
        self.assertIsNone(LessonAnswer.objects.get(pk=original.pk).score)
        self.make_stale(second)
        self.assertEqual(claim_job(), (None, None))
        with patch("courses.jobs.grade_open", return_value={"score": 3}):
            check_answer(second)
        original.refresh_from_db()
        self.assertEqual(original.status, LessonAnswer.Status.REVIEW)
        self.assertIsNone(original.score)

    def test_skip_unrelated_errors_and_other_revisions(self):
        archived = self.answer(LessonAnswer.Status.ERROR)
        self.question.prompt = "Another question."
        self.question.save()
        failed = self.answer(LessonAnswer.Status.ERROR)
        later = self.answer(LessonAnswer.Status.ERROR)
        self.assertTrue(later.can_retry)
        self.question.active = False
        self.question.save()
        self.answer(LessonAnswer.Status.ERROR)
        self.assertEqual(claim_job(), (None, None))
        self.question.active = True
        self.question.save()
        self.lesson.lesson_type = Lesson.Type.PRACTICE
        self.lesson.save(update_fields=["lesson_type"])
        self.assertTrue(self.answer(LessonAnswer.Status.ERROR).can_retry)
        self.assertEqual(claim_job(), (None, None))
        self.assertEqual(LessonAnswer.objects.filter(pk__in=[archived.pk, failed.pk], status="error").count(), 2)

    def test_no_recovery_status_or_feedback_before_full_first_pass(self):
        self.answer(LessonAnswer.Status.ERROR)
        LessonQuestion.objects.create(
            lesson=self.lesson, position=2, kind="short", prompt="Another question", accepted_answers="Private key",
        )
        for route in ("lesson_detail", "lesson_practice"):
            page = self.client.get(reverse(route, args=self.args))
            self.assertContains(page, "Answer submitted.")
            for hidden in ("data-practice-pending", "Rechecking", "First pass saved.", "retry automatically"):
                self.assertNotContains(page, hidden)
