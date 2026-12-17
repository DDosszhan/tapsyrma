import json
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import RequestFactory, SimpleTestCase, TestCase

from .ai import ManualReviewRequired, grade_open
from .fixed_questions import normalize_question, validate_stored_questions
from .models import Exam, Question
from .part_answers import format_parts_answer
from .views import _read_answers


class OpenPartsTests(SimpleTestCase):
    def setUp(self):
        self.source = {
            "slot": 1, "kind": "open", "points": 2,
            "stem": "(a) Calculate the value.\n(b) Explain the result.",
            "model_answer": "(a) 10101010\n(b) The reason.",
            "rubric": [{"criterion": "Correct value", "points": 1},
                       {"criterion": "Correct explanation", "points": 1}],
            "response_layout": "open_parts_v1",
            "response_parts": [{"key": "a", "multiline": False},
                               {"key": "b", "multiline": True}],
        }
        self.question = Question(id=42, **normalize_question(self.source))
        self.factory = RequestFactory()

    def test_parts_save_and_grade_with_student_evidence(self):
        request = self.factory.post("/exam/save/", {
            "q_42_part_a": " 10101010 ", "q_42_part_b": " The reason. ",
        })
        answer = _read_answers(request, [self.question])["42"]
        self.assertEqual(answer, {"a": "10101010", "b": "The reason."})
        self.assertEqual(format_parts_answer(answer, self.question),
                         "(a) 10101010\n(b) The reason.")

        result = {"criteria": [{"score": 1, "evidence": "10101010"},
                               {"score": 1, "evidence": "The reason."}],
                  "needs_review": False, "review_reason": "", "feedback": "", "suggestion": ""}
        with patch("exams.ai.structured_response", return_value=result) as model:
            grade = grade_open(self.question, answer)
        self.assertEqual(grade["score"], 2)
        self.assertEqual(json.loads(model.call_args.args[3])["student_answer"],
                         "(a) 10101010\n(b) The reason.")
        self.assertEqual(_read_answers(self.factory.post("/exam/save/", {}),
                                       [self.question])["42"], "")
        self.assertEqual(format_parts_answer("old free text", self.question), "old free text")

    def test_parts_and_post_shape_are_validated(self):
        for changes in (
            {"response_parts": []},
            {"response_parts": [{"key": "a", "multiline": False},
                                {"key": "c", "multiline": True}]},
            {"response_parts": [{"key": "a", "multiline": "false"},
                                {"key": "b", "multiline": True}]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                normalize_question({**self.source, **changes})
        for data in (
            {"q_42_part_c": "extra"},
            {"q_42": "old form"},
            {"q_42_part_a": ["one", "two"]},
            {"q_42_part_a": "a" * 501},
            {"q_42_part_a": "line 1\nline 2"},
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                _read_answers(self.factory.post("/exam/save/", data), [self.question])
        with self.assertRaises(ManualReviewRequired):
            grade_open(self.question, {"a": "10101010", "b": 12})

    def test_table_cells_and_written_answer_keep_partial_work_and_leading_zeros(self):
        source = {
            **self.source,
            "stem": "(a) Complete the table.\n|Step|ACC|\n|---|---|\n|1|___|\n|2|___|\n(b) Explain.",
            "response_parts": [{"key": "a1", "multiline": False, "cell": True},
                               {"key": "a2", "multiline": False, "cell": True},
                               {"key": "b", "multiline": True}],
        }
        question = Question(id=42, **normalize_question(source))
        request = self.factory.post("/", {"q_42_part_a2": "00001111", "q_42_part_b": "A shift."})
        answer = _read_answers(request, [question])["42"]
        self.assertEqual(answer, {"a1": "", "a2": "00001111", "b": "A shift."})
        self.assertEqual(format_parts_answer(answer, question), "(a1) (blank)\n(a2) 00001111\n(b) A shift.")
        self.assertEqual(_read_answers(self.factory.post("/", {}), [question])["42"], "")
        for stem in (source["stem"].replace("|2|___|", "|2|10|"),
                     source["stem"].replace("|---|---|", "|---|XX|"),
                     source["stem"].replace("|2|___|", "___"),
                     source["stem"].replace("|2|___|\n(b) Explain.", "(b) Explain.\n|2|___|")):
            with self.subTest(stem=stem), self.assertRaises(ValidationError):
                normalize_question({**source, "stem": stem})


class StoredOpenPartsTests(TestCase):
    def test_saved_layout_round_trips_through_publication_validation(self):
        exam = Exam.objects.create(title="Draft", subject="Computer Science", grade=10,
                                   mode=Exam.Mode.FIXED, question_count=1, total_points=2)
        row = normalize_question({
            "slot": 1, "kind": "open", "points": 2,
            "stem": "(a) Calculate.\n(b) Explain.",
            "response_layout": "open_parts_v1",
            "response_parts": [{"key": "a", "multiline": False},
                               {"key": "b", "multiline": True}],
        })
        Question.objects.create(exam=exam, **row)
        _, count, points = validate_stored_questions(exam)
        self.assertEqual((count, points), (1, 2))
