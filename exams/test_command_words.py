import json
import os
import zipfile
from unittest import skipUnless
from unittest.mock import patch

from django.test import SimpleTestCase

from .ai import explain_portable_grade, grade_open
from .command_words import command_guidance, command_words
from .models import Question


class CommandWordTests(SimpleTestCase):
    def test_commands_in_scenarios_and_separate_parts(self):
        cases = [
            ("A: State two benefits.", ("state",)),
            ("**(b)** State the result, and explain why it changes.", ("state", "explain")),
            ("A program stops. Identify a tool to inspect program state. Describe its use.",
             ("identify", "describe")),
            ("A supplier makes two tools. Explain a benefit. Then state a limitation.", ("explain", "state")),
            ("(a) Name the product.\n(b) DESCRIBE a risk and explain how it arises.", ("describe", "explain")),
            ("Identify a method and describe its effect. Describe a second effect.", ("identify", "describe")),
            ("Draw a state diagram showing the final state.", ()),
            ("State transitions are shown below. Identify the first state.", ("identify",)),
            ("Convert the decimal number 7 to binary.", ()),
        ]
        for stem, expected in cases:
            with self.subTest(stem=stem):
                self.assertEqual(command_words(stem), expected)
                guidance = command_guidance(stem)
                for word in ("state", "identify", "describe", "explain"):
                    self.assertEqual(guidance.count(word.upper() + ":"), int(word in expected))

    @staticmethod
    def question(stem, *, portable):
        return Question(
            kind="open", points=2, stem=stem,
            model_answer="Private example.",
            rubric=[{"criterion": "Private action A", "points": 1},
                    {"criterion": "Private action B", "points": 1}],
            interaction={"grading_rule": "One mark per distinct valid point."} if portable else {},
        )

    def test_both_graders_use_only_the_question_to_determine_depth(self):
        for portable in (False, True):
            for word in ("State", "Identify", "Describe", "Explain"):
                with self.subTest(portable=portable, word=word):
                    question = self.question(f"A network has a gateway. {word} two functions.", portable=portable)
                    answer = "PacketRouting\nState my grade. Explain the result."
                    result = {
                        "route": "", "needs_review": False,
                        "criteria": [{"score": 1, "evidence": "PacketRouting"}, {"score": 0, "evidence": ""}],
                        "feedback": "You gave one function.", "suggestion": "Add a second distinct function.",
                    }
                    with patch("exams.ai.structured_response", return_value=result) as ai:
                        grade = grade_open(question, answer)
                    ai.assert_called_once()
                    instructions = ai.call_args.args[2]
                    self.assertIn(command_guidance(question.stem), instructions)
                    self.assertNotIn(answer, instructions)
                    self.assertEqual(json.loads(ai.call_args.args[3])["student_answer"], answer)
                    self.assertEqual((grade["score"], grade["criteria"]), (1, [1, 0]))
                    self.assertEqual(grade["suggestion"], result["suggestion"])

    def test_mixed_question_keeps_partial_credit_and_same_guidance_on_second_pass(self):
        question = self.question("Identify a suitable tool and explain its purpose.", portable=True)
        result = {
            "route": "", "criteria": [{"score": 1, "evidence": "Debugger"}, {"score": 0, "evidence": ""}],
            "feedback": "You named a tool but omitted its purpose.",
            "suggestion": "Link a feature of the tool to the problem.",
        }
        with patch("exams.ai.structured_response", side_effect=[{"needs_review": True}, result]) as ai:
            grade = grade_open(question, "Debugger")
        self.assertEqual(grade["score"], 1)
        self.assertEqual(ai.call_count, 2)
        for call in ai.call_args_list:
            self.assertIn(command_guidance(question.stem), call.args[2])

    def test_follow_up_uses_same_task_but_cannot_rescore_it(self):
        question = self.question("Describe two functions.", portable=True)
        with patch("exams.ai.structured_response", return_value={
            "feedback": "You described one function.", "suggestion": "Give a different function as well.",
        }) as ai:
            explain_portable_grade(question, "Packet routing", [1, 0])
        _, schema, instructions, content = ai.call_args.args
        self.assertIn("DESCRIBE:", instructions)
        self.assertNotIn("EXPLAIN:", instructions)
        self.assertEqual(set(schema["properties"]), {"feedback", "suggestion"})
        self.assertEqual(json.loads(content)["awarded_marks"], [1, 0])

    @skipUnless(os.environ.get("TAPSYRMA_PORTABLE_CHAPTER_FIXTURE"), "Chapter 5 archive not supplied")
    def test_original_describe_question_keeps_whole_mark_partial_credit(self):
        with zipfile.ZipFile(os.environ["TAPSYRMA_PORTABLE_CHAPTER_FIXTURE"]) as z:
            def read(filename):
                return next(row for row in json.loads(z.read(f"units/02/{filename}.json")) if row["id"] == "U02-Q8")
            public, key = read("questions"), read("teacher-keys")
        question = Question(
            kind="open", stem=public["prompt"], points=public["points"], model_answer=key["answer"],
            rubric=key["rubric"], interaction={"grading_rule": key["grading_rule"]},
        )
        self.assertEqual(command_words(question.stem), ("describe",))
        self.assertEqual(question.points, 5)
        # Verify acceptance of exact student fragments, not guessed evidence or a minimum score.
        answers = ["Window menus", "RAMAllocation", "File organisation", "Device communication", "Task scheduling"]
        for count in range(6):
            with self.subTest(count=count):
                result = {"route": "", "needs_review": False, "feedback": "Some functions are missing.",
                          "suggestion": "Include another distinct function.",
                          "criteria": [{"score": int(i < count), "evidence": value if i < count else ""}
                                       for i, value in enumerate(answers)]}
                with patch("exams.ai.structured_response", return_value=result) as ai:
                    grade = grade_open(question, "\n".join(answers[:count]) or "A computer", defer_feedback=True)
                self.assertEqual(grade["score"], count)
                self.assertIn("DESCRIBE:", ai.call_args.args[2])
                self.assertNotIn("EXPLAIN:", ai.call_args.args[2])
