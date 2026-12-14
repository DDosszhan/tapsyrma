import json
import os
import zipfile
from pathlib import PurePosixPath
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.http import QueryDict
from django.test import SimpleTestCase

from exams.ai import ManualReviewRequired, grade_open

from .grading import grade_structured
from .interactions import public_controls, read_structured_answer, structured_rubric, validate_structured_question
from .marking import score_marking_model, validate_marking_model


# The supplied report contains descriptions and expected marks, not literal responses
# or criterion marks. These masks represent the positive evidence in each description.
ACCEPTANCE_EVIDENCE = {
    ("U09-V2-Q02", "three valid memory points, zero process"): [([1, 1, 1, 0, 0, 0], None)],
    ("U09-V2-Q02", "three memory and three process points"): [([1, 1, 1, 1, 1, 1], None)],
    ("U09-V2-Q11", "two valid benefits, only one matched expansion"): [([1, 1, 1, 0], None)],
    ("U18-V2-Q03", "translator name only"): [([0, 0, 0, 0, 0, 0], "interpreter")],
    ("U18-V2-Q03", "three valid justifications for either consistent route"): [
        ([1, 1, 1, 0, 0, 0], "interpreter"), ([0, 0, 0, 1, 1, 1], "compiler"),
    ],
    ("U20-V2-Q07", "valid benefit, missing explanation, valid compatibility condition"): [([1, 0, 1], None)],
    ("U20-V2-Q09", "two distinct benefits, one linked explanation"): [([1, 1, 1, 0], None)],
    ("U20-V2-Q12", "two valid debugger names, no contextual explanation"): [([1, 0, 1, 0], None)],
}


def _rubric(size):
    return [{"points": 1, "criterion": f"Teacher-only criterion {index}"} for index in range(size)]


def _structured(kind, points, interaction, options):
    question = SimpleNamespace(kind=kind, points=points, interaction=interaction, options=options, stem="")
    question.rubric = structured_rubric(question)
    return question


class PortableMarkingTests(SimpleTestCase):
    def test_cap_dependency_and_full_marks_are_enforced(self):
        model = {
            "type": "category_caps", "overall_cap": 3,
            "groups": [{"id": "pair", "criterion_indexes": [0, 1], "cap": 2},
                       {"id": "compatibility", "criterion_indexes": [2, 3], "cap": 1}],
            "dependencies": [{"criterion_index": 1, "requires": [0]}],
        }
        self.assertEqual(score_marking_model(model, _rubric(4), 3, [0, 1, 1, 1]), [0, 0, 1, 0])
        self.assertEqual(score_marking_model(model, _rubric(4), 3, [1, 1, 1, 1]), [1, 1, 1, 0])
        broken = {**model, "dependencies": [{"criterion_index": 1, "requires": [1]}]}
        with self.assertRaisesRegex(ValueError, "earlier criteria"):
            validate_marking_model(broken, _rubric(4), 3)

    def test_scaled_matching_accepts_partial_and_reusable_matching_allows_repeat(self):
        scale = _structured("matching", 4, {
            "left": ["I", "II", "III", "IV", "V"], "answers": [1, 4, 3, 2, 0],
            "scoring_rule": "score_lookup", "correct_count_to_marks": [0, 1, 2, 3, 3, 4],
        }, list("ABCDE"))
        validate_structured_question(scale)
        self.assertEqual(grade_structured(scale, ["1", "4", "3", "2", ""])["score"], 3)
        with self.assertRaisesRegex(ValueError, "repeated or invalid"):
            grade_structured(scale, ["1", "4", "3", "2", "2"])
        self.assertFalse(public_controls(scale)["repeatable_matching"])
        scale.interaction["correct_count_to_marks"][3] = 4
        with self.assertRaisesRegex(ValueError, "scale"):
            validate_structured_question(scale)

        reuse = _structured("matching", 3, {
            "left": ["I", "II", "III"], "answers": [0, 0, 1], "scoring_rule": "reusable_per_match",
        }, ["Group A", "Group B"])
        validate_structured_question(reuse)
        response = read_structured_answer(QueryDict("q_0=0&q_1=0&q_2=1"), reuse, prefix="q")
        self.assertEqual(grade_structured(reuse, response)["score"], 3)
        self.assertTrue(public_controls(reuse)["repeatable_matching"])
        self.assertNotIn("answers", public_controls(reuse))

    @patch("exams.ai.structured_response")
    def test_semantic_adapter_caps_evidence_and_returns_no_teacher_key(self, api):
        rubric = _rubric(4)
        interaction = {
            "grading_rule": "Award a mark for each benefit and each corresponding explanation.",
            "marking_model": {"type": "paired", "pairs": 2, "marks_per_pair": 2,
                              "explanation_requires_benefit": True},
        }
        question = SimpleNamespace(stem="Explain two benefits.", points=4, image=False, requires_image=False,
                                   rubric=rubric, model_answer="private model answer", interaction=interaction)
        api.return_value = {"needs_review": False, "route": "", "criteria": [
            {"score": 0, "evidence": ""}, {"score": 1, "evidence": "other words"},
            {"score": 1, "evidence": "less testing"}, {"score": 1, "evidence": "already verified"},
        ]}
        # Lessons can publish the valid mark before preparing an explanation of the adjusted total.
        result = grade_open(question, "other words; less testing because the library is already verified",
                            defer_feedback=True)
        self.assertEqual((result["score"], result["criteria"]), (2, [0, 0, 1, 1]))
        self.assertEqual((result["feedback"], result["suggestion"]), ("", ""))
        self.assertNotIn("Teacher-only", str(result))
        self.assertNotIn("private model answer", str(result))
        api.return_value["criteria"][3]["evidence"] = "answer fragment not present"
        with self.assertRaises(ManualReviewRequired):
            grade_open(question, "other words; less testing because the library is already verified")

    @patch("exams.ai.structured_response")
    def test_contradictory_routes_and_unknown_models_are_rejected(self, api):
        question = SimpleNamespace(stem="Choose a route.", points=1, image=False, requires_image=False,
                                   rubric=_rubric(2), model_answer="private model answer", interaction={
            "grading_rule": "Select one route.",
            "marking_model": {"type": "alternative_routes", "overall_cap": 1, "routes": [
                {"id": "one", "criterion_indexes": [0], "cap": 1},
                {"id": "two", "criterion_indexes": [1], "cap": 1},
            ]},
        })
        api.return_value = {"needs_review": False, "route": "one", "criteria": [
            {"score": 1, "evidence": "first reason"}, {"score": 1, "evidence": "second reason"},
        ]}
        with self.assertRaises(ManualReviewRequired):
            grade_open(question, "first reason and second reason")
        api.reset_mock()
        question.interaction["marking_model"]["type"] = "unknown"
        with self.assertRaises(ManualReviewRequired):
            grade_open(question, "first reason and second reason")
        api.assert_not_called()

    @patch("exams.ai.structured_response")
    def test_independent_mark_for_an_uncertain_alternative(self, api):
        question = SimpleNamespace(
            stem="Explain two benefits.", points=2, image=False, requires_image=False,
            rubric=_rubric(2), model_answer="Private example",
            interaction={"grading_rule": "Escalate uncertain alternatives to teacher review."},
        )
        api.side_effect = [
            {"needs_review": True, "route": "", "criteria": [
                {"score": 1, "evidence": "reused"}, {"score": 1, "evidence": "testing"}]},
            {"route": "", "feedback": "You explained prior testing but repeated that reason.",
             "suggestion": "Explain a separate benefit for the developer.", "criteria": [
                {"score": 1, "evidence": "already tested"}, {"score": 0, "evidence": ""}]},
        ]
        grade = grade_open(question, "The reused component is already tested. More testing.")
        self.assertEqual(grade["criteria"], [1, 0])
        self.assertEqual(grade["score"], 1)
        self.assertNotIn("review_pending", grade)
        initial, independent = api.call_args_list
        self.assertEqual(initial.args[3], independent.args[3])
        self.assertNotIn("needs_review", independent.args[1]["properties"])
        self.assertIn("independent", independent.args[2])

    @patch("exams.ai.structured_response")
    def test_wrong_quote_is_rechecked_without_giving_an_unearned_mark(self, api):
        question = SimpleNamespace(stem="Explain the process.", points=1, image=False, requires_image=False,
                                   rubric=_rubric(1), model_answer="Private example",
                                   interaction={"grading_rule": "Credit a clear explanation."})
        api.side_effect = [
            {"needs_review": False, "route": "", "criteria": [{"score": 1, "evidence": "absent quote"}]},
            {"route": "", "feedback": "A label alone does not describe what happens.",
             "suggestion": "Describe the stages of the process in order.",
             "criteria": [{"score": 0, "evidence": ""}]},
        ]
        grade = grade_open(question, "A label")
        self.assertEqual(grade["score"], 0)
        self.assertNotIn("review_pending", grade)
        self.assertEqual(api.call_count, 2)


