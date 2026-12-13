from django.template.loader import render_to_string
from django.test import SimpleTestCase

from courses.simulations import simulation_catalog, validate_simulation


class SimulationTests(SimpleTestCase):
    def test_catalog_and_lesson_blocks_share_approved_widgets(self):
        catalog = simulation_catalog()
        rendered = render_to_string("courses/_content_blocks.html", {
            "display_blocks": [
                {"type": "simulation", "name": "disk_defragmentation", "params": {}},
                {"type": "simulation", "name": "binary_converter", "params": {"bits": 4, "value": 3}},
                {"type": "simulation", "name": "logic_gates", "params": {"gate": "NOT", "a": True}},
                {"type": "simulation", "name": "translator_flow", "params": {"mode": "hybrid"}},
            ],
        })
        self.assertEqual(len(catalog), 4)
        for entry in catalog:
            with self.subTest(simulation=entry["name"]):
                self.assertIn(f'data-simulation="{entry["name"]}"', rendered)
        self.assertIn('data-bits="4" data-value="3"', rendered)
        self.assertIn('<option value="NOT" selected>', rendered)
        self.assertIn('data-logic-a checked', rendered)
        self.assertIn('<option value="hybrid" selected>', rendered)

    def test_rejects_untrusted_names_and_invalid_parameters(self):
        cases = (
            (["translator_flow"], {}),
            ("../admin/index.html", {}),
            ("disk_defragmentation", []),
            ("disk_defragmentation", {"onload": "malicious()"}),
            ("binary_converter", {"bits": True}),
            ("binary_converter", {"bits": 4, "value": 16}),
            ("logic_gates", {"gate": 0}),
            ("logic_gates", {"a": 1}),
            ("translator_flow", {"mode": "<img src=x onerror=malicious()>"}),
        )
        for name, params in cases:
            with self.subTest(name=name, params=params), self.assertRaises(ValueError):
                validate_simulation(name, params)

        rendered = render_to_string("courses/_content_blocks.html", {
            "display_blocks": [{"type": "simulation", "name": name, "params": params} for name, params in cases],
        })
        self.assertNotIn("data-simulation=", rendered)
        self.assertNotIn("malicious", rendered)

    def test_binary_default_fits_shorter_bit_width(self):
        self.assertEqual(validate_simulation("binary_converter", {}), {"bits": 8, "value": 13})
        self.assertEqual(validate_simulation("binary_converter", {"bits": 2}), {"bits": 2, "value": 3})
