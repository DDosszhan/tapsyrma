from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section


class ChapterAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser("admin@example.invalid")
        cls.staff = users.create_user("staff@example.invalid", is_staff=True)
        cls.course = Course.objects.create(title="Computing", subject="Computing", grade=9,
                                           published=True, created_by=cls.admin)
        cls.chapter = Section.objects.create(course=cls.course, title="Draft chapter")
        cls.topic = Section.objects.create(course=cls.course, parent=cls.chapter, title="Logic topic")
        cls.lesson = Lesson.objects.create(section=cls.topic, title="The CPU",
                                           content="## Inside the CPU\n\n[diagram:cpu-units]")
        cls.question = LessonQuestion.objects.create(
            lesson=cls.lesson, prompt="Which unit performs arithmetic?",
            option_a="ALU", option_b="CU", option_c="RAM", option_d="ROM", correct_option=1,
        )
        LessonQuestion.objects.create(lesson=cls.lesson, position=2, active=False, prompt="Hidden question")

    def test_admin_preview_navigates_hierarchy_and_renders_read_only_lesson(self):
        self.client.force_login(self.admin)
        chapter_preview = reverse("admin:courses_section_preview", args=[self.chapter.pk])
        topic_preview = reverse("admin:courses_section_preview", args=[self.topic.pk])
        lesson_preview = reverse("admin:courses_lesson_preview", args=[self.lesson.pk])
        self.assertContains(self.client.get(reverse("admin:courses_section_change", args=[self.chapter.pk])),
                            chapter_preview)
        self.assertContains(self.client.get(reverse("admin:courses_lesson_change", args=[self.lesson.pk])),
                            lesson_preview)
        self.assertContains(self.client.get(chapter_preview), topic_preview)
        self.assertContains(self.client.get(topic_preview), lesson_preview)
        response = self.client.get(lesson_preview)
        self.assertContains(response, "<h3>Inside the CPU</h3>", html=True)
        self.assertContains(response, "cpu-units.svg")
        self.assertContains(response, "Which unit performs arithmetic?")
        self.assertContains(response, "<li>ALU</li>", html=True)
        self.assertNotContains(response, "Hidden question")
        self.assertNotContains(response, reverse("lesson_answer", args=[
            self.course.pk, self.topic.pk, self.lesson.pk, self.question.pk,
        ]))
        self.assertEqual(self.client.post(lesson_preview).status_code, 405)
        self.assertFalse(LessonProgress.objects.exists())
        self.assertFalse(LessonAnswer.objects.exists())

    def test_preview_requires_model_permission(self):
        chapter_preview = reverse("admin:courses_section_preview", args=[self.chapter.pk])
        lesson_preview = reverse("admin:courses_lesson_preview", args=[self.lesson.pk])
        self.assertEqual(self.client.get(lesson_preview).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(chapter_preview).status_code, 403)
        self.assertEqual(self.client.get(lesson_preview).status_code, 403)

        self.staff.user_permissions.add(Permission.objects.get(
            content_type__app_label="courses", codename="view_section",
        ))
        topic_preview = reverse("admin:courses_section_preview", args=[self.topic.pk])
        self.assertNotContains(self.client.get(topic_preview), lesson_preview)
        self.assertEqual(self.client.get(lesson_preview).status_code, 403)
        self.staff.user_permissions.add(Permission.objects.get(
            content_type__app_label="courses", codename="view_lesson",
        ))
        self.assertContains(self.client.get(topic_preview), lesson_preview)
        self.assertNotContains(self.client.get(lesson_preview), self.question.prompt)
        self.staff.user_permissions.add(Permission.objects.get(
            content_type__app_label="courses", codename="view_lessonquestion",
        ))
        self.assertContains(self.client.get(lesson_preview), self.question.prompt)

    def test_editing_chapter_switches_inherited_publication_status(self):
        self.client.force_login(self.admin)
        chapter_change = reverse("admin:courses_section_change", args=[self.chapter.pk])
        topic_preview = reverse("admin:courses_section_preview", args=[self.topic.pk])
        fields = {"course": self.course.pk, "position": self.chapter.position, "title": self.chapter.title,
                  "lessons-TOTAL_FORMS": 0, "lessons-INITIAL_FORMS": 0}
        self.assertContains(self.client.get(topic_preview), "Preview · Draft")
        self.assertEqual(self.client.post(chapter_change, {**fields, "published": "on"}).status_code, 302)
        self.assertContains(self.client.get(topic_preview), "Preview · Published")
        self.assertEqual(self.client.post(chapter_change, fields).status_code, 302)
        self.assertContains(self.client.get(topic_preview), "Preview · Draft")
