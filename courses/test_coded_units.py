"""Navigation, inline questions and safe teacher previews in chapters with short unit codes."""

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from exams.models import Student

from .lesson_layout import chapter_navigation
from .models import Course, Lesson, LessonProgress, LessonQuestion, Section


class CodedUnitTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.teacher = users.create_superuser(username="preview", email="preview@example.invalid", password=None)
        cls.student = Student.objects.create(
            user=users.create_user("learner"), name="Learner", grade=9, password_change_required=False,
        )
        cls.course = Course.objects.create(
            title="IGCSE", subject="Computing", grade=9, created_by=cls.teacher, published=True,
        )
        cls.chapter = Section.objects.create(course=cls.course, title="Software", position=4)
        cls.lesson = Lesson.objects.create(
            section=cls.chapter, title="Tools", lesson_type="theory", position=1, unit_id="L01",
            content_blocks=[
                {"type": "heading", "text": "Tools (IDEs)", "level": 1},
                {"type": "heading", "text": "Learning objectives", "level": 2},
                {"type": "paragraph", "text": "Use *a tool* and **escape** `<script>`.", "portable": True},
                {"type": "question_group", "question_ids": ["Q1"], "hide_title": True},
                {"type": "heading", "text": "1. Common misconceptions", "level": 2},
                {"type": "paragraph", "text": "Second section."},
                {"type": "question_group", "question_ids": ["Q2"], "hide_title": True},
            ],
        )
        for n in (1, 2):
            LessonQuestion.objects.create(
                lesson=cls.lesson, question_id=f"Q{n}", position=n, kind="short",
                prompt=f"Inline prompt {n}", accepted_answers="private-key",
                metadata={"portable_question": {"id": f"Q{n}"}, "teacher_only": "private-guidance"},
            )
        cls.practice = Lesson.objects.create(
            section=cls.chapter, title="Tools practice", lesson_type="practice", position=2, unit_id="P01",
        )
        cls.mastery = Lesson.objects.create(
            section=cls.chapter, title="Topic mastery", lesson_type="mastery", position=3, unit_id="M01",
        )

    def test_inline_checks_in_draft_preview_and_student_page(self):
        args = [self.course.pk, self.chapter.pk, self.lesson.pk]
        url = reverse("lesson_detail", args=args)
        self.client.force_login(self.student.user)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.teacher)
        preview = self.client.get(reverse("admin:courses_lesson_preview", args=[self.lesson.pk]))
        self.assertNotContains(preview, "Submit answer")
        self.assertContains(preview, reverse("admin:courses_lesson_preview", args=[self.practice.pk]))
        self.assertFalse(LessonProgress.objects.exists())
        self.chapter.published = True
        self.chapter.save(update_fields=["published"])
        self.client.force_login(self.student.user)
        page = self.client.get(url)
        self.assertContains(page, "Submit answer", count=2)
        self.assertContains(self.client.get(reverse("course_detail", args=[self.course.pk])), "Unit L01")
        for response in (page, preview):
            self.assertContains(response, "<h1>Tools (IDEs)</h1>", html=True)
            self.assertContains(response, "Tools (IDEs)", count=1)
            self.assertContains(response, "Unit L01")
            self.assertContains(response, "Unit P01")
            self.assertContains(response, 'id="unit-progress"', count=1)
            self.assertContains(response, 'class="unit-note note-mistakes"')
            self.assertContains(response, "<em>a tool</em>")
            self.assertContains(response, "<code>&lt;script&gt;</code>")
            self.assertNotContains(response, "private-")
            for n in (1, 2):
                self.assertContains(response, f"Inline prompt {n}", count=1)
            self.assertLess(response.content.index(b"Inline prompt 1"), response.content.index(b"Second section."))
            self.assertLess(response.content.index(b"Second section."), response.content.index(b"Inline prompt 2"))

    def test_locked_row_lists_missing_units_without_linking_to_mastery(self):
        rows = [self.lesson, self.practice, self.mastery]
        self.mastery.missing_prerequisites = ["L01", "P01"]
        for preview in (False, True):
            context = chapter_navigation(self.chapter, rows, preview=preview)
            html = render_to_string("courses/unit/rows.html", {**context, "lessons": rows, "preview": preview})
            self.assertInHTML('<span class="row-index">M01</span>', html)
            if preview:
                self.assertIn(self.mastery.unit_url, html)
                self.assertNotIn("Locked", html)
            else:
                self.assertNotIn(self.mastery.unit_url, html)
                self.assertIn("Complete L01, P01 first", html)
                self.assertIn("Locked", html)
