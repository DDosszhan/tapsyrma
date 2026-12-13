import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exams.models import Student

from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section


class StructuredPracticeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        teacher = users.create_user("teacher@example.invalid")
        learner = users.create_user("learner@example.invalid")
        cls.student = Student.objects.create(
            user=learner, name="Test learner", grade=10, password_change_required=False,
        )
        cls.course = Course.objects.create(
            title="Computing", subject="Computer Science", grade=10, published=True, created_by=teacher,
        )
        cls.section = Section.objects.create(course=cls.course, title="Practice", published=True)
        cls.lesson = Lesson.objects.create(section=cls.section, title="Structured practice", lesson_type="practice")

    def setUp(self):
        self.client.force_login(self.student.user)
        self.lesson_args = [self.course.pk, self.section.pk, self.lesson.pk]

    def question(self, kind, prompt, points, interaction, options=(), position=1):
        question = LessonQuestion(
            lesson=self.lesson, position=position, kind=kind, prompt=prompt, points=points,
            interaction=interaction, structured_options=list(options),
        )
        question.full_clean()
        question.save()
        return question

    def submit(self, question, values, previous=0, revision=None):
        data = {f"q_{question.pk}_{index}": value for index, value in values.items()}
        data.update(revision=question.revision if revision is None else revision, previous_answer_id=previous)
        return self.client.post(reverse("lesson_answer", args=[*self.lesson_args, question.pk]), data)

    @patch("courses.jobs.grade_open")
    def test_each_interaction_renders_and_scores_through_the_lesson(self, grade_open):
        examples = (
            ("multiselect", "Select two.", 2, {"answers": [1, 3]}, ["Cat", "Tree", "Dog", "Grass"],
             {1: "1", 3: "1"}),
            ("cloze", "The link is [[1]].", 1, {"answers": [["dynamic"]]}, [], {0: "Dynamic"}),
            ("matching", "Match each.", 2, {"left": ["First", "Second"], "answers": [1, 0]},
             ["Value A", "Value B"], {0: "1", 1: "0"}),
            ("ordering", "Order the stages.", 3, {"answers": [2, 0, 1]},
             ["Stage B", "Stage C", "Stage A"], {0: "2", 1: "0", 2: "1"}),
            ("table_completion", "Complete the table.", 1,
             {"headers": ["A", "Result"], "rows": [["True", None]], "answers": [["true"]]}, [], {0: "true"}),
            ("trace_table", "Trace the variable.", 1,
             {"headers": ["Step", "Count"], "rows": [["2", None]], "answers": [["3"]]}, [], {0: "3"}),
            ("diagram_labelling", "Label the component.", 1,
             {"diagram_slug": "cpu-units", "labels": ["Label A"], "answers": [["control unit"]]},
             [], {0: "control unit"}),
            ("code_completion", "Fill the gap.\n```\nprint([[1]])\n```", 1,
             {"answers": [["True"]]}, [], {0: "True"}),
        )
        for position, (kind, prompt, marks, key, choices, fields) in enumerate(examples, 1):
            with self.subTest(kind=kind):
                question = self.question(kind, prompt, marks, key, choices, position)
                page = self.client.get(reverse("lesson_detail", args=self.lesson_args))
                first_field = f'q_{question.pk}_0'
                self.assertContains(page, f'name="{first_field}"')
                self.assertEqual(self.submit(question, fields).status_code, 302)
                answer = question.answers.get()
                self.assertEqual((answer.status, answer.score), (LessonAnswer.Status.CORRECT, marks))
                self.assertEqual(sum(answer.criteria_scores), marks)
        grade_open.assert_not_called()
        self.assertIsNotNone(LessonProgress.objects.get(lesson=self.lesson, student=self.student).completed_at)

    def test_partial_answers_and_key_edits_preserve_previous_submissions(self):
        private_key = "SENTINEL_PRIVATE_KEY"
        question = self.question(
            "code_completion", "Complete [[1]] and [[2]].", 2, {"answers": [["True"], [private_key]]},
        )
        url = reverse("lesson_detail", args=self.lesson_args)
        self.assertNotContains(self.client.get(url), private_key)
        self.submit(question, {0: "true", 1: "X" * 121})
        self.assertFalse(question.answers.exists())
        self.submit(question, {0: "True", 1: "student guess"})
        first = question.answers.get()
        self.assertEqual((first.status, first.score, first.criteria_scores), (LessonAnswer.Status.INCORRECT, 1, [1, 0]))
        self.assertEqual(json.loads(first.answer), ["True", "student guess"])
        page = self.client.get(url)
        self.assertContains(page, "student guess")
        self.assertNotContains(page, private_key)
        self.assertIsNone(LessonProgress.objects.get(lesson=self.lesson, student=self.student).completed_at)

        revision = question.revision
        question.interaction = {"answers": [["True"], ["nextKey"]]}
        question.save(update_fields=["interaction"])
        question.refresh_from_db()
        self.assertEqual(question.revision, revision + 1)
        self.submit(question, {0: "True", 1: "nextKey"}, revision=revision)
        self.assertEqual(question.answers.count(), 1)
        self.submit(question, {0: "True", 1: "nextKey"})
        self.assertEqual(question.answers.get(question_revision=question.revision).score, 2)
        first.refresh_from_db()
        self.assertEqual((first.question_revision, first.score, json.loads(first.answer)),
                         (revision, 1, ["True", "student guess"]))
