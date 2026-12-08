"""Open answers with subparts keep each field visible and recover saved text."""

from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import SimpleTestCase


class OpenPartsFrontendTests(SimpleTestCase):
    def test_preview_restores_each_part_and_handles_blank_answer(self):
        exam = SimpleNamespace(title="FA4", total_points=5, duration_minutes=25,
                               student_instructions="", reference_text="")
        question = SimpleNamespace(
            id=21, pk=21, kind="open", points=5, image=None, options=[],
            stem="(a) Shift.\n\n(b) Explain.",
            interaction={"response_layout": "open_parts_v1", "parts": [
                {"key": "a", "multiline": False}, {"key": "b", "multiline": True},
            ]},
        )
        attempt = SimpleNamespace(invitation=SimpleNamespace(
            exam=exam, student=SimpleNamespace(name="Student")))
        context = {"attempt": attempt, "questions": [question], "preview": True}
        html = render_to_string("exams/attempt.html", {
            **context, "answers": {"21": {"a": "10101010", "b": "The shifted bit wraps."}},
        })
        self.assertIn('data-open-parts-answer="1"', html)
        self.assertIn('name="q_21_part_a" value="10101010"', html)
        self.assertIn('name="q_21_part_b"', html)
        self.assertIn('The shifted bit wraps.', html)
        self.assertNotIn('name="q_21"', html)

        blank = render_to_string("exams/attempt.html", {**context, "answers": {"21": ""}})
        self.assertIn('name="q_21_part_a" value=""', blank)
        self.assertIn('name="q_21_part_b"', blank)
