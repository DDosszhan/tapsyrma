from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student

from .jobs import check_answer
from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section


class TeacherGradingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.teacher = users.create_superuser("teacher@example.invalid", "teacher@example.invalid")
        student_user = users.create_user("student@example.invalid")
        cls.student = Student.objects.create(user=student_user, name="Demo student", grade=9)
        course = Course.objects.create(
            title="Computing", subject="Computer Science", grade=9, created_by=cls.teacher,
        )
        section = Section.objects.create(course=course, title="Logic")
        cls.lesson = Lesson.objects.create(section=section, title="Logic gates")
        cls.question = LessonQuestion.objects.create(
            lesson=cls.lesson,
            kind=LessonQuestion.Kind.OPEN,
            prompt="Explain how an AND gate works.",
            points=3,
            model_answer="The output is high only when both inputs are high.",
            grading_criterion="1: Identify the relevant inputs\n2: Explain when the output is high",
        )
        cls.answer = LessonAnswer.objects.create(
            question=cls.question,
            question_revision=cls.question.revision,
            student=cls.student,
            answer="The input values determine the output.",
            status=LessonAnswer.Status.INCORRECT,
            score=1,
            criteria_scores=[1, 0],
            explanation_status=LessonAnswer.ExplanationStatus.READY,
            explanation="Feedback from the original grade.",
            explanation_started_at=timezone.now(),
        )

    def apply_action(self, action):
        self.client.force_login(self.teacher)
        response = self.client.post(
            reverse("admin:courses_lessonanswer_changelist"),
            {"action": action, "_selected_action": [self.answer.pk]},
        )
        self.assertEqual(response.status_code, 302)
        self.answer.refresh_from_db()

    def test_teacher_override_updates_rubric_explanation_and_completion(self):
        self.apply_action("mark_correct")
        self.assertEqual(self.answer.status, LessonAnswer.Status.CORRECT)
        self.assertEqual((self.answer.score, self.answer.criteria_scores), (3, [1, 2]))
        self.assertEqual(self.answer.review_reason, LessonAnswer.TEACHER_REVIEWED)
        self.assertIsNotNone(self.answer.checked_at)
        self.assertEqual(self.answer.explanation, "")
        self.assertEqual(self.answer.explanation_status, LessonAnswer.ExplanationStatus.NONE)
        self.assertIsNone(self.answer.explanation_started_at)
        progress = LessonProgress.objects.get(student=self.student, lesson=self.lesson)
        self.assertIsNotNone(progress.completed_at)

        self.apply_action("mark_incorrect")
        self.assertEqual(self.answer.status, LessonAnswer.Status.INCORRECT)
        self.assertEqual((self.answer.score, self.answer.criteria_scores), (0, [0, 0]))
        progress.refresh_from_db()
        self.assertIsNone(progress.completed_at)

    def test_teacher_actions_preserve_answers_to_previous_question_revision(self):
        self.question.prompt = "Explain how an OR gate works."
        self.question.save()

        for action in ("mark_correct", "mark_incorrect"):
            self.apply_action(action)
            self.assertLess(self.answer.question_revision, self.question.revision)
            self.assertEqual((self.answer.score, self.answer.criteria_scores), (1, [1, 0]))

    @patch("exams.ai.structured_response")
    def test_portable_lesson_grading_and_teacher_override_respect_caps(self, response):
        question = LessonQuestion(
            lesson=self.lesson, position=2, kind=LessonQuestion.Kind.OPEN,
            prompt="Give valid points about both responsibilities.", points=2,
            model_answer="Private example.", grading_criterion="1: Private A\n1: Private B\n1: Private C",
            interaction={
                "grading_rule": "At most two marks across these two categories.",
                "marking_model": {"type": "category_caps", "overall_cap": 2, "groups": [
                    {"id": "first", "criterion_indexes": [0, 1], "cap": 2},
                    {"id": "second", "criterion_indexes": [2], "cap": 1},
                ]},
            },
        )
        question.full_clean()
        question.save()
        self.answer = LessonAnswer.objects.create(
            student=self.student, question=question, question_revision=question.revision,
            answer="An active process, a system task, and a memory entry.",
            status=LessonAnswer.Status.GRADING,
        )
        response.return_value = {"needs_review": False, "route": "", "criteria": [
            {"score": 1, "evidence": "active process"}, {"score": 1, "evidence": "system task"},
            {"score": 1, "evidence": "memory entry"},
        ]}
        check_answer(self.answer)
        self.answer.refresh_from_db()
        self.assertEqual((self.answer.score, self.answer.criteria_scores), (2, [1, 1, 0]))
        self.assertEqual(question.student_marking_rows(), [{"criterion": "Marks awarded", "points": 2}])
        self.apply_action("mark_incorrect")
        self.apply_action("mark_correct")
        self.assertEqual((self.answer.score, self.answer.criteria_scores), (2, []))

    def test_grading_actions_require_change_permission(self):
        staff = get_user_model().objects.create_user("staff@example.invalid", is_staff=True)
        permissions = Permission.objects.filter(content_type__app_label="courses",
                                                content_type__model="lessonanswer")
        staff.user_permissions.add(permissions.get(codename="view_lessonanswer"))
        self.client.force_login(staff)
        url = reverse("admin:courses_lessonanswer_changelist")

        response = self.client.get(url)
        self.assertContains(response, "Demo student")
        self.assertIsNone(response.context["action_form"])

        staff.user_permissions.add(permissions.get(codename="change_lessonanswer"))
        response = self.client.get(url)
        choices = dict(response.context["action_form"].fields["action"].choices)
        self.assertTrue({"mark_correct", "mark_incorrect", "retry_failed"} <= choices.keys())