@skipUnless(os.environ.get("TAPSYRMA_PORTABLE_CHAPTER_FIXTURE"), "Chapter 5 archive not supplied")
class ArchiveGradingAcceptanceTests(SimpleTestCase):
    def test_supplied_grading_acceptance_report(self):
        with zipfile.ZipFile(os.environ["TAPSYRMA_PORTABLE_CHAPTER_FIXTURE"]) as archive:
            def read_json(path):
                return json.loads(archive.read(str(path)))

            chapter = read_json("chapter.json")
            report = read_json("reports/grading-acceptance-tests.json")
            questions = {}
            for unit in chapter["units"]:
                path = PurePosixPath(unit["path"])
                public = {question["id"]: question for question in read_json(path / "questions.json")}
                for key in read_json(path / "teacher-keys.json"):
                    questions[key["id"]] = (public[key["id"]], key)

        self.assertEqual(len(report["cases"]), len(ACCEPTANCE_EVIDENCE) + 1)
        visited = set()
        for case in report["cases"]:
            identifier = case["id"], case["description"]
            self.assertNotIn(identifier, visited)
            visited.add(identifier)
            question, key = questions[case["id"]]
            with self.subTest(question=case["id"], scenario=case["description"]):
                if identifier == ("U17-Q14", "four correct matches out of five"):
                    model = key["marking_model"]
                    order = [ord(row["criterion"].split("-")[1]) - ord("A") for row in key["rubric"]]
                    adapter = _structured("matching", question["points"], {
                        "left": [str(index) for index in range(len(order))], "answers": order,
                        "scoring_rule": "score_lookup", "correct_count_to_marks": model["correct_count_to_marks"],
                    }, list("ABCDE"))
                    validate_structured_question(adapter)
                    result = grade_structured(adapter, [str(index) for index in order[:-1]] + [""])
                    self.assertEqual(result["score"], case["expected"])
                else:
                    for marks, route in ACCEPTANCE_EVIDENCE[identifier]:
                        awarded = score_marking_model(key["marking_model"], key["rubric"], question["points"],
                                                      marks, route=route)
                        self.assertEqual(sum(awarded), case["expected"])
