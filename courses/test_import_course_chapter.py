import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from courses.models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section
from exams.models import Student


class GenericChapterImportTests(TestCase):
    def setUp(self):
        teacher = get_user_model().objects.create_superuser(
            "teacher@example.invalid", "teacher@example.invalid", "test-password"
        )
        self.course = Course.objects.create(
            title="Existing course", subject="Computer Science", grade=9,
            published=False, created_by=teacher,
        )
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.package = self.root / "chapter_two"
        self.package.mkdir()
        setting = patch("courses.management.commands.import_course_chapter.CONTENT_ROOT", self.root)
        setting.start()
        self.addCleanup(setting.stop)
        self.write_manifest()
        self.add_lesson(1, "Practice one")

    def write_manifest(self, grade=9):
        manifest = {
            "course": {"grade": grade, "subject": "Computer Science"},
            "chapter": {"title": "2. New chapter", "position": 2},
            "topics": [{"title": "2.1 First topic", "position": 1}],
        }
        (self.package / "chapter.json").write_text(json.dumps(manifest), encoding="utf-8")

    def add_lesson(self, global_position, title):
        folder = self.package / f"lesson_{global_position}"
        folder.mkdir()
        question = {
            "position": 1, "active": True, "kind": "mcq", "points": 1,
            "prompt": f"Question for {title}?", "option_a": "A", "option_b": "B",
            "option_c": "C", "option_d": "D", "correct_option": 1,
            "accepted_answers": "", "model_answer": "", "grading_criterion": "",
            "student_guidance": "",
        }
        data = {
            "course": {"title": "Different source title", "subject": "Computer Science", "grade": 9},
            "section": {"title": "2.1 First topic", "position": 1},
            "lesson": {"title": title, "position": global_position},
            "images": [{
                "slug": "cpu-units", "file": "images/cpu-units.svg",
                "alt": "Main memory connected to the CPU, showing the control unit and arithmetic logic unit.",
            }],
            "questions": [question],
        }
        (folder / "lesson.json").write_text(json.dumps(data), encoding="utf-8")
        (folder / "content.txt").write_text("## Example\n\n[diagram:cpu-units]\n\nLearn this.", encoding="utf-8")

    def run_import(self, **kwargs):
        output = StringIO()
        call_command("import_course_chapter", course_id=self.course.pk,
                     package="chapter_two", stdout=output, **kwargs)
        return output.getvalue()

    def assert_package_rejected(self, message):
        for apply in (False, True):
            with self.subTest(apply=apply), self.assertRaisesMessage(CommandError, message):
                self.run_import(apply=apply)
        self.assertFalse(self.course.sections.exists())

    def test_preview_apply_and_rerun_preserve_existing_records(self):
        self.assertIn("1 lesson(s)", self.run_import())
        self.assertFalse(self.course.sections.exists())
        self.assertIn("1 lesson(s) imported", self.run_import(apply=True))
        chapter = self.course.sections.get(title="2. New chapter")
        topic = self.course.sections.get(title="2.1 First topic")
        self.assertEqual((chapter.position, topic.parent_id, topic.position), (2, chapter.pk, 1))
        lesson = topic.lessons.get(title="Practice one")
        question = lesson.questions.get()

        user = get_user_model().objects.create_user(
            "student@example.invalid", "student@example.invalid", "test-password"
        )
        student = Student.objects.create(
            user=user, name="Test student", grade=9, password_change_required=False,
        )
        progress = LessonProgress.objects.create(student=student, lesson=lesson)
        answer = LessonAnswer.objects.create(
            student=student, question=question, question_revision=question.revision,
            answer="1", status=LessonAnswer.Status.CORRECT, score=1,
        )

        self.assertIn("0 lesson(s) imported; 1 already imported", self.run_import(apply=True))
        self.assertEqual(Section.objects.count(), 2)
        self.assertEqual(Lesson.objects.get(pk=lesson.pk).pk, lesson.pk)
        self.assertEqual(LessonQuestion.objects.get(pk=question.pk).revision, question.revision)
        self.assertEqual(LessonProgress.objects.get(pk=progress.pk).lesson_id, lesson.pk)
        self.assertEqual(LessonAnswer.objects.get(pk=answer.pk).question_id, question.pk)

    def test_conflicting_lesson_rejects_whole_import(self):
        self.add_lesson(2, "Practice two")
        chapter = Section.objects.create(course=self.course, title="2. New chapter", position=2)
        topic = Section.objects.create(
            course=self.course, parent=chapter, title="2.1 First topic", position=1,
        )
        Lesson.objects.create(section=topic, position=2, title="Teacher's existing lesson")
        with self.assertRaises(CommandError):
            self.run_import(apply=True)
        self.assertEqual(list(topic.lessons.values_list("title", flat=True)), ["Teacher's existing lesson"])
        self.assertFalse(LessonQuestion.objects.exists())

    def test_wrong_grade_and_unsafe_package_are_rejected(self):
        self.write_manifest(grade=10)
        with self.assertRaises(CommandError):
            self.run_import(apply=True)
        self.assertFalse(self.course.sections.exists())
        with self.assertRaises(CommandError):
            call_command("import_course_chapter", course_id=self.course.pk,
                         package="../chapter_two", stdout=StringIO())

    def test_published_course_accepts_new_chapter_and_additions_as_draft(self):
        self.course.published = True
        self.course.save(update_fields=["published"])
        self.assertIn("The new chapter would be a draft.", self.run_import())
        self.assertFalse(self.course.sections.exists())
        self.run_import(apply=True)
        chapter = self.course.sections.get(parent__isnull=True)
        self.assertFalse(chapter.published)
        self.add_lesson(2, "Practice two")
        self.run_import(apply=True)
        chapter.refresh_from_db()
        self.assertFalse(chapter.published)
        self.assertEqual(Lesson.objects.count(), 2)

    def test_live_chapter_requires_flag_only_for_additions(self):
        self.course.published = True
        self.course.save(update_fields=["published"])
        self.run_import(apply=True)
        chapter = self.course.sections.get(parent__isnull=True)
        chapter.published = True
        chapter.save(update_fields=["published"])
        self.assertIn("0 lesson(s) imported", self.run_import(apply=True))
        self.add_lesson(2, "Practice two")
        self.assertIn("require --allow-live", self.run_import())
        with self.assertRaisesMessage(CommandError, "pass --allow-live"):
            self.run_import(apply=True)
        self.assertEqual(Lesson.objects.count(), 1)

        self.run_import(apply=True, allow_live=True)
        chapter.refresh_from_db()
        self.assertTrue(chapter.published)
        self.assertEqual(Lesson.objects.count(), 2)

    def test_invalid_diagram_fails_before_database_changes(self):
        path = self.package / "lesson_1" / "lesson.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["images"][0]["alt"] = "Wrong alt text"
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assert_package_rejected("mismatched alt text")

    def test_diagram_marker_must_be_surrounded_by_blank_lines(self):
        path = self.package / "lesson_1" / "content.txt"
        path.write_text("Read this first.\n[diagram:cpu-units]\n\nLearn this.", encoding="utf-8")
        self.assert_package_rejected("diagram marker must be in its own block")

    def test_model_field_limits_apply_to_preview_as_well_as_import(self):
        manifest_path = self.package / "chapter.json"
        original_manifest = manifest_path.read_text(encoding="utf-8")
        for field, value in (("title", "C" * 201), ("position", 32768)):
            with self.subTest(chapter_field=field):
                manifest = json.loads(original_manifest)
                manifest["chapter"][field] = value
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                self.assert_package_rejected(f"chapter.json chapter: {{'{field}'")
        manifest_path.write_text(original_manifest, encoding="utf-8")
        lesson_path = self.package / "lesson_1" / "lesson.json"
        lesson = json.loads(lesson_path.read_text(encoding="utf-8"))
        lesson["lesson"]["title"] = "L" * 201
        lesson_path.write_text(json.dumps(lesson), encoding="utf-8")
        self.assert_package_rejected("lesson.json: {'title'")

    def test_question_types_and_guidance_are_validated_before_import(self):
        path = self.package / "lesson_1" / "lesson.json"
        original_lesson = path.read_text(encoding="utf-8")
        for field, value, message in (
            ("points", "1", "integer points"),
            ("student_guidance", "First hint\nSecond hint", "Add one student hint for each marking criterion"),
        ):
            with self.subTest(field=field):
                data = json.loads(original_lesson)
                data["questions"][0][field] = value
                path.write_text(json.dumps(data), encoding="utf-8")
                self.assert_package_rejected(message)

    def test_section_names_are_matched_within_their_chapter_level(self):
        another = Section.objects.create(course=self.course, title="Another chapter", position=1)
        existing_topic = Section.objects.create(course=self.course, parent=another, title="2.1 First topic")
        Section.objects.create(course=self.course, parent=another, title="2. New chapter", position=2)

        self.run_import(apply=True)
        imported = self.course.sections.get(title="2. New chapter", parent=None)
        topic = imported.subsections.get(title=existing_topic.title)
        self.assertNotEqual(topic.pk, existing_topic.pk)
        self.assertIn("0 lesson(s) imported; 1 already imported", self.run_import(apply=True))

    def test_legacy_flat_topic_requires_an_explicit_move(self):
        flat = Section.objects.create(course=self.course, title="2.1 First topic", position=1)
        with self.assertRaisesMessage(CommandError, "A top-level section already has topic title"):
            self.run_import(apply=True)
        self.assertEqual(list(self.course.sections.all()), [flat])


