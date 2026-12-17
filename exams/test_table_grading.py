from unittest.mock import patch

from django.test import SimpleTestCase

from .grading import grade_open
from .models import Question
from .regrade import _fresh_grade
from .table_grading import table_scores


class TableGradingTests(SimpleTestCase):
    def test_follow_through_and_independent_recovery(self):
        marks = [{"answers": [128], "base": 2},
                 {"answers": [32], "base": 2, "follow": [1, "lsr", 2]},
                 {"answers": [47], "base": 2, "follow": [2, "xor", 15]},
                 {"answers": [175], "base": 2, "follow": [3, "or", 128]}]
        self.assertEqual(table_scores(marks, ["01000000", "00010000", "00011111", "10011111"]), [0, 1, 1, 1])
        self.assertEqual(table_scores(marks, ["", "0010 0000", "not bits", "10101111"]), [0, 1, 0, 1])
        self.assertEqual(table_scores(marks, ["", "", "", ""]), [0, 0, 0, 0])
        sums = [{"answers": [8]}, {"answers": [1]}, {"answers": [20], "follow": [1, "add", 12]}]
        self.assertEqual(table_scores(sums, ["9", "1", "21"]), [0, 1, 1])

    def test_grouped_row_and_written_part_are_marked_separately_on_regrade_too(self):
        question = Question(kind="open", points=2,
            interaction={"response_layout": "open_parts_v1", "parts": [
                {"key": "a1", "cell": True, "multiline": False},
                {"key": "a2", "cell": True, "multiline": False},
                {"key": "b", "multiline": True}]},
            portable_data={"table_marks": [{"answers": [["direct", "direct addressing"], 27]}]},
            rubric=[{"criterion": "Both entries correct", "points": 1},
                    {"criterion": "Correct explanation", "points": 1}])
        answer = {"a1": "Direct", "a2": "26", "b": "My explanation."}
        with patch("exams.table_grading.grade_prose", return_value={
                "criteria": [1], "score": 1, "explanation": "Correct."}) as mark:
            for grader in (grade_open, _fresh_grade):
                grade = grader(question, answer)
                self.assertEqual((grade["score"], grade["criteria"]), (1, [0, 1]))
                prose, text = mark.call_args.args
                self.assertEqual((prose.points, prose.rubric), (1, question.rubric[1:]))
                self.assertEqual(text, {"a1": "", "a2": "", "b": "My explanation."})
            mark.reset_mock()
            grade = grade_open(question, {"a1": "DIRECT addressing", "a2": "27", "b": ""})
            self.assertEqual((grade["score"], grade["criteria"]), (1, [1, 0]))
            mark.assert_not_called()
