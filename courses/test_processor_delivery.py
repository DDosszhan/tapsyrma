"""Exercise the real private revision through the application's public HTTP contracts."""
import json
import os
from uuid import uuid4
from datetime import timedelta
from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student
from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section
from .processor.grading import response_ids
from .processor import ai_marker, mark_jobs
from .processor.work import storage_key
from .processor.importer import install, read_package
from .processor.models import (
    ProcessorAppeal, ProcessorArchive, ProcessorAssignment, ProcessorAttempt, ProcessorChapter,
    ProcessorDraft, ProcessorMarkJob, ProcessorReview,
)


FIXTURE = os.environ.get("TAPSYRMA_PROCESSOR_FIXTURE")


@skipUnless(FIXTURE, "Set TAPSYRMA_PROCESSOR_FIXTURE to the private revision 10 ZIP.")
class ProcessorDeliveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        create = get_user_model().objects.create_user
        cls.owner = create("teacher", is_staff=True)
        cls.outsider = create("unrelated", is_staff=True)
        cls.student = Student.objects.create(user=create("learner"), name="Test A", grade=10,
                                             password_change_required=False)
        cls.other = Student.objects.create(user=create("other"), name="Test B", grade=10,
                                           password_change_required=False)
        cls.course = Course.objects.create(grade=10, title="AS 9618", subject="Computer Science",
                                           created_by=cls.owner, published=True)
        old = Section.objects.create(course=cls.course, title="Chapter 5", position=5, published=True)
        previous = Lesson.objects.create(section=old, title="System software", unit_id="9618-5-u01")
        question = LessonQuestion.objects.create(lesson=previous, prompt="Sample", correct_option=1)
        LessonAnswer.objects.create(question=question, student=cls.student, score=1, question_revision=1, answer="A")
        cls.data, cls.payload = read_package(FIXTURE)
        cls.chapter, _ = install(cls.course.pk, cls.data, cls.payload, apply=True)

    def url(self, name, *args):
        return reverse("processor_" + name, args=[self.chapter.pk, *args])

    def access(self, through=0):
        # This runs exclusively in the test database.
        Section.objects.filter(pk=self.chapter.section_id).update(published=True)
        LessonProgress.objects.bulk_create([
            LessonProgress(student=self.student, lesson=lesson, completed_at=timezone.now())
            for lesson in self.chapter.section.lessons.filter(position__lte=through)
        ])
        self.client.force_login(self.student.user)

    def write(self, pos, action="submit", responses=None, *, form="main", task="all", attempt=1, version=0, **kw):
        payload = {"action": action, "version": version, "attempt": attempt, **kw}
        payload.setdefault("operation_id", str(uuid4()))
        payload.setdefault("storage_key", storage_key(self.chapter, self.student, pos,
                                                     "" if form == "main" else form, "" if task == "all" else task))
        if responses is not None:
            payload["responses"] = responses
        return self.client.post(self.url("save", pos, form, task), payload, content_type="application/json")

    def action(self, action, **extra):
        self.client.force_login(self.owner)
        response = self.client.post(self.url("assignment", self.student.pk), {"action": action, **extra})
        self.client.force_login(self.student.user)
        return response

    def answer(self, pos, form=""):
        unit = self.chapter.unit(pos, form)
        responses = {pid: "" for pid in response_ids(unit)}
        for q in unit["questions"]:
            if "trace" in q:
                responses[q["id"]] = []
            for p in q["parts"]:
                if p["kind"] == "open":
                    responses[p["id"]] = "  =example-test  "
        return responses

    def mark(self, attempt):
        self.client.force_login(self.owner)
        page = self.client.get(self.url("review", attempt.pk))
        self.assertContains(page, "Private evidence")
        marks = {"mark:" + pid: "1" for pid, row in attempt.marks.items() if row["moderate"]}
        self.assertTrue(marks)
        values = dict(marks, reason="Private decision", revision=0)
        self.assertEqual(self.client.post(self.url("decide", attempt.pk), values).status_code, 302)
        self.assertEqual(self.client.post(self.url("decide", attempt.pk), values).status_code, 409)
        attempt.refresh_from_db()
        self.assertTrue(attempt.completed)
        self.assertNotEqual(attempt.automatic_marks, attempt.marks)
        self.client.force_login(self.student.user)

    def test_repeat_draft_rollback_and_previous_chapter(self):
        second, created = install(self.course.pk, self.data, self.payload, apply=True)
        self.assertFalse(created)
        self.assertEqual(second.pk, self.chapter.pk)
        self.assertEqual(second.section.lessons.count(), 39)
        new = Course.objects.create(grade=10, title="9618", subject="Computer Science", created_by=self.owner)
        install(new.pk, self.data, self.payload, apply=False)
        self.assertFalse(new.sections.exists())
        with patch.object(ProcessorArchive.objects, "create", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                install(new.pk, self.data, self.payload, apply=True)
        self.assertFalse(new.sections.exists())
        Course.objects.filter(pk=new.pk).update(title="Different course")
        with self.assertRaises(CommandError):
            install(new.pk, self.data, self.payload, apply=True)
        self.assertEqual(ProcessorChapter.objects.count(), 1)
        self.assertEqual(ProcessorArchive.objects.count(), 1)
        self.assertEqual(LessonAnswer.objects.get().score, 1)
        self.assertEqual(LessonAnswer.objects.get().answer, "A")
        self.assertTrue(self.course.sections.get(position=5).published)
        self.assertFalse(second.section.published)

    def test_draft_visibility_and_role_isolation(self):
        links = [self.url("preview", 38), self.url("preview_form", 39, "B"), self.url("teacher"),
                 self.url("resource", "Private-Guide.pdf"), self.url("export", self.student.pk),
                 self.url("asset", "preview", 39, "B", "paper.pdf")]
        for name in ("mastery-13.md", "mastery-28.md", "mastery-37.md", "mastery-38.pdf",
                     "assessment-A.pdf", "assessment-B.pdf"):
            links.append(self.url("resource", name))
        for user in (self.student.user, self.outsider, self.owner):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url("unit", 1)).status_code, 404)
            for link in links:
                response = self.client.get(link)
                self.assertEqual(response.status_code, 200 if user == self.owner else 404)
                if user == self.owner:
                    self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.action("open_a").status_code, 404)
        self.assertFalse(ProcessorAssignment.objects.exists())
        self.assertFalse(ProcessorAttempt.objects.exists())

    def test_public_projection_only_and_no_private_downloads(self):
        self.access(37)
        for position in range(1, 39):
            page = self.client.get(self.url("unit", position))
            if self.chapter.unit(position)["meta"]["type"] == "mastery":
                self.assertContains(page, "Start Mastery")
                self.client.post(self.url("start_mastery", position))
                page = self.client.get(self.url("unit", position))
                self.assertContains(page, "data-pf-unit")
                self.assertEqual(self.write(position, responses=self.answer(position)).status_code, 200)
            self.assertEqual(page.status_code, 200, position)
            self.assertEqual(set(page.context["chapter"]), {"pk", "section"})
            self.assertIn("no-store", page.headers["Cache-Control"])
            for private in (b"blueprint_criterion", b"context_signature", b"model_answer", b"trace_key",
                            b"teacher-keys", b"accepted_answers", b"do_not_credit", b"route_mismatch"):
                self.assertNotIn(private, page.content, private)
        for name in ["teacher-keys.json", "unit.json", "content.md", "../teacher/keys.json",
                     "teacher/follow-up/Private-Guide.pdf", "simulations/SIM01/model.mjs", "paper.pdf"]:
            self.assertEqual(self.client.get(self.url("asset", "work", 1, "main", name)).status_code, 404)
        lab = self.client.get(self.url("asset", "work", 1, "main", "simulations/SIM01/index.html"))
        self.assertEqual(lab.status_code, 200)
        self.assertNotIn("allow-same-origin", lab.headers["Content-Security-Policy"])
        self.assertIn("connect-src 'none'", lab.headers["Content-Security-Policy"])
        self.assertIn("no-store", lab.headers["Cache-Control"])

    def test_mastery_gate_protects_all_papers_and_opens_one_untimed_attempt(self):
        self.access(38)
        self.action("open_a")
        for pos in (13, 28, 37, 38):
            with self.subTest(position=pos):
                start = self.url("start_mastery", pos)
                unit = self.chapter.unit(pos)
                url = self.url("unit", pos)
                files = ["paper.pdf", "trace-sheet.csv"] if pos == 38 else ["paper.md"]
                files.extend(image["file"] for image in unit["meta"]["images"])
                links = [self.url("asset", "work", pos, "main", name) for name in files]
                self.assertEqual(self.client.get(start).status_code, 405)
                gate = self.client.get(url)
                self.assertContains(gate, "Start Mastery")
                self.assertContains(gate, f'action="{start}"')
                self.assertIn("no-store", gate.headers["Cache-Control"])
                for hidden in ("data-pf-unit", "data-pf-task", "processor-sessions", "storage_key",
                               "paper.pdf", "paper.md", "trace-sheet.csv", "data-deadline", "data-hint"):
                    self.assertNotContains(gate, hidden)
                for link in links:
                    self.assertEqual(self.client.get(link).status_code, 404)
                # A valid user, a completed progress record and even a known key
                # cannot substitute for the explicit start.
                answers = self.answer(pos)
                self.assertEqual(self.write(pos, "save", answers).status_code, 403)
                self.assertEqual(self.write(pos, responses=answers).status_code, 403)
                self.assertFalse(ProcessorDraft.objects.exists())
                self.assertFalse(ProcessorAttempt.objects.filter(position=pos).exists())
                self.assertRedirects(self.client.post(start), url, fetch_redirect_response=False)
                draft = ProcessorDraft.objects.get()
                self.assertIsNone(draft.deadline_at)
                self.assertEqual((draft.position, draft.number, draft.version, draft.responses), (pos, 1, 0, {}))
                # The chapter locks on start, before even the first keystroke.
                self.assertRedirects(self.client.get(self.url("overview")), url, fetch_redirect_response=False)
                self.assertEqual(self.client.get(self.url("analytics")).status_code, 404)
                self.assertEqual(self.client.post(self.url("start", "A")).status_code, 404)
                if pos != 38:
                    self.assertEqual(self.client.post(self.url("start_mastery", 38)).status_code, 404)
                if pos != 13:
                    self.assertEqual(self.client.get(self.url("status", previous.pk)).status_code, 404)
                for link in links:
                    self.assertEqual(self.client.get(link).status_code, 200)
                self.assertEqual(self.write(pos, "save", answers).status_code, 200)
                self.assertRedirects(self.client.post(start), url, fetch_redirect_response=False)
                restored = ProcessorDraft.objects.get()
                self.assertEqual((restored.pk, restored.started_at, restored.responses),
                                 (draft.pk, draft.started_at, answers))
                page = self.client.get(url)
                self.assertContains(page, "data-pf-unit")
                self.assertNotContains(page, "data-deadline")
                self.assertNotContains(page, "data-hint")
                self.assertEqual(self.write(pos, responses=answers, version=1).status_code, 200)
                self.assertEqual(self.write(pos, responses=answers, version=1).status_code, 200)
                previous = ProcessorAttempt.objects.get(position=pos)
                self.assertFalse(ProcessorDraft.objects.exists())
                self.assertEqual(self.client.post(start).status_code, 404)
                review = self.client.get(url)
                self.assertNotContains(review, "Start Mastery")
                self.assertTrue(review.context["independent_session"]["submitted"])
                self.assertFalse(review.context["independent_session"]["retry"])
                self.assertEqual(self.client.get(links[0]).status_code, 200)

    def test_mastery_requires_access_and_never_opens_another_students_paper(self):
        start = self.url("start_mastery", 13)
        self.client.force_login(self.student.user)
        self.assertEqual(self.client.post(start).status_code, 404)  # unpublished
        self.access(12)
        self.assertFalse(LessonProgress.objects.filter(lesson__position=13).exists())
        self.assertContains(self.client.get(self.url("unit", 13)), "Start Mastery")
        self.assertFalse(LessonProgress.objects.filter(lesson__position=13).exists())
        for wrong in (0, 1, 2, 28, 39, 40):
            self.assertEqual(self.client.post(self.url("start_mastery", wrong)).status_code, 404)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(start).status_code, 404)
        self.assertContains(self.client.get(self.url("preview", 13)), "data-pf-unit")
        self.assertFalse(ProcessorDraft.objects.exists())
        self.client.force_login(self.student.user)
        self.assertEqual(self.client.post(start).status_code, 302)
        self.client.force_login(self.other.user)
        self.assertEqual(self.client.post(start).status_code, 404)  # missing prerequisite
        LessonProgress.objects.create(student=self.other, lesson=self.chapter.section.lessons.get(position=12),
                                      completed_at=timezone.now())
        self.assertContains(self.client.get(self.url("unit", 13)), "Start Mastery")
        self.assertEqual(self.client.get(self.url("asset", "work", 13, "main", "paper.md")).status_code, 404)
        self.assertEqual(ProcessorDraft.objects.get().student_id, self.student.pk)

    def test_drafts_stale_writes_hints_and_attempts(self):
        self.access()
        unit = self.chapter.unit(1)
        q = unit["questions"][0]
        p = q["parts"][0]
        part, task = p["id"], q["id"]
        first = {part: p["options"][0]["id"]}
        self.assertEqual(self.write(1, "save", first, task=task).json()["version"], 1)
        self.assertEqual(self.write(1, "save", first, task=task).status_code, 409)
        self.assertEqual(self.write(1, "hint", hint=part, version=1, task=task).json()["hint"], p["hint"])
        self.assertEqual(self.write(1, responses=first, task=task, version=2, score=1).status_code, 400)
        self.assertEqual(self.write(1, responses=first, task=task, version=2).status_code, 200)
        self.assertEqual(self.write(1, responses=first, task=task, version=2).status_code, 200)
        self.assertEqual(ProcessorAttempt.objects.count(), 1)
        self.assertEqual(self.write(1, "retry", task=task).status_code, 200)
        self.assertEqual(self.write(1, responses={part: p["options"][1]["id"]}, task=task, attempt=2).status_code, 200)
        a = ProcessorAttempt.objects.get(number=1)
        self.assertEqual(a.responses, first)
        self.assertEqual(a.hints, [part])
        self.assertEqual(ProcessorAttempt.objects.count(), 2)
        self.assertEqual(self.client.get(self.url("unit", 2)).status_code, 404)

    def test_complete_tasks_only_then_independent_attempt_lock(self):
        self.access(12)
        q = self.chapter.unit(2)["questions"][1]
        partial = {part["id"]: "" for part in q["parts"]}
        partial[q["parts"][0]["id"]] = "test"
        self.assertEqual(self.write(2, responses=partial, task=q["id"]).status_code, 400)
        self.assertFalse(ProcessorAttempt.objects.exists())
        values = self.answer(13)
        self.assertEqual(self.client.post(self.url("start_mastery", 13)).status_code, 302)
        self.assertEqual(self.write(13, "hint", hint="bad").status_code, 403)
        self.assertEqual(self.write(13, responses=values, task=self.chapter.unit(13)["questions"][0]["id"]).status_code, 403)
        self.assertEqual(self.write(13, "save", values).status_code, 200)
        self.assertEqual(self.write(2, "save", partial, task=q["id"]).status_code, 403)
        self.assertEqual(self.client.get(self.url("revision")).status_code, 404)
        self.assertEqual(self.client.get(self.url("asset", "work", 1, "main", "simulations/SIM01/index.html")).status_code, 404)
        self.assertEqual(self.write(13, responses=values, version=1).status_code, 200)
        self.assertEqual(self.write(13, "retry").status_code, 409)
        self.assertIsNone(ProcessorAttempt.objects.get().score)
        self.assertFalse(ProcessorDraft.objects.exists())
        self.assertEqual(self.client.get(self.url("unit", 14)).status_code, 200)

    def test_timed_deadline_submit_last_saved_state_not_late_edits(self):
        self.access(38)
        self.action("open_a", timed="on")
        self.client.post(self.url("start", "A"))
        draft = ProcessorDraft.objects.get()
        self.assertAlmostEqual((draft.deadline_at - draft.started_at).total_seconds(), 3300, delta=3)
        values = self.answer(39, "A")
        self.assertEqual(self.write(39, "save", values, form="A").status_code, 200)
        ProcessorDraft.objects.update(deadline_at=timezone.now() - timedelta(seconds=2))
        self.assertEqual(self.write(39, "save", {}, form="A", version=1).status_code, 410)
        call_command("expire_processor_sittings")
        a = ProcessorAttempt.objects.get()
        self.assertTrue(a.timed_out)
        self.assertEqual(a.responses, values)
        self.assertEqual(self.client.post(self.url("start", "A")).status_code, 404)

    @patch.dict(os.environ, OPENAI_API_KEY="")
    def test_deadline_watch_submits_without_a_browser_request(self):
        from .management.commands import expire_processor_sittings as timer

        self.access(38)
        self.action("open_a", timed="on")
        self.client.post(self.url("start", "A"))
        unit = self.chapter.unit(39, "A")
        first = next(p["id"] for q in unit["questions"] for p in q["parts"] if p["kind"] == "open")
        trace = next(q["id"] for q in unit["questions"] if "trace" in q)
        answers = {first: "work saved before disconnect", trace: [["007", "", "", "", "", "", ""]]}
        self.assertEqual(self.write(39, "save", answers, form="A").status_code, 200)
        call_command("expire_processor_sittings")
        self.assertFalse(ProcessorAttempt.objects.exists())
        ProcessorDraft.objects.update(deadline_at=timezone.now() - timedelta(seconds=1))
        ProcessorDraft.objects.create(chapter=self.chapter, student=self.other, position=39, form="A")
        # Exercise one real watch cycle without leaving a background process in the suite.
        with patch.object(timer, "close_old_connections"), patch.object(
                timer.time, "sleep", side_effect=KeyboardInterrupt) as sleep:
            with self.assertRaises(KeyboardInterrupt):
                call_command("expire_processor_sittings", watch=True, interval=5)
            sleep.assert_called_once_with(5)
        call_command("expire_processor_sittings")
        self.assertEqual(ProcessorDraft.objects.get().student_id, self.other.pk)
        attempt = ProcessorAttempt.objects.get()
        self.assertTrue(attempt.timed_out)
        self.assertEqual(attempt.student_id, self.student.pk)
        self.assertEqual(attempt.responses[first], answers[first])
        self.assertEqual(attempt.responses[trace], answers[trace])
        self.assertEqual(self.write(39, "save", {first: "late"}, version=1, form="A").status_code, 410)
        self.assertEqual(self.client.get(self.url("form", 39, "A")).status_code, 302)
        self.assertIsNone(ProcessorAssignment.objects.get().approved_at)

    def test_deadline_sweep_isolates_failures_and_retries_the_other_paper(self):
        from .management.commands import expire_processor_sittings as timer

        self.access(38)
        now = timezone.now()
        for index, learner in enumerate((self.student, self.other)):
            ProcessorDraft.objects.create(chapter=self.chapter, student=learner, position=39, form="B",
                                          deadline_at=now - timedelta(minutes=2-index))
        original = timer.expire

        def blocked(chapter, student):
            if student.pk == self.student.pk:
                raise RuntimeError("private text")
            return original(chapter, student)

        errors = StringIO()
        with patch.object(timer, "expire", side_effect=blocked), self.assertRaises(CommandError):
            call_command("expire_processor_sittings", stderr=errors)
        self.assertNotIn("private text", errors.getvalue())
        self.assertEqual(ProcessorAttempt.objects.get().student, self.other)
        self.assertEqual(ProcessorDraft.objects.get().student, self.student)
        call_command("expire_processor_sittings")
        self.assertFalse(ProcessorDraft.objects.exists())
        self.assertEqual(ProcessorAttempt.objects.filter(timed_out=True, form="B").count(), 2)

    def test_access_release_after_review_private_appeals_and_export(self):
        self.access(38)
        self.assertEqual(self.client.post(self.url("start", "A")).status_code, 404)
        self.assertEqual(self.client.post(self.url("assignment", self.student.pk), {"action": "open_a"}).status_code, 404)
        self.action("open_a")
        asset = self.url("asset", "work", 39, "A", "paper.pdf")
        other = self.url("asset", "work", 39, "B", "paper.pdf")
        self.assertEqual(self.client.get(asset).status_code, 404)
        self.client.post(self.url("start", "A"))
        self.assertIsNone(ProcessorDraft.objects.get().deadline_at)
        self.assertEqual(self.client.get(asset).status_code, 200)
        self.assertEqual(self.client.get(other).status_code, 404)
        self.assertEqual(self.write(39, responses=self.answer(39, "B"), form="A").status_code, 400)
        self.assertEqual(self.write(39, responses=self.answer(39, "A"), form="A").status_code, 200)
        duplicate = self.write(39, responses=self.answer(39, "A"), form="A")
        self.assertEqual(set(duplicate.json()), {"version", "redirect", "submitted"})
        a = ProcessorAttempt.objects.get()
        self.assertIsNone(a.score)
        self.assertEqual(self.client.get(asset).status_code, 404)
        self.assertEqual(self.client.post(self.url("appeal", a.pk), {"reason": "check"}).status_code, 404)
        self.action("close_a")
        self.action("reviewed")
        self.assertIsNone(ProcessorAssignment.objects.get().reviewed_at)
        self.action("close_b")
        self.action("reviewed")
        self.assertIsNone(ProcessorAssignment.objects.get().reviewed_at)
        self.mark(a)
        self.action("reviewed")
        self.assertEqual(self.client.get(self.url("form", 39, "A")).status_code, 302)
        self.action("approve")
        page = self.client.get(self.url("form", 39, "A"))
        self.assertContains(page, "example-test")
        self.assertNotContains(page, "Private decision")
        self.assertNotContains(page, "provisional")
        self.assertEqual(self.client.post(self.url("start", "B")).status_code, 404)
        self.assertEqual(self.client.post(self.url("appeal", a.pk), {"reason": "check"}).status_code, 302)
        self.assertEqual(ProcessorAppeal.objects.count(), 1)
        self.assertEqual(self.client.get(self.url("export", self.student.pk)).status_code, 404)
        self.client.force_login(self.other.user)
        self.assertEqual(self.client.get(asset).status_code, 404)
        self.assertEqual(self.client.get(self.url("review", a.pk)).status_code, 404)
        self.assertEqual(self.client.post(self.url("appeal", a.pk), {"reason": "other"}).status_code, 404)
        self.client.force_login(self.owner)
        export = self.client.get(self.url("export", self.student.pk))
        self.assertContains(export, "'  =example-test")
        self.assertEqual(ProcessorReview.objects.count(), 1)
        first = next(iter(a.marks))
        self.client.post(self.url("decide", a.pk), {"revision": 1, "reason": "verify", "mark:" + first: "1"})
        self.assertTrue(ProcessorAppeal.objects.get().resolved_by_id)
        self.assertIsNone(ProcessorAssignment.objects.get().approved_at)

    def test_retake_is_a_distinct_explicit_sitting(self):
        self.access(38)
        self.action("open_a")
        self.assertEqual(self.client.post(self.url("start", "B")).status_code, 404)
        self.client.post(self.url("start", "A"))
        self.write(39, responses=self.answer(39, "A"), form="A")
        self.assertEqual(self.client.post(self.url("start", "B")).status_code, 404)
        self.action("close_a")
        self.action("authorise_b")
        self.client.post(self.url("start", "B"))
        self.action("close_b")
        self.assertEqual(ProcessorAssignment.objects.get().b_state, "open")
        self.assertEqual(self.client.get(self.url("asset", "work", 39, "B", "trace-sheet.csv")).status_code, 200)
        self.assertEqual(self.write(39, responses=self.answer(39, "B"), form="B").status_code, 200)
        self.action("close_b")
        self.assertEqual(set(ProcessorAttempt.objects.values_list("form", flat=True)), {"A", "B"})
        self.assertEqual(self.client.post(self.url("start", "B")).status_code, 404)
        self.assertEqual(self.client.get(self.url("asset", "work", 39, "B", "paper.pdf")).status_code, 404)
        for attempt in ProcessorAttempt.objects.all():
            self.mark(attempt)
        self.action("reviewed")
        self.action("approve")
        for form in ("A", "B"):
            self.assertEqual(self.client.get(self.url("form", 39, form)).status_code, 200)

    def test_replay_requires_same_operation_content_version_and_account(self):
        self.access()
        q = self.chapter.unit(1)["questions"][0]
        part, task = q["parts"][0], q["id"]
        a, b = ({part["id"]: option["id"]} for option in part["options"][:2])
        save = dict(task=task, operation_id=str(uuid4()))
        for _ in range(2):
            result = self.write(1, "save", a, **save).json()
            self.assertEqual(result["version"], 1)
            self.assertNotIn("submitted", result)
        self.assertEqual(self.write(1, "save", b, **save).status_code, 409)
        self.assertEqual(self.write(1, "save", b, task=task, operation_id="bad").status_code, 400)
        self.client.force_login(self.other.user)
        self.assertEqual(self.write(1, "save", a, **save).status_code, 403)
        self.client.force_login(self.student.user)
        hint = dict(task=task, version=1, operation_id=str(uuid4()), hint=part["id"])
        for _ in range(2):
            self.assertEqual(self.write(1, "hint", **hint).json()["version"], 2)
        self.assertEqual(self.write(1, "save", a, **save).status_code, 409)
        self.assertEqual(ProcessorDraft.objects.get().responses, a)
        submit = dict(task=task, version=2, operation_id=str(uuid4()))
        for _ in range(2):
            self.assertTrue(self.write(1, "submit", a, **submit).json()["submitted"])
        self.assertEqual(self.write(1, "submit", b, **submit).status_code, 409)
        attempt = ProcessorAttempt.objects.get()
        self.assertEqual(attempt.hints, [part["id"]])
        self.assertEqual(attempt.responses, a)
        retry = dict(task=task, operation_id=str(uuid4()))
        for _ in range(2):
            self.assertEqual(self.write(1, "retry", **retry).status_code, 200)
        self.assertEqual(ProcessorDraft.objects.get().number, 2)
        self.assertEqual(self.client.get(self.url("status", attempt.pk)).status_code, 404)

    def submit_practice(self, entire=False):
        unit = self.chapter.unit(2)
        for group, key in zip(unit["questions"], unit["keys"]):
            if not entire and not any(p["kind"] == "open" for p in group["parts"]):
                continue
            responses = {p["id"]: str(p["accepted_answers"][0]) if p["deterministic"]
                         else "Synthetic student response" for p in key["parts"]}
            operation = str(uuid4())
            for _ in range(2):
                receipt = self.write(2, responses=responses, task=group["id"], operation_id=operation)
                self.assertTrue(receipt.json()["submitted"])
            if not entire:
                break
        return ProcessorMarkJob.objects.order_by("pk").first().attempt

    @staticmethod
    def mock_full_credit(name, schema, instructions, content, **kwargs):
        fields = json.loads(content)["fields"]
        return {slot: dict(score=1, needs_review=False, evidence=data["student_answer"],
                           feedback="", suggestion="") for slot, data in fields.items()}

    @patch.dict(os.environ, OPENAI_API_KEY="test-double-only")
    @patch("courses.processor.ai_marker.structured_response")
    def test_background_marking_unlocks_practice_without_manual_decision(self, provider):
        provider.side_effect = self.mock_full_credit
        self.access(1)
        attempt = self.submit_practice(entire=True)
        jobs = ProcessorMarkJob.objects.count()
        self.assertGreater(jobs, 0)
        self.assertEqual(jobs, ProcessorAttempt.objects.filter(position=2, mark_jobs__isnull=False).distinct().count())
        self.assertEqual(self.client.get(self.url("unit", 3)).status_code, 404)
        link = self.url("status", attempt.pk)
        result = self.client.get(link).json()["result"]
        self.assertTrue(result["checking"])
        self.assertIsNone(result["score"])
        self.assertEqual(result["parts"], {})
        self.client.force_login(self.other.user)
        self.assertEqual(self.client.get(link).status_code, 404)
        self.client.force_login(self.owner)
        self.assertFalse(self.client.get(self.url("teacher")).context["queue"])
        call_command("process_processor_answers", once=True)
        self.assertEqual(provider.call_count, jobs)
        self.assertEqual(ProcessorMarkJob.objects.filter(outcome="scored").count(), jobs)
        self.assertFalse(ProcessorReview.objects.exists())
        self.client.force_login(self.student.user)
        page = self.client.get(link)
        self.assertIn("no-store", page.headers["Cache-Control"])
        for protected in (b"evidence", b"reason", b"private", b"automatic_marks", b"student_answer"):
            self.assertNotIn(protected, page.content)
        state = page.json()
        self.assertFalse(state["result"]["checking"])
        self.assertTrue(state["retry"])
        self.assertEqual(state["result"]["score"], attempt.points)
        self.assertEqual(self.client.get(self.url("unit", 3)).status_code, 200)

    @patch.dict(os.environ, OPENAI_API_KEY="test-double-only")
    @patch("courses.processor.ai_marker.structured_response")
    def test_retry_only_an_unverified_part_and_keep_its_siblings(self, provider):
        self.access(1)
        self.submit_practice(entire=True)
        job = next(j for j in ProcessorMarkJob.objects.all()
                   if sum(bool(m.get("checking")) for m in j.attempt.marks.values()) > 1)
        ProcessorMarkJob.objects.exclude(pk=job.pk).update(available_at=timezone.now() + timedelta(minutes=5))

        def partly_invalid(*args, **kwargs):
            result = self.mock_full_credit(*args, **kwargs)
            result["field_1"]["evidence"] = "Not in the answer"
            return result

        provider.side_effect = partly_invalid
        call_command("process_processor_answers", once=True)
        job.refresh_from_db()
        self.assertIsNotNone(job.available_at)
        original = job.attempt.marks
        self.assertEqual(sum(bool(m.get("checking")) for m in original.values()), 1)
        verified = {pid: m for pid, m in original.items() if m.get("source") == "ai"}
        self.assertTrue(verified)
        self.assertEqual(self.client.get(self.url("status", job.attempt_id)).json()["result"]["parts"], {})
        ProcessorMarkJob.objects.filter(pk=job.pk).update(available_at=timezone.now())
        provider.side_effect = self.mock_full_credit
        call_command("process_processor_answers", once=True)
        job.refresh_from_db()
        self.assertEqual(provider.call_count, 2)
        self.assertEqual(len(json.loads(provider.call_args.args[3])["fields"]), 1)
        self.assertEqual(job.outcome, "scored")
        self.assertEqual(job.attempt.score, job.attempt.points)
        self.assertTrue(all(job.attempt.marks[pid] == m for pid, m in verified.items()))

    @patch.dict(os.environ, OPENAI_API_KEY="test-double-only")
    @patch("courses.processor.ai_marker.mark_group", side_effect=ai_marker.MarkerUnavailable)
    def test_provider_outage_retries_and_never_implies_zero(self, provider):
        self.access(1)
        attempt = self.submit_practice()
        for iteration in range(3):
            job = mark_jobs.claim_job()
            self.assertIsNone(mark_jobs.claim_job())
            mark_jobs.process_job(job)
            self.assertIsNone(mark_jobs.claim_job())
            attempt.refresh_from_db()
            self.assertFalse(attempt.completed)
            result = self.client.get(self.url("status", attempt.pk)).json()["result"]
            self.assertEqual(result["checking"], iteration < 2)
            self.assertIsNone(result["score"])
            if iteration < 2:
                ProcessorMarkJob.objects.update(available_at=timezone.now())
        self.assertEqual(provider.call_count, 3)
        self.assertEqual(ProcessorMarkJob.objects.get().outcome, "review")
        self.client.force_login(self.owner)
        self.assertEqual(len(self.client.get(self.url("teacher")).context["queue"]), 1)
        self.mark(attempt)

    @patch.dict(os.environ, OPENAI_API_KEY="test-double-only")
    @patch("courses.processor.ai_marker.structured_response")
    def test_stale_worker_cannot_overwrite_teacher_or_another_worker(self, provider):
        self.access(1)
        attempt = self.submit_practice()
        old = mark_jobs.claim_job()
        ProcessorMarkJob.objects.update(available_at=timezone.now())
        current = mark_jobs.claim_job()
        self.assertNotEqual(current.lease, old.lease)
        mark_jobs._commit(old, attempt.student_id, {})
        self.assertEqual(ProcessorMarkJob.objects.get().lease, current.lease)

        def while_marking(*args, **kwargs):
            self.mark(attempt)
            return self.mock_full_credit(*args, **kwargs)

        provider.side_effect = while_marking
        mark_jobs.process_job(current)
        attempt.refresh_from_db()
        self.assertTrue(attempt.completed)
        self.assertEqual(ProcessorMarkJob.objects.get().outcome, "superseded")
        self.assertTrue(any(m.get("source") == "teacher" for m in attempt.marks.values()))
        self.assertFalse(any(m.get("source") == "ai" for m in attempt.marks.values()))

    @patch.dict(os.environ, OPENAI_API_KEY="test-double-only")
    @patch("courses.processor.ai_marker.structured_response")
    def test_full_route_with_automated_marking(self, provider):
        provider.side_effect = self.mock_full_credit
        self.walk_route(automatic=True)
        self.assertFalse(ProcessorReview.objects.exists())
        self.assertFalse(ProcessorMarkJob.objects.exclude(outcome="scored").exists())
        self.assertEqual(provider.call_count, ProcessorMarkJob.objects.count())
        practice = {u["position"] for u in self.payload["units"] if u["meta"]["type"] == "practice"}
        graded = ProcessorAttempt.objects.filter(position__in=practice, mark_jobs__isnull=False).distinct()
        self.assertEqual({a.position for a in graded}, practice)
        self.assertEqual(sum(m.get("source") == "ai" for a in graded for m in a.marks.values()), 94)

    @patch.dict(os.environ, OPENAI_API_KEY="")
    def test_full_route_without_preseeded_progress(self):
        self.walk_route(automatic=False)
        self.assertFalse(ProcessorMarkJob.objects.exists())

    def walk_route(self, *, automatic):
        """Walk the real prerequisites and grouped delivery path in the disposable test DB."""
        from .processor import analytics, work

        self.access()
        for unit in self.payload["units"]:
            pos, form = unit["position"], unit["form"]
            if unit["meta"]["type"] == "mastery":
                self.assertEqual(self.client.post(self.url("start_mastery", pos)).status_code, 302)
            if pos == 39:
                self.action("open_a")
                self.assertEqual(self.client.post(self.url("start", "A")).status_code, 302)
            for task in work.task_ids(unit):
                answers = {}
                for q, key in zip(unit["questions"], unit["keys"]):
                    if task and q["id"] != task:
                        continue
                    if "trace" in q:
                        answers[q["id"]] = key["trace_key"]["rows"]
                    else:
                        for rule in key["parts"]:
                            reference = (rule["accepted_answers"][0] if rule["deterministic"] and pos < 38
                                         else rule["answer"])
                            answers[rule["id"]] = str(reference)
                work.write(self.chapter, self.student, pos, form, task,
                           {"action": "submit", "attempt": 1, "version": 0, "responses": answers})
                attempt = ProcessorAttempt.objects.get(position=pos, task=task)
                if not attempt.completed:
                    if automatic:
                        call_command("process_processor_answers", once=True)
                        attempt.refresh_from_db()
                        self.assertTrue(attempt.completed, (pos, task))
                        if pos == 39:
                            self.assertEqual(self.client.get(self.url("status", attempt.pk)).status_code, 404)
                            self.assertEqual(self.client.get(self.url("form", 39, "A")).status_code, 302)
                        continue
                    pending = {"mark:" + pid: "1" for pid, row in attempt.marks.items() if row["moderate"]}
                    self.client.force_login(self.owner)
                    result = self.client.post(self.url("decide", attempt.pk),
                                              dict(pending, revision=0, reason="Verified against supplied example"))
                    self.assertEqual(result.status_code, 302)
                    self.client.force_login(self.student.user)
            completed = LessonProgress.objects.filter(lesson__section=self.chapter.section,
                                                      completed_at__isnull=False).count()
            self.assertEqual(completed, pos)
        self.action("close_a")
        self.action("close_b")
        self.action("reviewed")
        self.action("approve")
        report = analytics.analytics(self.chapter, self.student)
        self.assertEqual([row["marks"].first for row in report["activities"]], [51, 256, 140, 45])
        self.assertEqual(len(analytics.revision(self.chapter, self.student)["future"]), 51)
        self.assertFalse(ProcessorDraft.objects.exists())
        self.assertEqual(LessonAnswer.objects.get().score, 1)
