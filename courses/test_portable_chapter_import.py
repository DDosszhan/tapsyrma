import io
import os
import stat
from pathlib import Path
from unittest import skipUnless
from zipfile import ZipFile, ZipInfo

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Attempt, Exam, Invitation, Question, Student

from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, PortableChapterSource, Section
from .portable_chapter import _PackageFiles


class PortableArchiveMemberTests(SimpleTestCase):
    def test_rejects_unsafe_zip_members(self):
        symlink = ZipInfo("units/01/assets/link.svg")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        backslash = ZipInfo("units/01/file.svg")
        # Set the raw ZIP member name after ZipInfo's own Windows normalization.
        backslash.filename = "units\\01\\file.svg"
        for members in (
            ["../outside.svg"],
            ["/absolute.svg"],
            [backslash],
            ["units/01/file.svg", "units/01/FILE.svg"],
            [symlink],
        ):
            with self.subTest(members=members):
                content = io.BytesIO()
                with ZipFile(content, "w") as archive:
                    for name in members:
                        archive.writestr(name, "fixture")
                with ZipFile(content) as archive, self.assertRaises(CommandError):
                    _PackageFiles(archive)


CHAPTER_FIXTURE = os.environ.get("TAPSYRMA_PORTABLE_CHAPTER_FIXTURE")


