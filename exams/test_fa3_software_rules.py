from django.test import RequestFactory, TestCase

from .admin import FixedQuestionForm
from .fixed_questions import normalize_question, validate_stored_questions
from .grading import grade_structured
from .models import Exam, Question
from .views import _read_answers


class FA3SoftwareRuleTests(TestCase):
    def setUp(self):
        self.exam = Exam.objects.create(
            title="FA3 Software", subject="Computer Science", grade=9,
            mode=Exam.Mode.FIXED, question_count=2, total_points=4,
        )
        self.classification = Question.objects.create(exam=self.exam, **normalize_question({
            "slot": 1, "kind": "matching", "points": 2,
            "stem": "Classify each item.",
            "options": ["System software", "Application software"],
            "answer_items": "OS => System software\nSpreadsheet => Application software\n"
                            "Backup => System software\nEditor => Application software",
            "matching_rule": "classification_2_of_4",
        }))
        self.ordering = Question.objects.create(exam=self.exam, **normalize_question({
            "slot": 2, "kind": "ordering", "points": 2,
            "stem": "Put the stages in order.",
            "options": ["A", "B", "C", "D"],
            "answer_items": "D\nC\nB\nA", "ordering_rule": "paired_2_of_4",
        }))

    def test_scores_and_accepts_reused_matching_categories(self):
        matching = self.classification
        self.assertEqual(matching.interaction["answers"], [0, 1, 0, 1])
        for answer, expected in ((["0", "1", "0", "1"], 2),
                                 (["0", "0", "0", "1"], 1),
                                 (["0", "0", "1", "1"], 1),
                                 (["1", "0", "0", "1"], 1),
                                 (["1", "0", "1", "1"], 0)):
            self.assertEqual(grade_structured(matching, answer)["score"], expected)
        request = RequestFactory().post("/exam/save/", {
            f"q_{matching.pk}_{index}": value
            for index, value in enumerate(["0", "1", "0", "1"])
        })
        self.assertEqual(_read_answers(request, [matching])[str(matching.pk)], ["0", "1", "0", "1"])

        ordering = self.ordering
        for answer, expected in ((["3", "2", "1", "0"], 2),
                                 (["3", "2", "0", "1"], 1),
                                 (["2", "3", "1", "0"], 1),
                                 (["2", "3", "0", "1"], 0)):
            self.assertEqual(grade_structured(ordering, answer)["score"], expected)

    def test_keys_survive_validation_and_draft_editor(self):
        self.assertEqual(validate_stored_questions(self.exam)[1:], (2, 4))
        for question in (self.classification, self.ordering):
            form = FixedQuestionForm(instance=question, data={
                "slot": question.slot, "kind": question.kind, "grading_mode": "ai",
                "points": question.points, "stem": question.stem,
                "answer_items": ("OS => System software\nSpreadsheet => Application software\n"
                                 "Backup => System software\nEditor => Application software"
                                 if question.kind == "matching" else "D\nC\nB\nA"),
            })
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
        self.assertEqual(validate_stored_questions(self.exam)[1:], (2, 4))
        self.classification.refresh_from_db()
        self.ordering.refresh_from_db()
        self.assertEqual(self.classification.interaction["scoring_rule"], "classification_2_of_4")
        self.assertEqual(self.ordering.interaction["scoring_rule"], "paired_2_of_4")
