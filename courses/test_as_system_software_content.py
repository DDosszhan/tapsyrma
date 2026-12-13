"""Keep the Chapter 5 pilot package aligned with its reviewed teaching plan."""

from collections import Counter

from django.test import SimpleTestCase

from courses.management.commands.import_chapter_v2 import load_package


class SystemSoftwarePackageTests(SimpleTestCase):
    def test_pilot_package_validates_and_matches_plan(self):
        course, chapter, topics, units = load_package("as_system_software")

        self.assertEqual(course, {"grade": 10, "subject": "Computer Science"})
        self.assertEqual(chapter["position"], 5)
        self.assertEqual([topic["id"] for topic in topics], ["9618-5.1", "9618-5.2"])
        self.assertEqual(len(units), 15)
        self.assertEqual(sum(item["lesson"].estimated_minutes for item in units), 175)
        self.assertEqual(sum(len(item["questions"]) for item in units), 60)
        self.assertEqual(sum(question.points for item in units for _, question in item["questions"]), 138)
        self.assertEqual([item["lesson"].lesson_type for item in units].count("theory"), 6)
        self.assertEqual([item["lesson"].lesson_type for item in units].count("practice"), 6)
        self.assertEqual([item["lesson"].lesson_type for item in units].count("mastery"), 3)
        self.assertEqual(
            [len(item["questions"]) for item in units],
            [0, 6, 0, 6, 0, 5, 8, 0, 6, 0, 4, 0, 7, 8, 10],
        )
        self.assertEqual(
            [sum(question.points for _, question in item["questions"]) for item in units],
            [0, 12, 0, 12, 0, 10, 20, 0, 12, 0, 8, 0, 14, 20, 30],
        )
        self.assertEqual(
            {objective_id for item in units for _, question in item["questions"]
             for objective_id in question.objective_ids},
            {f"9618-5.1-0{i}" for i in range(1, 5)} |
            {f"9618-5.2-0{i}" for i in range(1, 5)},
        )
        self.assertEqual(
            Counter(question.correct_option for item in units for _, question in item["questions"]
                    if question.kind == "mcq"),
            Counter({1: 2, 2: 3, 3: 3, 4: 2}),
        )
