"""Verify the frame adapter against the interactive and static lab versions."""
from io import BytesIO
import os
import re
from unittest import skipUnless
from zipfile import ZipFile

from django.test import SimpleTestCase

from .processor.assets import _lab, _lab_layout
from .processor.importer import read_package


FIXTURE = os.environ.get("TAPSYRMA_PROCESSOR_FIXTURE")


class ProcessorLabLayoutTests(SimpleTestCase):
    def test_headers_apply_to_dynamic_rows_and_reject_non_text_css(self):
        heading = "<tr><th>Step</th><th>ACC</th><th>Memory[12]</th></tr>"
        grid = f'<table><thead>{heading}</thead><tbody id="history"></tbody></table>'
        rendered = _lab_layout("<style></style>" + grid)
        self.assertIn(heading, rendered)
        self.assertIn('<tbody id="history"></tbody>', rendered)
        self.assertIn('nth-child(3) { --column: "Memory[12]"; }', rendered)
        invalid = grid.replace("ACC", 'unsafe";}')
        self.assertNotIn("unsafe", _lab_layout("<style></style>" + invalid).split("</style>")[0])

    @skipUnless(FIXTURE, "Set TAPSYRMA_PROCESSOR_FIXTURE for Processor Fundamentals revision 10.")
    def test_all_lab_documents_keep_their_content_and_sandbox(self):
        archive_bytes, _ = read_package(FIXTURE)
        with ZipFile(BytesIO(archive_bytes)) as archive:
            for lab in range(1, 9):
                for filename in ("index.html", "fallback.html"):
                    path = f"simulations/SIM{lab:02}/{filename}"
                    with self.subTest(path=path):
                        response = _lab(archive, path)
                        original = archive.read(path).decode()
                        page = response.content.decode()
                        policy = response.headers["Content-Security-Policy"]
                        self.assertIn("sandbox allow-scripts allow-forms", policy)
                        self.assertNotIn("allow-same-origin", policy)
                        self.assertIn("connect-src 'none'", policy)
                        self.assertIn("@media screen and (max-width: 720px)", page)
                        self.assertNotIn("overflow-x: hidden", page)
                        # SIM08 constructs additional rows from a template inside its inlined module.
                        markup = re.sub(r"<script\b.*?</script>", "", page, flags=re.S)
                        self.assertEqual(re.findall(r"<tr>.*?</tr>", original, re.S),
                                         re.findall(r"<tr>.*?</tr>", markup, re.S))
                        expected = []
                        for table in re.findall(r"<table>(.*?)</table>", original, re.S):
                            head = re.search(r"<tr>(.*?)</tr>", table, re.S)[1]
                            labels = re.findall(r"<th\b[^>]*>([^<]*)</th>", head)
                            if len(labels) >= 3:
                                expected.extend(labels)
                        self.assertEqual(expected, re.findall(r'--column: "([^"]+)";', page))
                        if filename == "fallback.html":
                            self.assertNotIn("<script", page)
                            continue
                        nonce = re.search(r"script-src 'nonce-(\w+)'", policy)[1]
                        self.assertIn(f'<script type="module" nonce="{nonce}">', page)
                        self.assertEqual(page.count("<script"), 1)
                        if lab == 6:
                            setup = re.search(r'<form id="setup">(.*?)</form>', page, re.S)[1]
                            self.assertNotIn('id="reset"', setup)
                            self.assertIn('id="reset"', page)
                            self.assertIn('type="submit"', setup)
