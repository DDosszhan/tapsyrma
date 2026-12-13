from types import SimpleNamespace

from django.http import QueryDict
from django.test import SimpleTestCase

from question_engine import (
    grade_structured,
    public_controls,
    read_structured_answer,
    structured_answer_rows,
    structured_rubric,
    validate_structured_question,
)


def question(kind, points, interaction, stem="Complete the question."):
    item = SimpleNamespace(kind=kind, points=points, stem=stem, interaction=interaction, options=[])
    validate_structured_question(item)
    item.rubric = structured_rubric(item)
    return item


class NewStructuredInteractionTests(SimpleTestCase):
    def test_completing_table_admits_only_blank_cells_and_awards_partial_credit(self):
        data = {
            "headers": ["Register", "Value"],
            "rows": [["ACC", None], ["IX", None]],
            "answers": [["7", "007"], ["8"]],
        }
        for kind in ("table_completion", "trace_table"):
            with self.subTest(kind=kind):
                item = question(kind, 2, data)
                self.assertNotIn("answers", public_controls(item))
                values = read_structured_answer(QueryDict("q_4_0=007&q_4_1=9"), item, prefix="q_4")
                self.assertEqual(grade_structured(item, values)["criteria"], [1, 0])
                self.assertEqual(structured_answer_rows(item, values), [("Row 1, Value", "007"), ("Row 2, Value", "9")])
                with self.assertRaises(ValueError):
                    read_structured_answer(QueryDict("q_4_2=99"), item, prefix="q_4")
                decimal_item = question(kind, 2, {**data, "answers": [[".5", "0.5"], ["5"]]})
                self.assertEqual(grade_structured(decimal_item, ["5", ".5"])["criteria"], [0, 0])
                self.assertEqual(grade_structured(decimal_item, [".5", "5"])["criteria"], [1, 1])

    def test_diagram_labelling_uses_declared_synonyms_and_requires_unique_labels(self):
        data = {"labels": ["A", "B"], "answers": [["control unit", "CU"], ["ALU"]]}
        item = question("diagram_labelling", 2, data)
        self.assertEqual(grade_structured(item, ["cu", "alu."])["score"], 2)
        with self.assertRaises(ValueError):
            question("diagram_labelling", 2, {**data, "labels": ["A", " a "]})

    def test_code_completion_preserves_case_and_operators(self):
        data = {"answers": [["result"], ["x == 0", "x==0"]]}
        item = question("code_completion", 2, data, "[[1]] = [[2]]")
        self.assertEqual(grade_structured(item, ["Result", "x==0"])["criteria"], [0, 1])
        self.assertEqual(grade_structured(item, ["result", "x = 0"])["criteria"], [1, 0])
        with self.assertRaises(ValueError):
            question("code_completion", 2, data, "[[2]] = [[1]]")
