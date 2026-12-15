"""Integration with a privately supplied final08 package. Do not put fixtures in source control."""
import os
from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from exams.models import Exam, Student
from .igcse_software import ORDER
from .models import Course, LessonAnswer, LessonProgress, LessonQuestion, Section


ARCHIVE = os.environ.get("TAPSYRMA_IGCSE_CHAPTER_FIXTURE")


@skipUnless(ARCHIVE, "Supply the private IGCSE Chapter 4 archive")
class SoftwareDraftTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher = get_user_model().objects.create_superuser("software-teacher", password=None)
        cls.student = Student.objects.create(user=get_user_model().objects.create_user("software-learner"),
                                             grade=9, name="Learner", password_change_required=False)
        cls.course = Course.objects.create(title="IGCSE", subject="Computer Science", grade=9,
                                           created_by=cls.teacher, published=True)
        cls.old = Section.objects.create(course=cls.course, position=3, title="Hardware", published=True)
        cls.previous = LessonProgress.objects.create(
            lesson=cls.old.lessons.create(title="Hardware lesson", position=1), student=cls.student,
        )

    def install(self, *, apply=True):
        output = StringIO()
        call_command("import_igcse_software", course_id=self.course.pk, archive=ARCHIVE, apply=apply, stdout=output)
        return output.getvalue()

    def test_read_only_then_idempotent_draft_and_protection_of_prior_work(self):
        self.assertIn("Dry run passed", self.install(apply=False))
        self.assertEqual(Section.objects.count(), 1)
        self.assertFalse(Exam.objects.exists())
        self.assertIn("Imported as draft", self.install())
        chapter = self.course.sections.get(position=4)
        self.assertFalse(chapter.published)
        self.assertFalse(chapter.assessment.published)
        self.assertFalse(chapter.assessment.answers_released)
        self.assertEqual(chapter.assessment.duration_minutes, 50)
        self.assertEqual(list(chapter.lessons.values_list("unit_id", flat=True)), ORDER[:-1])
        questions = LessonQuestion.objects.filter(lesson__section=chapter)
        self.assertEqual((questions.count(), sum(q.points for q in questions)), (159, 319))
        self.assertEqual((chapter.assessment.questions.count(), chapter.assessment.total_points), (19, 35))
        self.assertFalse(questions.filter(question_id="IG0478-C04-M01-Q09").exists())
        self.assertTrue(questions.filter(question_id="IG0478-C04-M01-Q12").exists())
        metadata = chapter.portable_source.metadata
        self.assertEqual(len(metadata["objectives"]), 41)
        self.assertEqual(len(metadata["simulation_specs"]), 4)
        self.assertEqual(len(metadata["grading_acceptance_tests"]), 104)
        self.assertEqual(metadata["validation_report"]["local_checks"]["verified"], 56)
        self.assertIn("Already imported as draft", self.install())
        self.assertEqual(LessonProgress.objects.get(), self.previous)
        self.assertEqual(Exam.objects.count(), 1)
        chapter.lessons.filter(unit_id="P01").update(title="Teacher edit")
        with self.assertRaisesMessage(CommandError, "differs"):
            self.install()
        self.assertEqual(chapter.lessons.get(unit_id="P01").title, "Teacher edit")

    def test_rollback_and_rejection_of_wrong_course(self):
        with patch.object(LessonQuestion, "save", side_effect=ValueError("test interrupted write")):
            with self.assertRaisesMessage(ValueError, "interrupted"):
                self.install()
        self.assertEqual(Section.objects.count(), 1)
        self.assertFalse(Exam.objects.exists())
        Course.objects.filter(pk=self.course.pk).update(grade=10)
        with self.assertRaisesMessage(CommandError, "Grade 9"):
            self.install()
        self.assertEqual(Section.objects.count(), 1)

    def test_draft_visibility_teacher_preview_and_student_projection(self):
        self.install()
        chapter = self.course.sections.get(position=4)
        ids = [self.course.pk, chapter.pk]
        source_url = reverse("admin:courses_section_sources", args=[chapter.pk])
        self.client.force_login(self.student.user)
        self.assertEqual(self.client.get(reverse("section_detail", args=ids)).status_code, 404)
        self.assertEqual(self.client.get(reverse("chapter_assessment", args=ids)).status_code, 404)
        self.assertEqual(self.client.get(source_url).status_code, 302)
        first = chapter.lessons.first()
        self.assertEqual(self.client.get(reverse("lesson_detail", args=ids + [first.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("course_lesson_diagram", args=[first.pk, "software-map"])).status_code, 404)
        self.client.force_login(self.teacher)
        self.assertContains(self.client.get(source_url), ">Mark scheme</a>", count=87)
        self.assertContains(self.client.get(reverse("admin:courses_section_preview", args=[chapter.pk])),
                            "data-map-unit=", count=18)
        self.assertNotContains(self.client.get(reverse("admin:exams_exam_changelist")), chapter.assessment.title)
        diagrams = 0
        for lesson in chapter.lessons.all():
            view = self.client.get(reverse("admin:courses_lesson_preview", args=[lesson.pk]))
            self.assertContains(view, 'class="unit-question-link"', count=lesson.questions.count())
            self.assertNotContains(view, "{{check:")
            self.assertNotContains(view, "{{simulation:")
            for block in lesson.content_blocks:
                if block["type"] == "diagram":
                    url = reverse("course_lesson_diagram", args=[lesson.pk, block["asset"]])
                    self.assertContains(view, url)
                    self.assertEqual(self.client.get(url).content, block["svg"].encode())
                    diagrams += 1
        self.assertEqual(diagrams, 29)
        self.assertEqual(LessonProgress.objects.count(), 1)

        # Only the disposable test DB exposes this chapter to a synthetic student.
        chapter.published = True
        chapter.save(update_fields=["published"])
        self.client.force_login(self.student.user)
        mastery = chapter.lessons.get(unit_id="M01")
        for name in ("lesson_detail", "lesson_practice"):
            self.assertEqual(self.client.get(reverse(name, args=ids + [mastery.pk])).status_code, 404)
        post_url = reverse("lesson_answer", args=ids + [mastery.pk, mastery.questions.first().pk])
        self.assertEqual(self.client.post(post_url).status_code, 404)
        for lesson in chapter.lessons.all():
            page = self.client.get(reverse("lesson_detail", args=ids + [lesson.pk]))
            self.assertEqual(page.status_code, 200, lesson.unit_id)
            for token in ("portable_key", "source_refs", "source_id", "qp_url", "ms_url",
                          "marking_criteria", "partial_marking", "papacambridge.com", "teacher-keys.json"):
                self.assertNotContains(page, token)
            LessonAnswer.objects.bulk_create([
                LessonAnswer(student=self.student, question=q, question_revision=q.revision, answer="test",
                             status=LessonAnswer.Status.INCORRECT, score=0) for q in lesson.questions.all()
            ])
        self.assertEqual(self.client.get(reverse("chapter_assessment", args=ids)).status_code, 404)

    def test_four_labs_are_scoped_to_the_grade_published_chapter_and_approved_units(self):
        self.install()
        chapter = self.course.sections.get(position=4)
        library = reverse("course_simulations")
        self.client.force_login(self.student.user)
        self.assertNotContains(self.client.get(library), "data-ig-lab")
        ids = {"L03": "SIM01", "L04": "SIM02", "L06": "SIM03", "L07": "SIM04"}
        self.client.force_login(self.teacher)
        for lesson in chapter.lessons.all():
            page = self.client.get(reverse("admin:courses_lesson_preview", args=[lesson.pk]))
            if lesson.unit_id not in ids:
                self.assertNotContains(page, "igcse-labs.js")
                continue
            self.assertContains(page, f'data-ig-lab="{ids[lesson.unit_id]}"', count=1)
            self.assertContains(page, 'class="ig-diagrams" open')
            self.assertContains(page, 'href="#diagram-')
            self.assertNotContains(page, "Static version.")
            self.assertNotContains(page, "acceptance_tests")
        chapter.published = True
        chapter.save(update_fields=["published"])
        self.client.force_login(self.student.user)
        page = self.client.get(library)
        self.assertContains(page, "data-ig-lab=", count=4)
        self.assertContains(page, "igcse-labs.js?v=", count=1)
        self.assertContains(page, "igcse-system-labs.css?v=", count=1)
        for unit, code in ids.items():
            lesson = chapter.lessons.get(unit_id=unit)
            url = reverse("lesson_detail", args=[self.course.pk, chapter.pk, lesson.pk])
            self.assertContains(page, f'{url}#lab-{code}')
            self.assertContains(self.client.get(url), f'data-ig-lab="{code}"', count=1)
        self.student.grade = 10
        self.student.save(update_fields=["grade"])
        self.assertNotContains(self.client.get(library), "data-ig-lab")
        self.student.grade = 9
        self.student.save(update_fields=["grade"])
        self.course.published = False
        self.course.save(update_fields=["published"])
        self.assertNotContains(self.client.get(library), "data-ig-lab")
