"""Forced submission uses the last acknowledged save and never a teacher-supplied answer."""
from datetime import timedelta
import os
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student
from .models import Course, LessonProgress, Section
from .processor import work
from .processor.grading import response_ids
from .processor.importer import install, read_package
from .processor.models import (
    ProcessorAssignment, ProcessorAttempt, ProcessorClosure, ProcessorDraft, ProcessorMarkJob,
)


FIXTURE = os.environ.get("TAPSYRMA_PROCESSOR_FIXTURE")


@skipUnless(FIXTURE, "Set TAPSYRMA_PROCESSOR_FIXTURE to the private revision 10 ZIP.")
@patch.dict(os.environ, OPENAI_API_KEY="")
class ProcessorClosureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        create = get_user_model().objects.create_user
        cls.owner = create("owner", is_staff=True)
        cls.outsider = create("other teacher", is_staff=True)
        cls.learner = Student.objects.create(user=create("learner"), name="Demo", grade=10,
                                             password_change_required=False)
        cls.other = Student.objects.create(user=create("other"), name="Demo 2", grade=10,
                                           password_change_required=False)
        course = Course.objects.create(grade=10, title="AS 9618", subject="Computer Science",
                                       created_by=cls.owner, published=True)
        cls.chapter, _ = install(course.pk, *read_package(FIXTURE), apply=True)
        Section.objects.filter(pk=cls.chapter.section_id).update(published=True)
        cls.chapter.refresh_from_db()

    def setUp(self):
        self.client.force_login(self.owner)
        self.dashboard = self.url("teacher") + f"?learner={self.learner.pk}"
        self.confirm = {"reason": "Private interruption note", "confirm": "on", "version": "0"}

    def url(self, view, *args):
        return reverse("processor_" + view, args=[self.chapter.pk, *args])

    def unlock(self, position):
        LessonProgress.objects.bulk_create([
            LessonProgress(student=self.learner, lesson=lesson, completed_at=timezone.now())
            for lesson in self.chapter.section.lessons.filter(position__lt=position)
        ])

    def window(self, action, **kwargs):
        result = self.client.post(self.url("assignment", self.learner.pk), {"action": action, **kwargs})
        self.assertEqual(result.status_code, 302)

    def close_url(self, draft):
        return self.url("close_draft", self.learner.pk, draft.pk)

    def save(self, draft, responses, **kwargs):
        work.write(self.chapter, self.learner, draft.position, draft.form, "", {
            "action": "save", "responses": responses, "version": draft.version, "attempt": 1, **kwargs,
        })
        draft.refresh_from_db()

    def test_mastery_closure_keeps_saved_answers_working_table_and_private_audit(self):
        self.unlock(28)
        draft = work.start_mastery(self.chapter, self.learner, 28)
        unit = self.chapter.unit(28)
        table = next(q["id"] for q in unit["questions"] if q.get("scratch_workspace"))
        scratch = {table: [["keep", "all", "of", "this", "working", "table", ""]]}
        field = unit["questions"][0]["parts"][0]["id"]
        self.save(draft, {field: "Synthetic response"}, scratch=scratch)
        self.assertContains(self.client.get(self.url("teacher")), "Independent work in progress")
        panel = self.client.get(self.dashboard)
        self.assertContains(panel, "Close a stuck attempt")
        self.assertContains(panel, self.close_url(draft))
        self.assertNotContains(panel, "Synthetic response")
        with patch.dict(os.environ, OPENAI_API_KEY="test-queue-only"):
            resp = self.client.post(self.close_url(draft), dict(self.confirm, version=draft.version,
                                                              responses="Untrusted replacement"))
        self.assertEqual(resp.status_code, 302)
        attempt = ProcessorAttempt.objects.get()
        self.assertEqual(attempt.responses[field], "Synthetic response")
        self.assertEqual(set(attempt.responses), set(response_ids(unit)))
        self.assertEqual(attempt.scratch, scratch)
        self.assertFalse(attempt.timed_out)
        self.assertTrue(attempt.marks[field]["checking"])
        self.assertEqual(attempt.closure.teacher, self.owner)
        self.assertEqual(attempt.closure.saved_at, draft.updated_at)
        self.assertEqual(attempt.closure.version, draft.version)
        self.assertEqual(attempt.closure.started_at, draft.started_at)
        self.assertFalse(ProcessorDraft.objects.exists())
        self.assertContains(self.client.get(self.dashboard), "Closed by teacher")
        self.assertContains(self.client.get(self.url("review", attempt.pk)), self.confirm["reason"])
        self.assertEqual(self.client.post(self.close_url(draft), self.confirm).status_code, 404)
        self.assertEqual(ProcessorMarkJob.objects.count(), 1)
        self.client.force_login(self.learner.user)
        shown = self.client.get(self.url("unit", 28))
        self.assertContains(shown, "Closed by teacher")
        self.assertNotContains(shown, self.confirm["reason"])
        self.assertEqual(self.client.get(self.url("unit", 29)).status_code, 200)
        self.assertEqual(self.client.post(self.url("start_mastery", 28)).status_code, 404)
        with self.assertRaises(work.Conflict):
            work.write(self.chapter, self.learner, 28, "", "", {
                "action": "save", "responses": {field: "Too late"}, "version": draft.version, "attempt": 1,
            })
        self.assertEqual(ProcessorAttempt.objects.get().responses[field], "Synthetic response")

    def test_only_owner_can_confirm_independent_work_in_live_section(self):
        self.unlock(13)
        draft = work.start_mastery(self.chapter, self.learner, 13)
        url = self.close_url(draft)
        self.assertEqual(self.client.get(url).status_code, 405)
        for changes in ({"confirm": ""}, {"reason": "   "}, {"reason": "x" * 501}):
            self.assertEqual(self.client.post(url, dict(self.confirm, **changes)).status_code, 400)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertEqual(csrf.post(url, self.confirm).status_code, 403)
        ordinary = ProcessorDraft.objects.create(chapter=self.chapter, student=self.learner, position=1, task="group")
        self.assertEqual(self.client.post(self.close_url(ordinary), self.confirm).status_code, 404)
        wrong = self.url("close_draft", self.other.pk, draft.pk)
        self.assertEqual(self.client.post(wrong, self.confirm).status_code, 404)
        for user in (self.learner.user, self.outsider):
            self.client.force_login(user)
            self.assertEqual(self.client.post(url, self.confirm).status_code, 404)
        self.client.force_login(self.owner)
        Section.objects.filter(pk=self.chapter.section_id).update(published=False)
        self.assertEqual(self.client.post(url, self.confirm).status_code, 404)
        self.assertFalse(ProcessorAttempt.objects.exists())
        self.assertEqual(ProcessorDraft.objects.count(), 2)

    def test_stale_confirmation_does_not_cut_off_an_active_learner(self):
        self.unlock(13)
        draft = work.start_mastery(self.chapter, self.learner, 13)
        field = response_ids(self.chapter.unit(13))[0]
        self.save(draft, {field: "Just saved"})
        stale = self.client.post(self.close_url(draft), self.confirm, follow=True)
        self.assertContains(stale, "student saved newer work")
        self.assertFalse(ProcessorAttempt.objects.exists())
        self.assertEqual(ProcessorDraft.objects.get().responses[field], "Just saved")
        answers = {key: "" for key in response_ids(self.chapter.unit(13))}
        answers[field] = "Student submitted"
        work.write(self.chapter, self.learner, 13, "", "", {
            "action": "submit", "responses": answers, "version": draft.version, "attempt": 1,
        })
        late = self.client.post(self.close_url(draft), dict(self.confirm, version=draft.version))
        self.assertEqual(late.status_code, 404)
        self.assertFalse(ProcessorClosure.objects.exists())
        self.assertEqual(ProcessorAttempt.objects.get().responses[field], "Student submitted")

    def test_blank_submission_and_audit_are_atomic(self):
        self.unlock(13)
        draft = work.start_mastery(self.chapter, self.learner, 13)
        with patch.object(ProcessorClosure.objects, "create", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.client.post(self.close_url(draft), self.confirm)
        self.assertFalse(ProcessorAttempt.objects.exists())
        self.assertTrue(ProcessorDraft.objects.filter(pk=draft.pk).exists())
        self.assertContains(self.client.get(self.dashboard), "No answers are saved")
        self.assertEqual(self.client.post(self.close_url(draft), self.confirm).status_code, 302)
        self.assertEqual(ProcessorAttempt.objects.get().score, 0)
        self.assertFalse(ProcessorMarkJob.objects.exists())

    def test_assessments_preserve_trace_and_require_separate_review_and_release(self):
        self.unlock(39)
        self.window("open_a")
        for form in ("A", "B"):
            draft = work.start(self.chapter, self.learner, form)
            unit = self.chapter.unit(39, form)
            trace = next(q for q in unit["questions"] if "trace" in q)
            grid = [["1", "2", "3", "4", "F", "6", "-"]]
            self.save(draft, {trace["id"]: grid})
            self.assertEqual(self.client.post(self.close_url(draft), dict(self.confirm, version=1)).status_code, 302)
            attempt = ProcessorAttempt.objects.get(form=form)
            self.assertEqual(attempt.responses[trace["id"]], grid)
            self.assertIsNone(attempt.score)
            self.client.force_login(self.learner.user)
            receipt = self.client.get(self.url("unit", 39))
            self.assertContains(receipt, "Closed by teacher")
            self.assertNotContains(receipt, self.confirm["reason"])
            self.assertNotContains(receipt, "processor-received")
            self.assertEqual(self.client.get(self.url("form", 39, form)).status_code, 302)
            self.assertEqual(self.client.get(self.url("status", attempt.pk)).status_code, 404)
            self.assertEqual(self.client.post(self.url("start", form)).status_code, 404)
            self.client.force_login(self.owner)
            self.window("close_" + form.lower())
            if form == "A":
                self.window("authorise_b")
        self.window("reviewed")
        self.assertIsNone(ProcessorAssignment.objects.get().reviewed_at)
        self.assertIsNone(ProcessorAssignment.objects.get().approved_at)
        self.assertEqual(ProcessorClosure.objects.count(), 2)

    def test_deadline_wins_if_it_passes_while_teacher_is_confirming(self):
        self.unlock(39)
        self.window("open_a", timed="on")
        draft = work.start(self.chapter, self.learner, "A")
        field = response_ids(self.chapter.unit(39, "A"))[0]
        self.save(draft, {field: "Saved before deadline"})
        ProcessorDraft.objects.filter(pk=draft.pk).update(deadline_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.post(self.close_url(draft), self.confirm).status_code, 302)
        work.expire(self.chapter, self.learner)
        attempt = ProcessorAttempt.objects.get()
        self.assertTrue(attempt.timed_out)
        self.assertEqual(attempt.responses[field], "Saved before deadline")
        self.assertFalse(ProcessorClosure.objects.exists())
        self.client.force_login(self.learner.user)
        receipt = self.client.get(self.url("unit", 39))
        self.assertContains(receipt, "Time expired")
        self.assertNotContains(receipt, "processor-received")
