from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from courses.models import Course, Lesson, LessonQuestion, Section


class StructuredLessonModelTests(TestCase):
    def setUp(self):
        teacher = get_user_model().objects.create_superuser(
            "teacher@example.invalid", "teacher@example.invalid", "test-password"
        )
        course = Course.objects.create(
            title="AS Computer Science", subject="Computer Science", grade=10, created_by=teacher
        )
        self.section = Section.objects.create(course=course, title="5. System Software", position=5)

    def test_legacy_lesson_and_question_get_compatible_defaults(self):
        lesson = Lesson.objects.create(
            section=self.section, position=1, title="Existing lesson", content="Legacy text"
        )
        question = LessonQuestion.objects.create(
            lesson=lesson, prompt="What is an OS?", points=1,
            option_a="A", option_b="B", option_c="C", option_d="D", correct_option=1,
        )

        lesson.refresh_from_db()
        question.refresh_from_db()
        self.assertEqual(lesson.lesson_type, Lesson.Type.MIXED)
        self.assertEqual(lesson.content, "Legacy text")
        self.assertEqual((lesson.unit_id, lesson.estimated_minutes), ("", 0))
        self.assertEqual((lesson.objective_ids, lesson.prerequisites, lesson.content_blocks), ([], [], []))
        self.assertEqual((question.question_id, question.objective_ids, question.metadata), ("", [], {}))
        lesson.full_clean()
        question.full_clean()

    def test_structured_fields_reject_wrong_shapes(self):
        lesson = Lesson(
            section=self.section, position=1, title="Learn", lesson_type=Lesson.Type.THEORY,
            objective_ids="9618-5.1-01", prerequisites=[""], content_blocks=[{"text": "Missing type"}],
        )
        with self.assertRaises(ValidationError) as error:
            lesson.full_clean()
        self.assertTrue({"objective_ids", "prerequisites", "content_blocks"} <= set(error.exception.message_dict))

        question = LessonQuestion(
            lesson=lesson, prompt="What is an OS?", points=1,
            option_a="A", option_b="B", option_c="C", option_d="D", correct_option=1,
            objective_ids={"id": "9618-5.1-01"}, metadata=["medium"],
        )
        with self.assertRaises(ValidationError) as error:
            question.full_clean(exclude={"lesson"})
        self.assertTrue({"objective_ids", "metadata"} <= set(error.exception.message_dict))

    def test_v2_lesson_and_question_metadata_persist(self):
        lesson = Lesson.objects.create(
            section=self.section, position=1, title="OS and Resource Management",
            unit_id="9618-5.1-u01", lesson_type=Lesson.Type.THEORY, estimated_minutes=10,
            objective_ids=["9618-5.1-01"], prerequisites=[],
            content_blocks=[{"type": "heading", "text": "Why do we need an OS?"}],
        )
        question = LessonQuestion.objects.create(
            lesson=lesson, prompt="What does an OS manage?", points=1,
            option_a="Hardware", option_b="Only files", option_c="Only users", option_d="Nothing",
            correct_option=1, question_id="q001", objective_ids=["9618-5.1-01"],
            metadata={"difficulty": "easy", "command_word": "state"},
        )

        lesson.refresh_from_db()
        question.refresh_from_db()
        self.assertEqual(lesson.content_blocks[0]["type"], "heading")
        self.assertEqual(lesson.objective_ids, question.objective_ids)
        self.assertEqual(question.metadata["difficulty"], "easy")
        lesson.full_clean()
        question.full_clean()
