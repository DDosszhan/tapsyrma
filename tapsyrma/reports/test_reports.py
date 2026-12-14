from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from courses.models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section
from exams.models import Attempt, Exam, GradeAppeal, Invitation, Question, Student

from .models import QuestionReport


class QuestionReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.teacher = users.create_user("report-teacher", is_staff=True)
        cls.student = Student.objects.create(user=users.create_user("report-learner"), grade=10,
                                             name="Learner", password_change_required=False)
        cls.course = Course.objects.create(title="Course", grade=10, subject="Computer Science",
                                           created_by=cls.teacher, published=True)
        cls.chapter = Section.objects.create(course=cls.course, title="Chapter", published=True)
        topic = Section.objects.create(course=cls.course, title="Topic", parent=cls.chapter)
        lesson = Lesson.objects.create(section=topic, title="Lesson")
        cls.question = LessonQuestion.objects.create(lesson=lesson, prompt="What is an OS?", model_answer="PRIVATE")
        cls.lesson_url = reverse("report_question", args=["lesson", cls.question.pk])

    def setUp(self):
        self.client.force_login(self.student.user)

    def make_attempt(self):
        exam = Exam.objects.create(title="Assessment", subject=self.course.subject, grade=10, question_count=1,
                                   total_points=2, mode=Exam.Mode.FIXED, published=True,
                                   portable_data={"feedback_policy": "after_teacher_release"})
        end = timezone.now() + timedelta(minutes=35)
        invitation = Invitation.objects.create(student=self.student, exam=exam, code_hash="report-fixture",
                                               expires_at=end, created_by=self.teacher)
        question = Question.objects.create(exam=exam, invitation=invitation, slot=1, kind="open",
                                           points=2, stem="Explain.", model_answer="PRIVATE")
        attempt = Attempt.objects.create(invitation=invitation, question_ids=[question.pk],
                                         answers={str(question.pk): "Work in progress"}, deadline_at=end)
        return attempt, reverse("report_question", args=["exam", question.pk])

    def test_lesson_and_review_share_one_report_per_category_and_revision(self):
        data = {"category": "wording", "comment": "Typo", "revision": self.question.revision}
        for _ in range(2):
            self.assertEqual(self.client.post(self.lesson_url, data).json(), {"ok": True})
        self.assertEqual(self.client.post(self.lesson_url, {**data, "comment": "new"}).status_code, 409)
        report = QuestionReport.objects.get()
        self.assertEqual((report.student, report.lesson_question, report.comment), (self.student, self.question, "Typo"))
        self.assertFalse(report.resolved)
        self.assertFalse(LessonAnswer.objects.exists())
        self.assertFalse(LessonProgress.objects.exists())
        self.question.prompt = "A corrected version."
        self.question.save(update_fields=["prompt"])
        self.assertEqual(self.client.post(self.lesson_url, data).status_code, 404)
        data["revision"] = self.question.revision
        self.assertEqual(self.client.post(self.lesson_url, data).status_code, 200)
        self.assertEqual(QuestionReport.objects.count(), 2)

    def test_access_validation_csrf_and_rate_limit(self):
        data = {"category": "other"}
        self.assertEqual(Client().post(self.lesson_url, data).status_code, 401)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.student.user)
        self.assertEqual(protected.post(self.lesson_url, data).status_code, 403)
        self.assertEqual(self.client.get(self.lesson_url).status_code, 405)
        for invalid in ({"category": "invalid"}, {**data, "comment": "a" * 1001}, {**data, "comment": "\x00"}):
            self.assertEqual(self.client.post(self.lesson_url, invalid).status_code, 400)
        for obj, field, value in ((self.course, "grade", 9), (self.course, "published", False),
                                  (self.chapter, "published", False), (self.question, "active", False)):
            with self.subTest(field=field, model=obj._meta.label):
                original = getattr(obj, field)
                setattr(obj, field, value)
                obj.save(update_fields=[field])
                self.assertEqual(self.client.post(self.lesson_url, data).status_code, 404)
                setattr(obj, field, original)
                obj.save(update_fields=[field])
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.post(self.lesson_url, data).status_code, 403)
        self.assertFalse(QuestionReport.objects.exists())
        self.client.force_login(self.student.user)
        with patch("tapsyrma.reports.views.REPORTS_PER_MINUTE", 1):
            self.assertEqual(self.client.post(self.lesson_url, data).status_code, 200)
            self.assertEqual(self.client.post(self.lesson_url, data).status_code, 200)
            self.assertEqual(self.client.post(self.lesson_url, {"category": "grading"}).status_code, 429)

    def test_exam_only_own_snapshot_without_changing_attempt(self):
        attempt, url = self.make_attempt()
        data = {"category": "display", "attempt_id": attempt.pk}
        self.assertEqual(self.client.post(url, {"category": "display"}).status_code, 404)
        other = Student.objects.create(user=get_user_model().objects.create_user("report-other"),
                                       name="Other learner", grade=10, password_change_required=False)
        self.client.force_login(other.user)
        self.assertEqual(self.client.post(url, data).status_code, 404)
        self.client.force_login(self.student.user)
        template = Question.objects.create(exam=attempt.invitation.exam, slot=1, stem="Private template", points=2)
        template_url = reverse("report_question", args=["exam", template.pk])
        self.assertEqual(self.client.post(template_url, data).status_code, 404)
        self.assertEqual(self.client.post(url, data).json(), {"ok": True})
        self.assertEqual(QuestionReport.objects.get().exam_question_id, attempt.question_ids[0])
        stored = Attempt.objects.get()
        self.assertEqual((stored.answers, stored.status, stored.deadline_at),
                         (attempt.answers, Attempt.Status.ACTIVE, attempt.deadline_at))
        self.assertFalse(GradeAppeal.objects.exists())

    def test_exam_results_only_when_questions_are_visible(self):
        attempt, url = self.make_attempt()
        data = {"category": "grading", "attempt_id": attempt.pk}
        Attempt.objects.update(deadline_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.post(url, data).status_code, 404)
        Attempt.objects.update(status=Attempt.Status.DONE)
        self.assertEqual(self.client.post(url, data).status_code, 404)
        Exam.objects.update(answers_released=True, published=False)
        Attempt.objects.update(status=Attempt.Status.PENDING)
        self.assertEqual(self.client.post(url, data).status_code, 404)
        Attempt.objects.update(status=Attempt.Status.DONE)
        self.assertEqual(self.client.post(url, data).json(), {"ok": True})

    def test_staff_permissions_and_resolution_preserve_original_comment(self):
        comment = "<b>unclear</b>"
        self.client.post(self.lesson_url, {"category": "wording", "comment": comment})
        report = QuestionReport.objects.get()
        url = reverse("admin:reports_questionreport_change", args=[report.pk])
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(url).status_code, 403)
        permissions = Permission.objects.filter(content_type__app_label="reports")
        self.teacher.user_permissions.add(permissions.get(codename="view_questionreport"))
        page = self.client.get(url)
        self.assertContains(page, "&lt;b&gt;unclear&lt;/b&gt;")
        self.assertContains(page, self.question.prompt)
        self.assertNotContains(page, "PRIVATE")
        self.assertEqual(self.client.post(url, {"resolved": "on"}).status_code, 403)
        self.teacher.user_permissions.add(permissions.get(codename="change_questionreport"))
        response = self.client.post(url, {"resolved": "on", "comment": "changed"})
        self.assertEqual(response.status_code, 302)
        report.refresh_from_db()
        self.assertTrue(report.resolved)
        self.assertEqual(report.comment, comment)