class ExistingPackageSmokeTests(TestCase):
    def test_hardware_package_imports_into_fresh_course(self):
        teacher = get_user_model().objects.create_superuser(
            "teacher@example.invalid", "teacher@example.invalid", "test-password"
        )
        course = Course.objects.create(
            title="Existing IGCSE course", subject="Computer Science", grade=9,
            created_by=teacher,
        )
        preview = StringIO()
        call_command("import_course_chapter", course_id=course.pk,
                     package="hardware", stdout=preview)
        self.assertIn("9 lesson(s)", preview.getvalue())
        self.assertFalse(course.sections.exists())
        call_command("import_course_chapter", course_id=course.pk,
                     package="hardware", apply=True, stdout=StringIO())
        self.assertEqual(course.sections.count(), 5)
        self.assertEqual(Lesson.objects.filter(section__course=course).count(), 9)
        self.assertEqual(LessonQuestion.objects.filter(lesson__section__course=course).count(), 54)

    def test_as_hardware_package_imports_into_fresh_course(self):
        teacher = get_user_model().objects.create_superuser(
            "teacher@example.invalid", "teacher@example.invalid", "test-password"
        )
        course = Course.objects.create(
            title="Existing AS course", subject="Computer Science", grade=10,
            created_by=teacher,
        )
        call_command("import_course_chapter", course_id=course.pk,
                     package="as_hardware", apply=True, stdout=StringIO())
        self.assertEqual(course.sections.count(), 3)
        self.assertEqual(Lesson.objects.filter(section__course=course).count(), 5)
        self.assertEqual(LessonQuestion.objects.filter(lesson__section__course=course).count(), 30)