@skipUnless(CHAPTER_FIXTURE and Path(CHAPTER_FIXTURE).is_file(), "Set TAPSYRMA_PORTABLE_CHAPTER_FIXTURE to run the handoff tests.")
class PortableSystemSoftwareTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.teacher = users.create_superuser(
            "fixture-teacher", email="fixture-teacher@example.test", password="fixture-only",
        )
        learner = users.create_user("fixture-learner")
        cls.student = Student.objects.create(
            user=learner, grade=10, name="Fixture learner", password_change_required=False,
        )
        cls.course = Course.objects.create(
            title="Fixture Cambridge course", subject="Computer Science", grade=10, published=True,
            created_by=cls.teacher,
        )

    def import_chapter(self, *, apply=False):
        output = io.StringIO()
        call_command("import_system_software_chapter", archive=CHAPTER_FIXTURE, course_id=self.course.pk,
                     apply=apply, stdout=output)
        return output.getvalue()

    def assert_chapter_lab(self, page, lesson):
        expected = {3: ("os-memory", "memory"), 5: ("hdd-defrag", "defrag"),
                    7: ("dll-sharing", "dll"), 12: ("translator_error_demo", "error-timeline"),
                    14: ("java_pipeline", "java-flow"), 16: ("ide_debugger", "ide-layout")}
        if lesson.position not in expected:
            self.assertNotContains(page, "chapter-simulations.js")
            self.assertNotContains(page, "chapter-labs.css")
            return
        name, asset = expected[lesson.position]
        url = reverse("course_lesson_diagram", args=[lesson.pk, asset])
        self.assertContains(page, 'id="chapter-labs"', count=1)
        self.assertContains(page, f'data-simulation="{name}" hidden', count=1)
        self.assertContains(page, f'data-diagram-src="{url}"', count=1)
        self.assertContains(page, f'<img src="{url}"', count=1)
        self.assertContains(page, 'data-action="reset"', count=1)
        self.assertNotContains(page, '"test_cases"')
        self.assertNotContains(page, '"invariants"')

    def test_actual_archive_preview_import_repeat_and_preservation(self):
        old_section = Section.objects.create(course=self.course, position=4, title="Older chapter")
        old_lesson = Lesson.objects.create(section=old_section, position=1, title="Earlier practice")
        old_question = LessonQuestion.objects.create(
            lesson=old_lesson, question_id="retained-q", kind=LessonQuestion.Kind.SHORT,
            prompt="Earlier question", accepted_answers="Answer",
        )
        old_progress = LessonProgress.objects.create(student=self.student, lesson=old_lesson)
        old_answer = LessonAnswer.objects.create(
            student=self.student, question=old_question, question_revision=old_question.revision,
            answer="Answer", status=LessonAnswer.Status.CORRECT, score=1,
        )

        self.assertIn("Dry run passed", self.import_chapter())
        self.assertEqual(Section.objects.count(), 1)
        self.assertEqual(Exam.objects.count(), 0)
        self.assertIn("Imported as draft", self.import_chapter(apply=True))
        section = Section.objects.get(course=self.course, position=5)
        self.assertFalse(section.published)
        self.assertEqual(section.assessment.duration_minutes, 35)
        self.assertFalse(section.assessment.published)
        self.assertFalse(section.assessment.answers_released)
        self.assertEqual(Lesson.objects.filter(section=section).count(), 19)
        self.assertEqual(LessonQuestion.objects.filter(lesson__section=section, revision=2).count(), 139)
        self.assertEqual(Question.objects.filter(exam=section.assessment).count(), 13)
        source = PortableChapterSource.objects.get(section=section)
        self.assertEqual(len(source.metadata["objectives"]), 29)
        self.assertEqual(sum(len(items) for items in source.metadata["optional_references"].values()), 14)

        exam = section.assessment
        exam.duration_minutes = 42
        exam.save(update_fields=["duration_minutes"])
        self.assertIn("Already imported as draft", self.import_chapter(apply=True))
        exam.refresh_from_db()
        self.assertEqual(exam.duration_minutes, 42)
        self.assertEqual(Exam.objects.count(), 1)
        self.assertEqual(LessonProgress.objects.get(), old_progress)
        self.assertEqual(LessonAnswer.objects.get(), old_answer)
        old_answer.refresh_from_db()
        self.assertEqual(old_answer.score, 1)

    def test_existing_chapter_collision_is_not_overwritten(self):
        section = Section.objects.create(course=self.course, position=5, title="Legacy section")
        question = LessonQuestion.objects.create(
            lesson=Lesson.objects.create(section=section, title="Earlier version", unit_id="9618-5-u19"),
            question_id="U19-Q1", kind=LessonQuestion.Kind.SHORT, prompt="Earlier question", accepted_answers="Answer",
        )
        answer = LessonAnswer.objects.create(
            student=self.student, question=question, question_revision=question.revision,
            answer="Answer", status=LessonAnswer.Status.CORRECT, score=1,
        )
        with self.assertRaisesMessage(CommandError, "already exists"):
            self.import_chapter(apply=True)
        self.assertEqual(Section.objects.get(), section)
        self.assertEqual(LessonAnswer.objects.get(), answer)
        self.assertFalse(Exam.objects.exists())

    def test_all_teacher_unit_pages_and_draft_visibility(self):
        self.import_chapter(apply=True)
        section = Section.objects.get(position=5)
        lesson = section.lessons.get(position=1)
        self.client.force_login(self.student.user)
        learner_url = reverse("lesson_detail", args=[self.course.pk, section.pk, lesson.pk])
        self.assertEqual(self.client.get(learner_url).status_code, 404)
        private_url = reverse("admin:courses_section_sources", args=[section.pk])
        self.assertEqual(self.client.get(private_url).status_code, 302)
        self.client.force_login(self.teacher)
        chapter = self.client.get(reverse("admin:courses_section_preview", args=[section.pk]))
        self.assertContains(chapter, "data-map-unit=", count=20)
        self.assertContains(chapter, "Save duration")
        self.assertContains(chapter, reverse("exam_preview", args=[section.assessment_id]))
        self.assertNotContains(chapter, "data-continue-unit")
        for unit in section.lessons.all():
            with self.subTest(unit=unit.unit_id):
                response = self.client.get(reverse("admin:courses_lesson_preview", args=[unit.pk]))
                self.assertContains(response, unit.title)
                self.assertContains(response, "courses/lesson-layout.css")
                self.assertContains(response, "courses/unit-navigation.css")
                self.assert_chapter_lab(response, unit)
                self.assertContains(response, "data-map-unit=", count=20)
                self.assertContains(response, 'id="unit-progress"', count=1)
                self.assertContains(response, 'class="unit-question-link"', count=unit.questions.count())
                self.assertNotContains(response, "Submit answer")
        self.assertFalse(LessonProgress.objects.exists())
        references = self.client.get(private_url)
        self.assertContains(references, "Optional original paper references")
        self.assertContains(references, ">Mark scheme</a>", count=14)
        self.assertContains(references, "Approve question paper for students", count=14)

        # Exercise the eventual student entry point on this disposable test database.
        section.published = True
        section.save(update_fields=["published"])
        self.client.force_login(self.student.user)
        self.assertNotContains(self.client.get(learner_url), "For Unit 20")
        exam = section.assessment
        exam.published = True
        exam.save(update_fields=["published"])
        page = self.client.get(learner_url)
        self.assertContains(page, reverse("chapter_assessment", args=[self.course.pk, section.pk]))
        self.assertNotContains(page, "use the exam code")

    def test_map_only_links_the_learners_own_attempt(self):
        self.import_chapter(apply=True)
        section = Section.objects.get(position=5)
        section.published = True
        section.save(update_fields=["published"])
        exam = section.assessment
        exam.published = True
        exam.save(update_fields=["published"])
        url = reverse("section_detail", args=[self.course.pk, section.pk])
        self.client.force_login(self.student.user)
        other = Student.objects.create(user=get_user_model().objects.create_user("another-fixture"),
                                       name="Another fixture", grade=10, password_change_required=False)
        for student in (other, self.student):
            invitation = Invitation.objects.create(
                student=student, exam=exam, created_by=self.teacher, expires_at=timezone.now(),
                code_hash=f"test-only-{student.pk}",
            )
            attempt = Attempt.objects.create(invitation=invitation)
            if student == other:
                self.assertEqual(self.client.get(url).context["exam_entry"], {
                    "label": "Start anytime", "url": reverse("chapter_assessment", args=[self.course.pk, section.pk]),
                })
        self.assertEqual(self.client.get(url).context["exam_entry"], {
            "label": "Resume", "url": reverse("exam_attempt", args=[attempt.pk]),
        })
        attempt.status = Attempt.Status.DONE
        attempt.score = 27
        attempt.save(update_fields=["status", "score"])
        page = self.client.get(url)
        self.assertEqual(page.context["exam_entry"], {
            "label": "Submitted", "url": reverse("exam_result_history", args=[attempt.pk]),
        })
        self.assertNotContains(page, "27/30")
        self.assertFalse(exam.answers_released)

    def test_student_lessons_preserve_forms_and_hidden_keys(self):
        self.import_chapter(apply=True)
        section = Section.objects.get(position=5)
        section.published = True
        section.save(update_fields=["published"])
        self.client.force_login(self.student.user)
        for lesson in section.lessons.prefetch_related("questions"):
            position = lesson.position
            expected = len(lesson.questions.all())
            response = self.client.get(reverse("lesson_detail", args=[self.course.pk, section.pk, lesson.pk]))
            with self.subTest(unit=position):
                self.assert_chapter_lab(response, lesson)
                self.assertContains(response, 'id="unit-progress"', count=1)
                self.assertContains(response, 'class="unit-question-link"', count=expected)
                self.assertContains(response, 'class="unit-next"', count=1)
                self.assertContains(response, 'class="unit-previous"', count=int(position > 1))
                self.assertContains(response, "Untimed")
                self.assertNotContains(response, 'class="unit-optional"')
                self.assertNotContains(response, 'class="assessment-link"')
                self.assertContains(response, 'class="practice-answer-form"', count=expected)
                self.assertNotContains(response, "portable_key")
                for question in lesson.questions.all():
                    if question.model_answer:
                        self.assertNotContains(response, question.model_answer)
                if position == 3:
                    self.assertContains(response, "note-objectives")
                    self.assertContains(response, 'class="unit-figure"', count=3)
                    self.assertContains(response, "unit-cell-label", count=15)
                    self.assertContains(response, "note-example", count=5)
                if position == 9:
                    self.assertContains(response, 'class="unit-scenario"', count=3)

    def test_resume_uses_real_revisits_and_only_visible_units(self):
        self.import_chapter(apply=True)
        section = Section.objects.get(position=5)
        section.published = True
        section.save(update_fields=["published"])
        self.client.force_login(self.student.user)
        chapter_url = reverse("section_detail", args=[self.course.pk, section.pk])
        course_url = reverse("course_detail", args=[self.course.pk])
        first, second = section.lessons.all()[:2]
        initial = self.client.get(chapter_url)
        self.assertContains(initial, "Start learning")
        self.assertContains(initial, "data-map-unit=", count=19)
        self.assertFalse(LessonProgress.objects.exists())
        first_url = reverse("lesson_detail", args=[self.course.pk, section.pk, first.pk])
        second_url = reverse("lesson_detail", args=[self.course.pk, section.pk, second.pk])
        self.client.get(first_url)
        original = LessonProgress.objects.get(lesson=first)
        self.client.get(second_url)
        self.assertEqual(self.client.get(chapter_url).context["resume_lesson"], second)
        self.client.get(first_url)
        revisit = LessonProgress.objects.get(lesson=first)
        self.assertEqual(original.opened_at, revisit.opened_at)
        self.assertGreater(revisit.last_opened_at, original.last_opened_at)
        self.assertEqual(self.client.get(course_url).context["resume_lesson"], first)
        self.assertEqual(self.client.get(chapter_url).context["resume_lesson"], first)
        self.assertEqual(LessonProgress.objects.count(), 2)
        section.published = False
        section.save(update_fields=["published"])
        self.assertNotContains(self.client.get(course_url), "data-continue-unit")
        self.assertEqual(self.client.get(chapter_url).status_code, 404)

    def test_per_link_paper_approval_keeps_teacher_data_private(self):
        self.import_chapter(apply=True)
        section = Section.objects.get(position=5)
        source = section.portable_source
        lesson = section.lessons.get(position=4)
        entries = source.metadata["optional_references"][lesson.unit_id]
        paper = entries[0]["reference"]
        visibility = reverse("admin:courses_section_paper_visibility", args=[section.pk])
        student_url = reverse("lesson_detail", args=[self.course.pk, section.pk, lesson.pk])
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(visibility).status_code, 405)
        self.assertEqual(self.client.post(visibility, {"paper": "missing", "action": "approve"}).status_code, 400)
        self.assertEqual(self.client.post(visibility, {"paper": paper["id"], "action": "approve"}).status_code, 302)
        section.refresh_from_db()
        self.assertFalse(section.published)
        self.client.force_login(self.student.user)
        self.assertEqual(self.client.get(student_url).status_code, 404)
        section.published = True
        section.save(update_fields=["published"])
        response = self.client.get(student_url)
        self.assertContains(response, 'class="unit-optional"', count=1)
        self.assertContains(response, 'class="unit-paper"', count=1)
        self.assertContains(response, paper["qp_url"])
        self.assertNotContains(response, entries[0]["teacher"]["ms_url"])
        self.assertNotContains(response, entries[0]["teacher"]["marking_summary"])
        self.assertNotContains(response, entries[1]["reference"]["qp_url"])
        self.assertEqual(self.client.post(visibility, {"paper": paper["id"], "action": "hide"}).status_code, 302)
        source.refresh_from_db()
        self.assertEqual(source.approved_paper_ids, [paper["id"]])
        self.client.force_login(self.teacher)
        self.client.post(visibility, {"paper": paper["id"], "action": "hide"})
        self.client.force_login(self.student.user)
        self.assertNotContains(self.client.get(student_url), paper["qp_url"])
