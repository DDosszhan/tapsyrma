"""The legacy routes must respect the chapter's separate attempt and release rules."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student
from .jobs import sync_lesson_completion
from .models import (
    Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, ProcessorAttempt, ProcessorChapter, Section,
)
from .processor.importer import install


class ProcessorIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = get_user_model().objects.create_user
        cls.teacher = user("owner", is_staff=True)
        cls.student = Student.objects.create(user=user("one"), name="One", grade=10, password_change_required=False)
        cls.other = Student.objects.create(user=user("two"), name="Two", grade=10, password_change_required=False)
        cls.course = Course.objects.create(title="AS 9618", grade=10, subject="Computer Science",
                                           published=True, created_by=cls.teacher)
        cls.section = Section.objects.create(course=cls.course, position=4, title="Processor Fundamentals")
        cls.lesson = Lesson.objects.create(section=cls.section, title="CPU", unit_id="9618-4-u01",
                                            lesson_type=Lesson.Type.THEORY)
        # Simulate a stale question that predates the guarded chapter index.
        cls.stale = LessonQuestion.objects.create(lesson=cls.lesson, prompt="Old question", correct_option=1)
        cls.chapter = ProcessorChapter.objects.create(
            section=cls.section, revision=10, sha256="a" * 64, payload={"keys": "Private cue"},
        )
        cls.other_section = Section.objects.create(course=cls.course, position=5, title="Software", published=True)
        cls.legacy = Lesson.objects.create(section=cls.other_section, title="Files", lesson_type=Lesson.Type.THEORY)
        cls.path = [cls.course.pk, cls.section.pk, cls.lesson.pk]

    def publish(self):
        Section.objects.filter(pk=self.section.pk).update(published=True)

    def test_legacy_model_and_worker_cannot_reset_a_class_or_move_index_items(self):
        when = timezone.now()
        for student in (self.student, self.other):
            LessonProgress.objects.create(student=student, lesson=self.lesson, completed_at=when)
        valid = dict(position=2, prompt="Legacy item", kind="short", accepted_answers="example")
        question = LessonQuestion(lesson=self.lesson, **valid)
        with self.assertRaises(ValidationError):
            question.full_clean()
        with self.assertRaises(ValidationError):
            question.save()
        other = LessonQuestion.objects.create(lesson=self.legacy, **valid)
        other.lesson = self.lesson
        with self.assertRaises(ValidationError):
            other.save()
        self.stale.lesson = self.legacy
        with self.assertRaises(ValidationError):
            self.stale.save()
        with self.assertRaises(ValidationError):
            self.stale.delete()
        self.legacy.section = self.section
        with self.assertRaises(ValidationError):
            self.legacy.save()
        self.lesson.section = self.other_section
        with self.assertRaises(ValidationError):
            self.lesson.save()
        self.lesson.refresh_from_db()
        with self.assertRaises(ValidationError):
            self.lesson.delete()
        with self.assertRaises(ValidationError):
            Lesson.objects.create(section=self.section, position=2, title="Unrelated")
        self.section.position = 6
        with self.assertRaises(ValidationError):
            self.section.save()
        for student in (self.student, self.other):
            sync_lesson_completion(student.pk, self.lesson.pk)
        self.assertEqual(LessonProgress.objects.filter(lesson=self.lesson, completed_at=when).count(), 2)
        self.assertEqual(LessonQuestion.objects.get(pk=other.pk).lesson_id, self.legacy.pk)

    def test_importer_can_replace_only_an_unused_draft(self):
        course = Course.objects.create(title="Draft 9618", grade=10, subject="Computer Science",
                                       created_by=self.teacher)

        def stage(version, apply):
            payload = {"meta": {"chapter_title": "CPU", "revision": version}, "units": [
                {"position": 1, "meta": {"id": "9618-4-u01", "title": f"Unit v{version}", "type": "learn",
                                         "objective_ids": [], "prerequisites": []}},
            ]}
            return install(course.pk, b"synthetic", payload, apply=apply)[0]

        initial = stage(1, True)
        lesson = initial.section.lessons.get()
        stage(2, False)
        initial.refresh_from_db()
        lesson.refresh_from_db()
        self.assertTrue(initial.active)
        self.assertEqual(lesson.title, "Unit v1")
        updated = stage(2, True)
        initial.refresh_from_db()
        lesson.refresh_from_db()
        self.assertFalse(initial.active)
        self.assertTrue(updated.active)
        self.assertEqual(lesson.title, "Unit v2")
        LessonProgress.objects.create(lesson=lesson, student=self.student)
        with self.assertRaises(CommandError):
            stage(3, True)
        updated.refresh_from_db()
        self.assertTrue(updated.active)

    def test_old_admin_preserves_chapter_preview_and_publication_only(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin@example.invalid"))
        section = reverse("admin:courses_section_change", args=[self.section.pk])
        lesson = reverse("admin:courses_lesson_change", args=[self.lesson.pk])
        self.assertNotContains(self.client.get(section), 'name="lessons-TOTAL_FORMS"')
        response = self.client.post(section, {"published": "on", "position": 6, "title": "Changed"})
        self.assertEqual(response.status_code, 302)
        self.section.refresh_from_db()
        self.assertTrue(self.section.published)
        self.assertEqual(self.section.position, 4)
        self.assertEqual(self.section.title, "Processor Fundamentals")
        page = self.client.get(lesson)
        self.assertContains(page, reverse("admin:courses_lesson_preview", args=[self.lesson.pk]))
        self.assertNotContains(page, 'name="questions-TOTAL_FORMS"')
        self.assertEqual(self.client.post(lesson, {"title": "Changed"}).status_code, 403)
        delete = reverse("admin:courses_lesson_delete", args=[self.lesson.pk])
        self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
        bulk = reverse("admin:courses_lesson_changelist")
        self.assertEqual(self.client.post(bulk, {"action": "delete_selected", "post": "yes",
                                                 "_selected_action": self.lesson.pk}).status_code, 403)
        course = self.client.get(reverse("admin:courses_course_change", args=[self.course.pk]))
        self.assertEqual([form.instance.pk for form in course.context["inline_admin_formsets"][0].formset.initial_forms],
                         [self.other_section.pk])
        add = reverse("admin:courses_lessonquestion_add")
        data = {"lesson": self.lesson.pk, "position": 2, "active": "on", "kind": "short",
                "prompt": "Unsafe here", "points": 1, "accepted_answers": "example"}
        invalid = self.client.post(add, data)
        self.assertIn("lesson", invalid.context["adminform"].form.errors)
        self.assertFalse(LessonQuestion.objects.filter(lesson=self.lesson, position=2).exists())
        # The same teacher can still create questions in an ordinary lesson.
        data["lesson"] = self.legacy.pk
        self.assertEqual(self.client.post(add, data).status_code, 302)
        self.assertTrue(LessonQuestion.objects.filter(lesson=self.legacy, position=2).exists())

    def test_course_and_lesson_navigation_checks_scope_before_redirect(self):
        self.client.force_login(self.student.user)
        chapter = reverse("section_detail", args=self.path[:2])
        lesson = reverse("lesson_detail", args=self.path)
        self.assertEqual(self.client.get(chapter).status_code, 404)
        self.assertEqual(self.client.get(lesson).status_code, 404)
        self.publish()
        self.assertRedirects(self.client.get(chapter), reverse("processor_overview", args=[self.chapter.pk]),
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get(lesson), reverse("processor_unit", args=[self.chapter.pk, 1]),
                             fetch_redirect_response=False)
        mixed = reverse("lesson_detail", args=[self.course.pk, self.section.pk, self.legacy.pk])
        self.assertEqual(self.client.get(mixed).status_code, 404)
        self.assertFalse(LessonProgress.objects.exists())
        Student.objects.filter(pk=self.student.pk).update(grade=9)
        self.assertEqual(self.client.get(chapter).status_code, 404)

    def test_legacy_post_and_fragment_endpoints_cannot_complete_an_index_lesson(self):
        self.publish()
        self.client.force_login(self.student.user)
        self.assertEqual(self.client.post(reverse("complete_theory_unit", args=self.path)).status_code, 404)
        self.assertEqual(self.client.get(reverse("lesson_practice", args=self.path)).status_code, 404)
        question = self.stale
        self.assertEqual(self.client.post(reverse("lesson_answer", args=[*self.path, question.pk]),
                                          {"answer": "1"}).status_code, 404)
        self.assertEqual(self.client.post(reverse("lesson_explain", args=[*self.path, question.pk, 1])).status_code, 404)
        self.assertFalse(LessonAnswer.objects.exists())
        self.assertFalse(LessonProgress.objects.exists())
        legacy = [self.course.pk, self.other_section.pk, self.legacy.pk]
        self.assertEqual(self.client.post(reverse("complete_theory_unit", args=legacy)).status_code, 302)
        self.assertTrue(LessonProgress.objects.filter(lesson=self.legacy, completed_at__isnull=False).exists())

    def test_preview_redirects_require_admin_permissions_and_course_ownership(self):
        routes = {
            reverse("admin:courses_section_preview", args=[self.section.pk]):
                reverse("processor_teacher", args=[self.chapter.pk]),
            reverse("admin:courses_lesson_preview", args=[self.lesson.pk]):
                reverse("processor_preview", args=[self.chapter.pk, 1]),
            reverse("admin:courses_section_mastery", args=[self.section.pk]):
                reverse("processor_insights", args=[self.chapter.pk]),
        }
        staff = get_user_model().objects.create_user("other-teacher", is_staff=True)
        permissions = Permission.objects.filter(content_type__app_label="courses",
                                                 codename__in=["view_section", "view_lesson", "view_lessonanswer"])
        self.client.force_login(self.teacher)
        for path in routes:
            self.assertEqual(self.client.get(path).status_code, 403)
        for user in (self.teacher, staff):
            user.user_permissions.add(*permissions)
            self.client.force_login(user)
            for path, target in routes.items():
                if user == staff:
                    self.assertEqual(self.client.get(path).status_code, 403)
                else:
                    self.assertRedirects(self.client.get(path), target, fetch_redirect_response=False)

    def test_my_work_only_links_to_active_published_chapters_with_own_submissions(self):
        self.client.force_login(self.student.user)
        history = reverse("history")
        url = reverse("processor_overview", args=[self.chapter.pk])
        values = dict(chapter=self.chapter, position=39, form="A", marks={"secret-id": {"score": 1}},
                      automatic_marks={}, points=1, responses={"secret-id": "Private answer"})
        ProcessorAttempt.objects.create(student=self.other, **values)
        self.publish()
        self.assertNotContains(self.client.get(history), url)
        ProcessorAttempt.objects.create(student=self.student, **values)
        ProcessorAttempt.objects.create(student=self.student, **{**values, "form": "B"})
        page = self.client.get(history)
        self.assertContains(page, url, count=1)
        self.assertContains(page, self.section.title, count=1)
        for text in ("Retake B", "Assessment A", "secret-id", "Private answer", "Private cue", "points"):
            self.assertNotContains(page, text)
        self.assertIn("no-store", page["Cache-Control"])
        for model, instance, field in ((Course, self.course, "published"), (Section, self.section, "published"),
                                       (ProcessorChapter, self.chapter, "active")):
            model.objects.filter(pk=instance.pk).update(**{field: False})
            self.assertNotContains(self.client.get(history), url)
            model.objects.filter(pk=instance.pk).update(**{field: True})
        Student.objects.filter(pk=self.student.pk).update(grade=9)
        self.assertNotContains(self.client.get(history), url)
