from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from exams.models import Student

from .chapter_media import parse_unit_content, sanitize_svg
from .models import Course, Lesson, Section
from .simulations import simulation_catalog, validate_simulation


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><rect width="20" height="20" fill="#fff"/></svg>'


class PortableMediaTests(SimpleTestCase):
    def test_svg_accepts_passive_illustration_and_rejects_executable_features(self):
        self.assertEqual(sanitize_svg(SVG), SVG.decode())
        bad_features = (
            b'<script>alert(1)</script>',
            b'<foreignObject/>',
            b'<image href="https://example.invalid/image.svg"/>',
            b'<rect width="10" onclick="alert(1)"/>',
            b'<rect width="10" fill="url(https://example.invalid/asset)"/>',
            b'<path d="M1,1 L2,2" marker-end="url(#absent)"/>',
            b'<defs><marker id="self"><path d="M1,1 L2,2" marker-end="url(#self)"/></marker></defs>',
            b'<rect id="duplicate"/><rect id="duplicate"/>',
        )
        for feature in bad_features:
            with self.subTest(feature=feature), self.assertRaises(ValueError):
                sanitize_svg(SVG.replace(b"</svg>", feature + b"</svg>"))
        with self.assertRaises(ValueError):
            sanitize_svg(b'<!DOCTYPE svg [<!ENTITY sample "one">]>' + SVG)

    def test_markdown_preserves_order_and_escapes_html_in_each_text_form(self):
        blocks = parse_unit_content("units/01", """# Matching title
## Section
<script>executable markup</script> and **a bold point**.

1. Numbered
2. Next `code`

| Left | Right |
|---|---|
| x | y |

```text
<script>literal code</script>
```
""", lambda _: SVG, {}, title="Matching title")
        self.assertEqual([block["type"] for block in blocks], ["heading", "paragraph", "list", "table", "code"])
        result = render_to_string("courses/_content_blocks.html", {"display_blocks": blocks})
        self.assertIn("<strong>a bold point</strong>", result)
        self.assertIn("<code>code</code>", result)
        self.assertIn("&lt;script&gt;executable markup&lt;/script&gt;", result)
        self.assertIn("&lt;script&gt;literal code&lt;/script&gt;", result)
        self.assertNotIn("<script>", result)

    def test_chapter_simulations_are_pinned_and_not_exposed_in_public_catalog(self):
        params = {
            "id": "os-memory", "unit": 3, "type": "memory_allocation",
            "initial": {"capacity_gib": 8, "allocations": {"OS": 2, "Browser": 3, "Editor": 2}},
            "actions": [
                {"id": "close_editor", "effect": "remove Editor allocation; free capacity becomes 3 GiB"},
                {"id": "reset", "effect": "restore initial state"},
            ],
            "invariants": ["used + free = 8 GiB", "no overlapping exclusive allocations"],
            "fallback": "units/03/assets/memory.svg",
        }
        self.assertEqual(validate_simulation("os-memory", params), params)
        self.assertNotIn("os-memory", {entry["name"] for entry in simulation_catalog()})
        html = render_to_string("courses/_content_blocks.html", {
            "display_blocks": [{"type": "simulation", "name": "os-memory", "params": params}],
        })
        self.assertIn('data-simulation="os-memory" hidden', html)
        self.assertIn("data-chapter-controls", html)
        self.assertIn("data-ram", html)
        self.assertIn('data-action="reset"', html)
        self.assertNotIn("invariants", html)
        self.assertNotIn("units/03/assets/memory.svg", html)
        with self.assertRaises(ValueError):
            validate_simulation("os-memory", {**params, "initial": {"capacity_gib": 999}})

    def test_unrecognised_spec_leaves_authorised_svg_visible(self):
        html = render_to_string("courses/_content_blocks.html", {
            "unit_design": True,
            "display_blocks": [
                {"type": "diagram", "diagram_url": "/courses/diagrams/memory/", "diagram_alt": "RAM"},
                {"type": "simulation", "name": "os-memory", "params": {"initial": {"capacity_gib": 999}}},
            ],
        })
        self.assertIn('<img src="/courses/diagrams/memory/" alt="RAM"', html)
        self.assertNotIn("data-chapter-controls", html)
        self.assertNotIn("999", html)


class DiagramAuthorizationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.reviewer = users.create_user("reviewer@example.invalid", is_staff=True, is_superuser=True)
        cls.learner = users.create_user("learner@example.invalid")
        cls.student = Student.objects.create(user=cls.learner, name="Example learner", grade=10,
                                             password_change_required=False)
        cls.course = Course.objects.create(title="Example computing", subject="Computer Science", grade=10,
                                           published=True, created_by=cls.reviewer)
        cls.chapter = Section.objects.create(course=cls.course, title="Example chapter", position=5)
        cls.topic = Section.objects.create(course=cls.course, title="Example topic", parent=cls.chapter)
        cls.lesson = Lesson.objects.create(section=cls.topic, title="Example lesson", content_blocks=[
            {"type": "diagram", "asset": "example", "alt": "Example diagram", "svg": SVG.decode()},
        ])
        cls.url = reverse("course_lesson_diagram", args=[cls.lesson.pk, "example"])

    def test_draft_only_staff_until_publication_and_grade_is_checked(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.learner)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_login(self.reviewer)
        response = self.client.get(self.url)
        self.assertEqual(response.content, SVG)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Content-Security-Policy"], "default-src 'none'; sandbox")
        self.chapter.published = True
        self.chapter.save(update_fields=["published"])
        self.client.force_login(self.learner)
        self.assertEqual(self.client.get(self.url).content, SVG)
        self.student.grade = 11
        self.student.save(update_fields=["grade"])
        self.assertEqual(self.client.get(self.url).status_code, 404)
