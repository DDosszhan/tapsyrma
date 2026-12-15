"""Local arithmetic, projection and grader-contract checks. No live model calls."""

import json
import os
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.core.management.base import CommandError
from django.test import SimpleTestCase

from exams.ai import grade_open
from exams.command_words import portable_evidence_guidance
from exams.portable_assessment import _question_rows
from question_engine.grading import grade_structured
from question_engine.interactions import public_controls
from question_engine.marking import score_marking_model, validate_marking_model

from .igcse_questions import adapt_questions, verify_grading_cases
from .igcse_software import read_igcse_software
from .portable_chapter import lesson_question, portable_lessons


def _sample(identifier, points=1, **partial):
    question = {
        "id": identifier, "unit_id": "P01", "type": "short_answer", "max_marks": points,
        "prompt": "State a property.", "source_type": "original", "objective_ids": ["obj"],
        "difficulty": "easy", "command_word": "State",
    }
    key = {
        "question_id": identifier, "hint": "Hint.", "explanatory_feedback": "After submission.",
        "correct_answer": "Private answer", "model_answer": "Private answer", "source_type": "original",
        "accepted_alternatives": ["Alternative wording"], "verified_source_references": [{"source_id": "secret"}],
        "partial_marking": {"max_marks": points, "whole_marks_only": True, "rule": "independent",
                            "deduplicate_equivalent_points": True, **partial},
        "marking_criteria": [{"id": f"c{i}", "marks": 1, "description": f"Private criterion {i}"}
                             for i in range(points)],
    }
    return question, key


def _as_exam_question(item):
    return SimpleNamespace(stem=item.prompt, rubric=item.marking_rows(), model_answer=item.model_answer,
                           points=item.points, image=None, requires_image=False, interaction=item.interaction)


