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


class V2ImportTests(TestCase):
    def setUp(self):
        teacher = get_user_model().objects.create_superuser(
            "teacher@example.invalid", "teacher@example.invalid", "test-password",
        )
        self.course = Course.objects.create(title="AS Computer Science", subject="Computer Science",
                                            grade=10, created_by=teacher, published=True)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.package = self.root / "system_software"
        self.package.mkdir()
        setting = patch("courses.management.commands.import_chapter_v2.CONTENT_ROOT", self.root)
        setting.start()
        self.addCleanup(setting.stop)
        self.write("chapter.json", {
            "schema_version": 2,
            "course": {"grade": 10, "subject": "Computer Science"},
            "chapter": {"title": "5. System Software", "position": 5, "description": ""},
            "topics": [{"id": "9618-5.1", "title": "5.1 Operating Systems", "position": 1,
                        "description": ""}],
        })
        self.write("objectives.json", [{"id": "9618-5.1-01", "text": "Describe OS functions",
                                         "topic_id": "9618-5.1"}])
        self.write("sources.json", [])
        self.write("units/01-learn/unit.json", {
            "schema_version": 2, "id": "9618-5.1-u01", "title": "Operating Systems",
            "position": 1, "type": "theory", "topic_id": "9618-5.1",
            "estimated_minutes": 10, "objective_ids": ["9618-5.1-01"],
            "prerequisites": [], "content_file": "content.json",
        })
        self.write("units/01-learn/content.json", [
            {"type": "heading", "text": "What does an OS do?"},
            {"type": "paragraph", "text": "It manages resources."},
        ])
        self.write("units/02-practice/unit.json", {
            "schema_version": 2, "id": "9618-5.1-u02", "title": "Managing a System",
            "position": 2, "type": "practice", "topic_id": "9618-5.1",
            "estimated_minutes": 10, "objective_ids": ["9618-5.1-01"],
            "prerequisites": ["9618-5.1-u01"], "questions_file": "questions.json",
            "content_file": "content.json", "total_marks": 2,
        })
        self.write("units/02-practice/content.json", [
            {"type": "quick_check", "question_id": "9618-5.1-u02-q01"},
        ])
        self.write("units/02-practice/questions.json", [self.question()])

    def write(self, relative, value):
        path = self.package / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def read(self, relative):
        return json.loads((self.package / relative).read_text(encoding="utf-8"))

    def question(self):
        return {
            "position": 1, "active": True, "kind": "mcq", "points": 2,
            "prompt": "Which is an OS function?", "option_a": "Memory management",
            "option_b": "Printing the textbook", "option_c": "Writing source code",
            "option_d": "Drawing a diagram", "correct_option": 1,
            "accepted_answers": "", "model_answer": "", "grading_criterion": "",
            "student_guidance": "", "question_id": "9618-5.1-u02-q01",
            "objective_ids": ["9618-5.1-01"],
            "metadata": {"difficulty": "easy", "source_refs": []},
        }

    def run_import(self, **kwargs):
        output = StringIO()
        call_command("import_chapter_v2", course_id=self.course.pk,
                     package="system_software", stdout=output, **kwargs)
        return output.getvalue()

    def assert_rejected(self, message):
        for apply in (False, True):
            with self.subTest(apply=apply), self.assertRaisesMessage(CommandError, message):
                self.run_import(apply=apply)
        self.assertFalse(self.course.sections.exists())

    def test_preview_apply_repeat_and_history_preservation(self):
        self.assertIn("2 unit(s)", self.run_import())
        self.assertFalse(self.course.sections.exists())
        self.assertIn("2 unit(s) imported", self.run_import(apply=True))
        chapter = Section.objects.get(course=self.course, parent=None)
        self.assertFalse(chapter.published)
        theory = Lesson.objects.get(unit_id="9618-5.1-u01")
        self.assertEqual((theory.lesson_type, theory.content_blocks[0]["type"]), ("theory", "heading"))
        self.assertFalse(theory.questions.exists())
        question = LessonQuestion.objects.get(question_id="9618-5.1-u02-q01")
        self.assertEqual(question.objective_ids, ["9618-5.1-01"])
        user = get_user_model().objects.create_user(
            "student@example.invalid", "student@example.invalid", "test-password",
        )
        student = Student.objects.create(user=user, name="Example student", grade=10,
                                         password_change_required=False)
        progress = LessonProgress.objects.create(student=student, lesson=question.lesson)
        answer = LessonAnswer.objects.create(student=student, question=question,
                                             question_revision=question.revision, answer="1",
                                             status=LessonAnswer.Status.CORRECT, score=2)
        self.assertIn("0 unit(s) imported; 2 already imported", self.run_import(apply=True))
        self.assertEqual(LessonProgress.objects.get(pk=progress.pk).lesson_id, question.lesson_id)
        self.assertEqual(LessonAnswer.objects.get(pk=answer.pk).question_id, question.pk)
        self.assertEqual(LessonQuestion.objects.get(pk=question.pk).revision, question.revision)

    def test_conflict_does_not_mutate_existing_records(self):
        self.run_import(apply=True)
        path = "units/02-practice/questions.json"
        questions = self.read(path)
        questions[0]["correct_option"] = 2
        self.write(path, questions)
        with self.assertRaisesMessage(CommandError, "existing unit differs"):
            self.run_import(apply=True)
        self.assertEqual(LessonQuestion.objects.get().correct_option, 1)

    def test_rejects_bad_references_marks_and_unsupported_questions(self):
        path = "units/02-practice/unit.json"
        unit = self.read(path)
        unit["total_marks"] = 3
        self.write(path, unit)
        self.assert_rejected("total_marks")
        self.write(path, {**unit, "total_marks": 2})
        question_path = "units/02-practice/questions.json"
        questions = self.read(question_path)
        questions[0]["kind"] = "unknown"
        self.write(question_path, questions)
        self.assert_rejected("unsupported question type")
        self.write(question_path, [self.question()])
        blocks_path = "units/02-practice/content.json"
        self.write(blocks_path, [{"type": "quick_check", "question_id": "missing"}])
        self.assert_rejected("active question")

    def test_imports_structured_interaction_and_detects_answer_key_conflict(self):
        path = "units/02-practice/questions.json"
        question = {key: value for key, value in self.question().items()
                    if key not in {"option_a", "option_b", "option_c", "option_d", "correct_option",
                                   "accepted_answers", "model_answer", "grading_criterion"}}
        question.update({
            "kind": "trace_table",
            "prompt": "Complete the trace.",
            "interaction": {"headers": ["Step", "Value"], "rows": [["1", None], ["2", None]],
                            "answers": [["2"], ["4"]]},
        })
        self.write(path, [question])
        self.assertIn("2 unit(s) imported", self.run_import(apply=True))
        stored = LessonQuestion.objects.get(question_id=question["question_id"])
        self.assertEqual(stored.interaction, question["interaction"])
        self.assertIn("0 unit(s) imported", self.run_import(apply=True))

        question["interaction"]["answers"][0] = ["5"]
        self.write(path, [question])
        with self.assertRaisesMessage(CommandError, "existing unit differs"):
            self.run_import(apply=True)

    def test_every_declared_objective_needs_a_unit(self):
        objectives = self.read("objectives.json")
        objectives.append({"id": "9618-5.1-02", "text": "Describe utility software",
                           "topic_id": "9618-5.1"})
        self.write("objectives.json", objectives)
        self.assert_rejected("objectives without units")

    def test_duplicate_json_keys_are_rejected(self):
        (self.package / "sources.json").write_text('[{"id":"one","id":"two",'
                                                    '"title":"Syllabus","reference":"p. 1"}]', encoding="utf-8")
        self.assert_rejected("duplicate JSON key")

    def test_rejects_raw_assets_unknown_blocks_and_malformed_type(self):
        path = "units/01-learn/content.json"
        self.write(path, [{"type": "diagram", "file": "assets/unsafe.svg", "alt": "Unsafe"}])
        self.assert_rejected("invalid fields")
        self.write(path, [{"type": "html", "text": "<script>bad()</script>"}])
        self.assert_rejected("unsupported content block type")
        self.write(path, [{"type": [], "text": "Malformed"}])
        self.assert_rejected("unsupported content block type")

    def test_validates_simulation_parameters_before_import(self):
        path = "units/01-learn/content.json"
        self.write(path, [{"type": "simulation", "name": "binary_converter",
                           "params": {"bits": 4, "value": 16}}])
        self.assert_rejected("value must be an integer from 0 to 15")
        self.write(path, [{"type": "simulation", "name": "logic_gates",
                           "params": {"gate": "XOR", "a": True, "b": False}}])
        self.assertIn("2 unit(s) imported", self.run_import(apply=True))
        lesson = Lesson.objects.get(unit_id="9618-5.1-u01")
        self.assertEqual(lesson.content_blocks[0]["params"], {"gate": "XOR", "a": True, "b": False})

    def test_live_chapter_additions_require_explicit_flag(self):
        self.run_import(apply=True)
        chapter = Section.objects.get(course=self.course, parent=None)
        chapter.published = True
        chapter.save(update_fields=["published"])
        self.write("units/03-learn/unit.json", {
            "schema_version": 2, "id": "9618-5.1-u03", "title": "Utilities",
            "position": 3, "type": "theory", "topic_id": "9618-5.1",
            "estimated_minutes": 5, "objective_ids": ["9618-5.1-01"],
            "prerequisites": ["9618-5.1-u02"], "content_file": "content.json",
        })
        self.write("units/03-learn/content.json", [{"type": "paragraph", "text": "Utilities maintain a system."}])
        self.assertIn("require --allow-live", self.run_import())
        with self.assertRaisesMessage(CommandError, "pass --allow-live"):
            self.run_import(apply=True)
        self.assertEqual(Lesson.objects.count(), 2)
        self.run_import(apply=True, allow_live=True)
        self.assertEqual(Lesson.objects.count(), 3)

    def test_system_software_pilot_previews_without_writing(self):
        from courses.management.commands.import_chapter_v2 import load_package

        real_content_root = Path(__file__).resolve().parent / "content"
        with patch("courses.management.commands.import_chapter_v2.CONTENT_ROOT", real_content_root):
            _, _, _, units = load_package("as_system_software")
            self.assertEqual(len(units), 15)
            self.assertEqual(sum(len(item["questions"]) for item in units), 60)
            self.assertEqual(sum(sum(question.points for _, question in item["questions"])
                                 for item in units), 138)
            output = StringIO()
            call_command("import_chapter_v2", course_id=self.course.pk,
                         package="as_system_software", stdout=output)
            self.assertIn("15 unit(s)", output.getvalue())
        self.assertFalse(self.course.sections.exists())
