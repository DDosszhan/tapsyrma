"""Student projection tests. The reviewed package stays outside the codebase."""
import os
from types import SimpleNamespace
from unittest import skipUnless

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from .processor.assets import links
from .processor.importer import read_package
from .processor.presentation import present


def unit_fixture():
    return {
        "meta": {"type": "practice", "images": [], "title": "Lesson", "simulation_ids": [], "marks": 1},
        "position": 2, "form": "", "blocks": [],
        "questions": [{
            "id": "group", "position": 1, "points": 1, "stem": "Question <i>text</i>",
            "parts": [{
                "id": "group:p", "position": 1, "kind": "mcq", "prompt": "Which one?", "points": 1,
                "hint": "Check the units.", "objective_id": "INTERNAL",
                "options": [{"id": "B", "text": "First", "correct": "INTERNAL"}, {"id": "A", "text": "Second"}],
            }],
        }],
        "keys": [{"feedback": "INTERNAL"}],
    }


def render_unit(unit, preview=False, sessions=None):
    chapter = SimpleNamespace(pk=1)
    asset_url, labs = links(chapter, unit, preview)
    independent = unit["meta"]["type"] in ("mastery", "assessment")
    data = present(unit, asset_url, sessions=sessions, preview=preview, independent=independent)
    return render_to_string("courses/processor/unit.html", {
        **data, "preview": preview, "independent": independent, "sessions": sessions or {},
        "meta": unit["meta"], "position": unit["position"], "chapter": chapter, "labs": labs,
        "form": unit["form"], "index_url": "/", "csrf_token": "test",
    })


class ProcessorPresentationTests(SimpleTestCase):
    def test_only_requested_hints_and_option_text_are_delivered(self):
        unit = unit_fixture()
        html = render_unit(unit)
        self.assertNotIn("INTERNAL", html)
        self.assertNotIn("Check the units.", html)
        self.assertIn('data-hint="group:p"', html)
        self.assertLess(html.index('value="B"'), html.index('value="A"'))
        self.assertIn("Check the units.", render_unit(unit, sessions={"group": {"hints": ["group:p"]}}))
        self.assertIn("Check the units.", render_unit(unit, preview=True))
        unit["meta"]["type"] = "mastery"
        self.assertNotIn("Check the units.", render_unit(unit, sessions={"": {"hints": ["group:p"]}}))

    def test_reading_keeps_literal_code_and_escapes_markup(self):
        unit = unit_fixture()
        unit["blocks"] = [
            {"type": "markdown", "markdown": "**Registers**\n\n    01   LDD #012\n    02   JMP <target>"},
            {"type": "markdown", "markdown": "| PC | ACC |\n|--|--|\n| 001 | 0 |"},
            {"type": "reveal", "label": "Try this", "markdown": "<script>unsafe</script>"},
        ]
        html = render_unit(unit)
        self.assertIn("<strong>Registers</strong>", html)
        self.assertIn("01   LDD #012\n02   JMP &lt;target&gt;", html)
        self.assertIn("<td>001</td><td>0</td>", html)
        self.assertIn('<details class="pf-reveal">', html)
        self.assertNotIn("<script>unsafe", html)
        self.assertNotIn("<i>text</i>", html)

    def test_trace_mark_groups_are_private_until_the_result_is_released(self):
        unit = unit_fixture()
        unit["meta"]["type"] = "mastery"
        task = unit["questions"][0]
        task["stem"] = "Start here.\n\n42  END\n\nComplete the trace."
        task["trace"] = {"columns": ["At", "PC"], "initial_row": ["-", 42], "limit": 3}
        task["parts"][0].update(kind="table", prompt="Private group")
        for result in (None, {"pending": True}):
            html = render_unit(unit, sessions={"": {"result": result}})
            self.assertNotIn("Private group", html)
            self.assertNotIn('name="group:p"', html)
            self.assertIn('data-trace="group"', html)
            self.assertIn("<td>-</td><td>42</td>", html)
            self.assertEqual(html.count('aria-label="Step '), 6)
        self.assertIn("Private group", render_unit(unit, sessions={"": {"result": {"pending": False}}}))

    @skipUnless(os.getenv("TAPSYRMA_PROCESSOR_FIXTURE"), "Supply the private Processor Fundamentals archive")
    def test_all_unit_and_retake_views(self):
        _, payload = read_package(os.environ["TAPSYRMA_PROCESSOR_FIXTURE"])
        units = [*payload["units"], payload["retake"]]
        for preview in (False, True):
            html = [render_unit(unit, preview=preview) for unit in units]
            for unit, page in zip(units, html):
                with self.subTest(position=unit["position"], form=unit["form"], preview=preview):
                    self.assertEqual(page.count("data-pf-task="), len(unit["questions"]))
                    self.assertNotIn("accepted_answers", page)
                    if unit["meta"]["type"] in ("mastery", "assessment"):
                        self.assertEqual(page.count("data-pf-work="), 1)
                        self.assertNotIn("data-hint=", page)
                        self.assertNotIn("data-lab=", page)
                    if unit["position"] >= 38:
                        self.assertEqual(page.count("data-trace="), 1)
                        self.assertIn("Program from Question 7", page)
                        expected = 40 * 8 if unit["position"] == 38 else 20 * 7
                        self.assertEqual(page.count('aria-label="Step '), expected)
            all_pages = "".join(html)
            self.assertEqual(all_pages.count("pf-figure"), 56)
            self.assertEqual(all_pages.count('fallback.html" data-interactive-src="'), 36)
            self.assertEqual(all_pages.count("data-scratch="), 7)
            self.assertEqual(all_pages.count("data-pf-task="), 188)