class ProjectionTests(SimpleTestCase):
    def test_only_semantic_marking_rules_enable_calibration(self):
        stem = "Explain how the signal travels."
        for rule in ("One mark per action.", "[]", "{}", '{"partial_marking": null}',
                     '{"partial_marking": {"rule":"independent","semantic_equivalence_allowed":false}}'):
            with self.subTest(rule=rule):
                self.assertEqual(portable_evidence_guidance(stem, rule), "")
        for mode in ("paired", "alternative_route", "category_limited"):
            rule = json.dumps({"partial_marking": {"rule": mode, "semantic_equivalence_allowed": True}})
            self.assertEqual(portable_evidence_guidance(stem, rule), "")

    @patch("exams.ai.structured_response")
    def test_short_process_explanation_keeps_evidence_checks_on_both_passes(self, api):
        question, key = _sample("process", points=2, semantic_equivalence_allowed=True)
        question.update(prompt="Explain the two stages of the process.", command_word="Explain")
        questions, keys = adapt_questions([question], [key])
        item = lesson_question(questions[0], keys[0], 1, 8)
        answer = "Input arrives. Output appears."
        api.side_effect = [
            {"route": "", "needs_review": False, "criteria": [
                {"score": 1, "evidence": "Input arrives"}, {"score": 1, "evidence": "invented"}]},
            {"route": "", "criteria": [
                {"score": 1, "evidence": "Input arrives"}, {"score": 1, "evidence": "Output appears"}]},
        ]
        result = grade_open(_as_exam_question(item), answer, defer_feedback=True)
        self.assertEqual((result["score"], result["grading_version"]), (2, "semantic-portable-v2"))
        self.assertEqual(api.call_count, 2)
        for call in api.call_args_list:
            policy = call.args[2]
            self.assertIn("ordered sequence", policy)
            self.assertNotIn(answer, policy)
            self.assertNotIn("Private", policy)
        self.assertEqual(portable_evidence_guidance("State two stages.", item.interaction["grading_rule"]), "")

    @patch("exams.ai.structured_response")
    def test_description_without_a_name_does_not_earn_a_feature_mark(self, api):
        question, key = _sample("features", points=4, rule="category_limited",
                                semantic_equivalence_allowed=True, explanation_requires_matching_feature=True,
                                groups={"names": {"criteria": ["c0", "c2"], "cap": 2},
                                        "roles": {"criteria": ["c1", "c3"], "cap": 2,
                                                  "requires": {"c1": ["c0"], "c3": ["c2"]}}})
        question.update(prompt="Describe two features and their uses.", command_word="Describe")
        questions, keys = adapt_questions([question], [key])
        item = lesson_question(questions[0], keys[0], 1, 8)
        api.return_value = {"route": "", "needs_review": False, "criteria": [
            {"score": 0, "evidence": ""}, {"score": 1, "evidence": "Makes text easier to read"},
            {"score": 1, "evidence": "Editor"}, {"score": 1, "evidence": "changes code"},
        ]}
        answer = "Makes text easier to read. Editor changes code."
        result = grade_open(_as_exam_question(item), answer, defer_feedback=True)
        self.assertIn("name dependency", api.call_args.args[2])
        self.assertEqual(result["criteria"], [0, 0, 1, 1])
        self.assertEqual(result["score"], 2)

    def test_preserves_question_order_and_joins_both_key_and_option_by_id(self):
        a, first = _sample("one")
        b, second = _sample("two")
        b.update(type="single_choice", options=[{"id": letter, "text": f"Value {letter}"} for letter in "CABD"])
        second.update(correct_answer="A", answer_option_text="Value A", model_answer="Value A")
        questions, keys = adapt_questions([a, b], [second, first])
        self.assertEqual([row["id"] for row in keys], ["one", "two"])
        self.assertEqual(questions[1]["option_ids"], list("CABD"))
        self.assertEqual(keys[1]["answer"], 2)
        self.assertEqual(keys[1]["original"], second)
        self.assertNotIn("Private answer", str(questions))
        self.assertNotIn("accepted_alternatives", str(questions))
        with self.assertRaises(CommandError):
            adapt_questions([a, b], [first, first])
        second["correct_answer"] = "missing"
        with self.assertRaises(CommandError):
            adapt_questions([b], [second])

    @patch("exams.ai.structured_response")
    def test_short_answers_accept_evidence_and_keep_provenance_out_of_grading(self, api):
        question, teacher = _sample("one", points=2)
        questions, keys = adapt_questions([question], [teacher])
        item = lesson_question(questions[0], keys[0], 1, 8)
        self.assertEqual(item.kind, "open")
        api.return_value = {"needs_review": False, "route": "", "criteria": [
            {"score": 1, "evidence": "Alternative wording"}, {"score": 0, "evidence": ""},
        ]}
        result = grade_open(_as_exam_question(item), "Alternative wording", defer_feedback=True)
        self.assertEqual(result["score"], 1)
        payload = json.loads(api.call_args.args[3])
        self.assertIn("Alternative wording", payload["grading_rule"])
        self.assertNotIn("secret", str(payload))
        self.assertNotIn("Private", str(result))

    def test_evidence_may_support_an_explanation_after_a_names_cap(self):
        model = {"type": "category_caps", "overall_cap": 2, "groups": [
            {"id": "names", "criterion_indexes": [0, 1], "cap": 1},
            {"id": "details", "criterion_indexes": [2], "cap": 1}],
            "dependencies": [{"criterion_index": 2, "requires": [1]}]}
        rubric = [{"criterion": str(i), "points": 1} for i in range(3)]
        self.assertEqual(score_marking_model(model, rubric, 2, [1, 1, 1]), [1, 0, 0])
        model["dependency_basis"] = "evidence"
        self.assertEqual(score_marking_model(model, rubric, 2, [1, 1, 1]), [1, 0, 1])
        self.assertEqual(score_marking_model(model, rubric, 2, [1, 0, 1]), [1, 0, 0])
        model["dependency_basis"] = "unknown"
        with self.assertRaises(ValueError):
            validate_marking_model(model, rubric, 2)

    def test_one_sided_cap_exempts_shared_evidence_or_both_sides(self):
        question, teacher = _sample("compare", 4, rule="category_limited", cap_if_only_one_translator=2,
                                    comparison_sides={"c0": "a", "c1": "a", "c2": "a", "c3": "b", "c4": "shared"})
        teacher["marking_criteria"].append({"id": "c4", "marks": 1, "description": "Common property"})
        _, keys = adapt_questions([question], [teacher])
        model, rubric = keys[0]["marking_model"], keys[0]["rubric"]
        for evidence, expected in (([1, 1, 1, 0, 0], 2), ([1, 1, 1, 0, 1], 4), ([1, 1, 1, 1, 0], 4)):
            self.assertEqual(sum(score_marking_model(model, rubric, 4, evidence)), expected)
        model["single_side_cap"]["sides"].pop()
        with self.assertRaises(ValueError):
            validate_marking_model(model, rubric, 4)

    def test_alternatives_do_not_stack(self):
        question, teacher = _sample("choice", 2, rule="alternative_route", routes=["a", "b"],
                                    choice_marks=0, all_credited_points_must_support_chosen_route=True)
        _, keys = adapt_questions([question], [teacher])
        model, rubric = keys[0]["marking_model"], keys[0]["rubric"]
        self.assertEqual(sum(score_marking_model(model, rubric, 2, [0, 0, 1, 1], route="b")), 2)
        self.assertEqual(sum(score_marking_model(model, rubric, 2, [0] * 4, route="a")), 0)
        with self.assertRaises(ValueError):
            score_marking_model(model, rubric, 2, [1, 0, 1, 0], route="a")


