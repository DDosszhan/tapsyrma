from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exams.models import Student

from .models import Course, Lesson, LessonProgress, LessonQuestion, Section


class V2LessonRenderingTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.teacher = users.create_superuser("teacher@example.invalid", "teacher@example.invalid", "password")
        student_user = users.create_user("learner@example.invalid", "learner@example.invalid", "password")
        self.student = Student.objects.create(
            user=student_user, name="Learner", grade=10, password_change_required=False,
        )
        self.course = Course.objects.create(
            title="AS Computer Science", subject="Computer Science", grade=10,
            published=True, created_by=self.teacher,
        )
        self.chapter = Section.objects.create(
            course=self.course, position=5, title="5. System Software", published=True,
        )
        self.client.force_login(student_user)

    def lesson_url(self, lesson):
        return reverse("lesson_detail", args=[self.course.pk, self.chapter.pk, lesson.pk])

    def question(self, lesson, *, position=1, question_id="q001"):
        return LessonQuestion.objects.create(
            lesson=lesson, position=position, question_id=question_id, kind=LessonQuestion.Kind.MCQ,
            prompt=f"Choose the correct statement for {question_id}.", points=1,
            option_a="Correct", option_b="Wrong one", option_c="Wrong two", option_d="Wrong three",
            correct_option=1,
        )

    def test_theory_blocks_escape_imported_text_and_complete_when_opened(self):
        lesson = Lesson.objects.create(
            section=self.chapter, title="Resource management", lesson_type=Lesson.Type.THEORY,
            estimated_minutes=10, content_blocks=[
                {"type": "heading", "text": "Why an OS?"},
                {"type": "paragraph", "text": "<script>alert('x')</script>"},
                {"type": "table", "headers": ["Task", "Manager"], "rows": [["Files", "OS"]]},
                {"type": "callout", "variant": "common_mistake", "text": "An OS is system software."},
            ],
        )
        response = self.client.get(self.lesson_url(lesson))
        self.assertContains(response, "Why an OS?")
        self.assertContains(response, "&lt;script&gt;alert", html=False)
        self.assertNotContains(response, "<script>alert('x')</script>", html=False)
        self.assertContains(response, "Common mistake")
        self.assertContains(response, "10 min")
        self.assertContains(response, "Finish Learn unit")
        self.assertIsNone(LessonProgress.objects.get(student=self.student, lesson=lesson).completed_at)
        self.assertEqual(self.client.get(reverse("complete_theory_unit", args=[
            self.course.pk, self.chapter.pk, lesson.pk,
        ])).status_code, 405)
        self.assertEqual(self.client.post(reverse("complete_theory_unit", args=[
            self.course.pk, self.chapter.pk, lesson.pk,
        ])).status_code, 302)
        self.assertIsNotNone(LessonProgress.objects.get(student=self.student, lesson=lesson).completed_at)

    def test_theory_quick_check_requires_correct_answer_and_renders_inline_once(self):
        lesson = Lesson.objects.create(
            section=self.chapter, title="Translator check", lesson_type=Lesson.Type.THEORY,
            content_blocks=[{"type": "quick_check", "question_id": "q001"}],
        )
        question = self.question(lesson)
        response = self.client.get(self.lesson_url(lesson))
        self.assertContains(response, question.prompt, count=1)
        self.assertContains(response, "Quick check")
        self.assertIsNone(LessonProgress.objects.get(student=self.student, lesson=lesson).completed_at)
        finish = reverse("complete_theory_unit", args=[self.course.pk, self.chapter.pk, lesson.pk])
        self.assertEqual(self.client.post(finish).status_code, 302)
        self.assertIsNone(LessonProgress.objects.get(student=self.student, lesson=lesson).completed_at)
        response = self.client.post(
            reverse("lesson_answer", args=[self.course.pk, self.chapter.pk, lesson.pk, question.pk]),
            {"answer": "1", "revision": question.revision, "previous_answer_id": "0"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(LessonProgress.objects.get(student=self.student, lesson=lesson).completed_at)
        self.assertEqual(self.client.post(finish).status_code, 302)
        self.assertIsNotNone(LessonProgress.objects.get(student=self.student, lesson=lesson).completed_at)

    def test_question_group_and_admin_preview_do_not_duplicate_questions(self):
        lesson = Lesson.objects.create(
            section=self.chapter, title="OS practice", lesson_type=Lesson.Type.PRACTICE,
            content_blocks=[
                {"type": "paragraph", "text": "Apply your understanding."},
                {"type": "question_group", "question_ids": ["q001"]},
            ],
        )
        first = self.question(lesson)
        second = self.question(lesson, position=2, question_id="q002")
        response = self.client.get(self.lesson_url(lesson))
        self.assertContains(response, first.prompt, count=1)
        self.assertContains(response, second.prompt, count=1)
        self.client.force_login(self.teacher)
        preview = self.client.get(reverse("admin:courses_lesson_preview", args=[lesson.pk]))
        self.assertContains(preview, "Apply your understanding.")
        self.assertContains(preview, first.prompt, count=1)
        self.assertContains(preview, second.prompt, count=1)
        self.assertNotContains(preview, "Submit answer")