@skipUnless(os.environ.get("TAPSYRMA_IGCSE_CHAPTER_FIXTURE"), "IGCSE Chapter 4 archive not supplied")
class GradingArchiveTests(SimpleTestCase):
    @patch("exams.ai.structured_response", side_effect=AssertionError("No API calls allowed"))
    def test_reviewed_archive(self, api):
        package = read_igcse_software(os.environ["TAPSYRMA_IGCSE_CHAPTER_FIXTURE"])
        self.assertEqual(len(package.acceptance_tests), 104)
        self.assertEqual(package.report["local_checks"],
                         {"evidence": 52, "objective": 6, "verified": 56, "semantic_pending": 48})
        questions = [question for _, rows in portable_lessons(package) for question in rows]
        self.assertEqual((len(questions), sum(q.points for q in questions)), (159, 319))
        by_id = {q.question_id: q for q in questions}
        cloze = by_id["IG0478-C04-P06-Q08"]
        original = cloze.metadata["portable_key"]["original"]
        variants = original["partial_marking"]["blank_alternatives"]
        bank = cloze.metadata["portable_question"]["original"]["word_bank"]
        for terms in variants.values():
            for term in terms:
                if term not in bank:
                    self.assertNotIn(term, str(public_controls(cloze)))
        self.assertIn("Word bank", cloze.stem)
        response = [(variants.get(item["id"]) or [original["correct_answer"][item["id"]]])[0].upper()
                    for item in cloze.metadata["portable_question"]["original"]["blanks"]]
        self.assertEqual(grade_structured(cloze, response)["score"], 6)
        ide = by_id["IG0478-C04-P07-Q09"]
        evidence = [1, 0] * 4 + [1, 1, 1, 1]
        self.assertEqual(sum(score_marking_model(ide.interaction["marking_model"], ide.rubric, 6, evidence)), 6)
        assessment = package.units[-1]
        rows, count, marks = _question_rows(assessment.questions, assessment.keys)
        self.assertEqual((count, marks), (19, 35))
        self.assertEqual(sum(row["correct_option"] is not None for row in rows), 1)
        self.assertTrue(all(q["hint"] == "" for q in assessment.questions))
        self.assertFalse(any(q.metadata["portable_question"]["hint"] for q in questions if "-M" in q.question_id))
        case = next(case for case in package.acceptance_tests if "reference_evidence" in case)
        with self.assertRaises(CommandError):
            verify_grading_cases(package.units, [{**case, "reference_evidence": ["nonexistent"]}])
        api.assert_not_called()
