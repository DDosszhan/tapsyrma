"""Evidence and retrieval tests with a small, synthetic chapter and optional reviewed ZIP."""
import os
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student
from .models import (
    Course, Lesson, LessonProgress, ProcessorAssignment, ProcessorAttempt, ProcessorChapter, ProcessorDraft,
    ProcessorExtra, Section,
)
from .processor.analytics import analytics, due_count, extra_available, insights, revision
from .processor.importer import install, read_package
from .processor.work import mark_progress


def _sample_unit(position, kind, tasks, form=""):
    questions, keys = [], []
    for i, task in enumerate(tasks, 1):
        pid = task + ":m1"
        part = {"id": pid, "objective_id": "CPU01", "position": 1, "kind": "mcq",
                "prompt": "Choose a colour.", "options": [{"id": "A", "text": "Red"}, {"id": "B", "text": "Blue"}]}
        questions.append({"id": task, "position": i, "parts": [part]})
        keys.append({"id": task, "parts": [{"id": pid, "do_not_credit": "Private teaching cue"}]})
    return {"position": position, "form": form,
            "meta": {"id": f"u{position}", "section": "4.1", "prerequisites": [] if position == 1 else [f"u{position-1}"],
                     "type": kind, "marks": len(tasks), "title": "Colours"},
            "questions": questions, "keys": keys, "extras": [], "extra_keys": []}


class ProcessorEvidenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = get_user_model().objects.create_user
        cls.teacher = user("teacher", is_staff=True)
        course = Course.objects.create(title="AS 9618", grade=10, subject="Computer Science",
                                       created_by=cls.teacher, published=True)
        section = Section.objects.create(course=course, position=4, title="Processor Fundamentals", published=True)
        cls.student = Student.objects.create(user=user("one"), name="One", grade=10, password_change_required=False)
        cls.other = Student.objects.create(user=user("two"), name="Two", grade=10, password_change_required=False)
        practice = _sample_unit(2, "practice", ["p", "q"])
        for number in (1, 3, 7, None):
            practice["extras"].append({"id": f"x{number}", "tier": "retrieval" if number else "challenge",
                                       "suggested_day_offset": number, "prompt": f"Prompt {number}",
                                       "objective_ids": ["CPU01"]})
            practice["extra_keys"].insert(0, {"id": f"x{number}", "model_answer": f"Private worked {number}",
                                              "success_criteria": "Private check"})
        payload = {
            "units": [_sample_unit(1, "learn", ["l"]), practice, _sample_unit(3, "mastery", ["m", "n"]),
                      _sample_unit(39, "assessment", ["a"], "A")],
            "retake": _sample_unit(39, "assessment", ["b"], "B"),
            "objectives": [{"objective": "CPU01", "skill": "Sample objective", "practice_unit": "2",
                            "learn_unit": "1", "learn_checks": "1", "practice_marks": "2",
                            "independent_mastery_marks": "2", "form_A": "1", "retake_B": "1"}],
        }
        cls.learn = Lesson.objects.create(section=section, position=1, title="Colours", unit_id="u1")
        cls.practice = Lesson.objects.create(section=section, position=2, title="Colours", unit_id="u2",
                                             lesson_type=Lesson.Type.PRACTICE)
        cls.chapter = ProcessorChapter.objects.create(section=section, revision=10, sha256="a" * 64, payload=payload)

    def attempt(self, position, task, scores, *, days=0, **kwargs):
        marks = {part + ":m1": {"score": score} for part, score in scores.items()}
        row = ProcessorAttempt.objects.create(
            student=kwargs.pop("student", self.student), chapter=self.chapter, position=position,
            task=task, marks=marks, points=len(marks), automatic_marks=marks, **kwargs,
        )
        if days:
            ProcessorAttempt.objects.filter(pk=row.pk).update(submitted_at=timezone.now() - timedelta(days=days))
        return row

    def test_day_offsets_start_when_every_task_reaches_full_credit_and_do_not_reset(self):
        self.attempt(2, "p", {"p": 1}, days=8)
        self.attempt(2, "q", {"q": 0}, days=7)
        self.assertFalse(extra_available(self.chapter, self.student, "xNone"))
        self.assertEqual(due_count(self.chapter, self.student), 0)
        self.attempt(2, "q", {"q": 1}, days=3, number=2)
        self.attempt(2, "p", {"p": 0}, number=2)
        self.assertTrue(extra_available(self.chapter, self.student, "xNone"))
        self.assertTrue(extra_available(self.chapter, self.student, "x3"))
        self.assertFalse(extra_available(self.chapter, self.student, "x7"))
        self.assertFalse(extra_available(self.chapter, self.student, "forged"))
        self.assertFalse(extra_available(self.chapter, self.other, "x1"))
        queues = revision(self.chapter, self.student)
        self.assertEqual([row["offset"] for row in queues["due"]], [1, 3])
        self.assertEqual(queues["due_count"], 2)
        self.assertNotIn("Prompt 7", str(queues))
        self.assertNotIn("Private", str(queues))
        ProcessorExtra.objects.create(chapter=self.chapter, student=self.student, extra_id="x1",
                                      response="<script>secret text</script>")
        self.assertFalse(extra_available(self.chapter, self.student, "x1"))
        self.assertEqual(due_count(self.chapter, self.student), 1)
        mine = revision(self.chapter, self.student)
        self.assertEqual(mine["done"][0]["worked"], "Private worked 1")
        self.assertNotIn("Private worked 3", str(mine))
        self.assertNotIn("secret text", str(revision(self.chapter, self.other)))
        html = render_to_string("courses/processor/revision.html", {"chapter": self.chapter, **mine})
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("Private worked 3", html)

    @patch("courses.processor.analytics.released", return_value=False)
    def test_first_latest_pending_and_retake_gates(self, permit):
        self.attempt(1, "l", {"l": 1}, hints=["l:m1"])
        self.attempt(2, "p", {"p": 0})
        self.attempt(2, "p", {"p": 1}, number=2)
        self.attempt(2, "q", {"q": None})
        self.attempt(3, "", {"m": 0, "n": None})
        self.attempt(39, "", {"a": 0}, form="A")
        self.attempt(39, "", {"b": 1}, form="B", student=self.other)
        mine = analytics(self.chapter, self.student)
        self.assertEqual(mine["pending"], 2)
        self.assertEqual([s["marks"].comparison for s in mine["activities"]], ["1/1 → 1/1", "0/1 → 1/1", "—"])
        self.assertEqual(mine["activities"][0]["marks"].hints, 1)
        self.assertEqual(mine["recommendations"], [])
        html = render_to_string("courses/processor/analytics.html", {"chapter": self.chapter, **mine})
        self.assertNotIn("Assessment A", html)
        self.assertNotIn("Retake B", html)
        self.assertNotIn("Private teaching cue", html)
        permit.return_value = True
        published = analytics(self.chapter, self.student)
        self.assertEqual(published["activities"][-1]["name"], "Assessment A")
        self.assertNotIn("Retake B", str(published))
        self.assertEqual(published["recommendations"][0]["target"], 2)
        self.attempt(39, "", {"b": 1}, form="B")
        forms = analytics(self.chapter, self.student)["activities"][-2:]
        self.assertEqual([s["marks"].first for s in forms], [0, 1])

    def test_retrieval_begins_after_marking_delayed_written_work(self):
        self.attempt(2, "p", {"p": 1}, days=9)
        self.attempt(2, "q", {"q": 1}, days=8)
        LessonProgress.objects.create(student=self.student, lesson=self.practice, completed_at=timezone.now())
        queue = revision(self.chapter, self.student)
        self.assertEqual(queue["due_count"], 0)
        self.assertEqual([item["offset"] for item in queue["future"]], [1, 3, 7])
        self.assertEqual(len(queue["challenges"]), 1)

    def test_only_reviewed_full_credit_unlocks_and_a_retry_restores_a_corrected_score(self):
        LessonProgress.objects.create(student=self.student, lesson=self.learn, completed_at=timezone.now())
        self.client.force_login(self.student.user)
        url = reverse("processor_overview", args=[self.chapter.pk])
        next_unit = reverse("processor_unit", args=[self.chapter.pk, 3])
        courses = reverse("course_list")
        detail = reverse("course_detail", args=[self.practice.section.course_id])
        self.attempt(2, "p", {"p": 1})
        last = self.attempt(2, "q", {"q": None})
        mark_progress(last)
        self.assertNotContains(self.client.get(url), next_unit)
        self.assertFalse(extra_available(self.chapter, self.student, "xNone"))
        teacher = Client()
        teacher.force_login(self.teacher)
        decision = reverse("processor_decide", args=[self.chapter.pk, last.pk])
        for index, score in enumerate([0, 1, 0]):
            self.assertEqual(teacher.post(decision, {"revision": index, "mark:q:m1": score,
                                                      "reason": "Reviewed evidence"}).status_code, 302)
            page = self.client.get(url)
            self.assertContains(page, f"Best by task {1 + score}/2 · " + ("Completed" if score else "Needs revision"))
            self.assertContains(page, "Open units and review dates stay the same.", count=int(index == 2))
            self.assertEqual(next_unit in page.content.decode(), index != 0)
            self.assertEqual(len(revision(self.chapter, self.student)["future"]), 3 if index else 0)
            for route in (courses, detail):
                self.assertContains(self.client.get(route), f"Units completed: {1 + score}")
        first_credit = LessonProgress.objects.get(lesson=self.practice).completed_at
        retry = self.attempt(2, "q", {"q": 1}, number=2)
        mark_progress(retry)
        self.assertContains(self.client.get(url), "Best by task 2/2 · Completed")
        for route in (courses, detail):
            self.assertContains(self.client.get(route), "Units completed: 2")
        self.assertEqual(LessonProgress.objects.get(lesson=self.practice).completed_at, first_credit)
        self.assertEqual(ProcessorAttempt.objects.get(pk=last.pk).score, 0)
        self.assertEqual(last.decisions.count(), 3)
        self.assertFalse(extra_available(self.chapter, self.other, "xNone"))

    @skipUnless(os.getenv("TAPSYRMA_PROCESSOR_FIXTURE"), "Supply a private Processor Fundamentals archive")
    def test_real_practice_correction_keeps_open_units_original_answers_and_retrieval_dates(self):
        data, payload = read_package(os.environ["TAPSYRMA_PROCESSOR_FIXTURE"])
        course = Course.objects.create(grade=10, title="AS 9618", subject="Computer Science",
                                       created_by=self.teacher, published=True)
        chapter, _ = install(course.pk, data, payload, apply=True)
        Section.objects.filter(pk=chapter.section_id).update(published=True)
        confirmed = timezone.now() - timedelta(days=2)
        LessonProgress.objects.create(lesson=chapter.section.lessons.get(position=1), student=self.student,
                                      completed_at=confirmed)
        with patch("courses.processor.work.timezone.now", return_value=confirmed):
            for task in chapter.unit(2)["questions"]:
                marks = {part["id"]: {"score": 1} for part in task["parts"]}
                attempt = ProcessorAttempt.objects.create(
                    chapter=chapter, student=self.student, position=2, task=task["id"],
                    marks=marks, automatic_marks=marks, points=task["points"],
                    responses={pid: "Original" for pid in marks},
                )
                mark_progress(attempt)
        original = revision(chapter, self.student)
        self.assertEqual([row["offset"] for row in original["due"] + original["future"]], [1, 3, 7])
        self.client.force_login(self.student.user)
        teacher = Client()
        teacher.force_login(self.teacher)
        url = reverse("processor_overview", args=[chapter.pk])
        self.assertContains(self.client.get(url), "Best by task 14/14 · Completed")
        decision = reverse("processor_decide", args=[chapter.pk, attempt.pk])
        pid = next(iter(marks))
        for index, expected in enumerate(["13/14 · Needs revision", "14/14 · Completed"]):
            self.assertEqual(teacher.post(decision, {"revision": index, "mark:" + pid: index,
                                                      "reason": "Review"}).status_code, 302)
            self.assertContains(self.client.get(url), "Best by task " + expected)
            self.assertEqual(self.client.get(reverse("processor_unit", args=[chapter.pk, 3])).status_code, 200)
            self.assertEqual(self.client.get(reverse("processor_unit", args=[chapter.pk, 4])).status_code, 404)
            self.assertEqual(revision(chapter, self.student), original)
            self.assertEqual(due_count(chapter, self.student), 1)
            attempt.refresh_from_db()
            self.assertEqual(attempt.automatic_marks, marks)
            self.assertEqual(attempt.responses[pid], "Original")
            self.assertEqual(attempt.decisions.count(), index + 1)

    def test_revisit_links_target_a_missed_task_and_respect_stronger_evidence(self):
        self.attempt(2, "p", {"p": 1})
        self.attempt(2, "q", {"q": 0})
        self.client.force_login(self.student.user)
        url = reverse("processor_analytics", args=[self.chapter.pk])
        self.assertContains(self.client.get(url), reverse("processor_unit", args=[self.chapter.pk, 2]) + "#question-2")
        self.attempt(3, "", {"m": 1, "n": 1})
        self.assertNotContains(self.client.get(url), "What to revisit")
        self.assertEqual(insights(self.chapter)["students"][0]["focus"], [])

    def test_class_counts_a_pupil_once_and_excludes_unreviewed_or_independent_exam_work(self):
        for pupil in (self.student, self.other):
            self.attempt(2, "p", {"p": 0}, student=pupil, responses={"p:m1": "B"})
        self.attempt(2, "p", {"p": 1}, number=2)
        self.attempt(2, "q", {"q": None})
        self.attempt(39, "", {"a": 0}, form="A")
        with self.assertNumQueries(1):
            summary = insights(self.chapter)
        self.assertEqual(len(summary["patterns"]), 1)
        row = summary["patterns"][0]
        self.assertEqual((row["missed"], row["seen"], row["recovered"]), (2, 2, 1))
        self.assertEqual((row["option"], row["frequency"]), ("Blue", 2))
        self.assertEqual(summary["students"][0]["pending"], 1)
        html = render_to_string("courses/processor/insights.html", {"chapter": self.chapter, **summary})
        self.assertIn("Private teaching cue", html)
        self.assertIn("Blue", html)

    def test_protected_report_urls_are_scoped_to_learner_or_course_owner(self):
        self.attempt(2, "p", {"p": 0}, student=self.other)
        student_url = reverse("processor_analytics", args=[self.chapter.pk])
        teacher_url = reverse("processor_insights", args=[self.chapter.pk])
        self.client.force_login(self.student.user)
        self.assertEqual(self.client.get(teacher_url).status_code, 404)
        mine = self.client.get(student_url, {"student": self.other.pk, "report": "insights", "preview": 1})
        self.assertContains(mine, "My progress")
        self.assertNotContains(mine, "Private teaching cue")
        self.assertNotContains(mine, "What to revisit")
        self.assertIn("no-store", mine["Cache-Control"])
        Section.objects.filter(pk=self.chapter.section_id).update(published=False)
        self.assertEqual(self.client.get(student_url).status_code, 404)
        self.client.force_login(get_user_model().objects.create_user("unrelated", is_staff=True))
        self.assertEqual(self.client.get(teacher_url).status_code, 404)
        self.client.force_login(self.teacher)
        self.assertContains(self.client.get(teacher_url), "Private teaching cue")

    def test_review_link_and_post_cannot_reveal_early_or_another_students_answer(self):
        self.client.force_login(self.student.user)
        self.attempt(2, "p", {"p": 1}, days=3)
        self.attempt(2, "q", {"q": 1}, days=3)
        ProcessorExtra.objects.create(chapter=self.chapter, student=self.other, extra_id="x1", response="Unrelated")
        url = reverse("processor_revision", args=[self.chapter.pk])
        post = reverse("processor_extra", args=[self.chapter.pk, "x1"])
        revision_page = self.client.get(url, {"review": "x1", "student": self.other.pk})
        self.assertNotContains(revision_page, "Unrelated")
        self.assertNotContains(revision_page, "Private worked")
        self.assertNotContains(revision_page, "Prompt 7")
        self.assertContains(revision_page, 'name="response"', count=1)
        self.assertContains(revision_page, "Prompt 1")
        challenge_page = self.client.get(url, {"activity": "xNone"})
        self.assertContains(challenge_page, 'name="response"', count=1)
        self.assertContains(challenge_page, "Prompt None")
        self.assertNotContains(challenge_page, "Private worked")
        future = reverse("processor_extra", args=[self.chapter.pk, "x7"])
        self.assertEqual(self.client.post(future, {"response": "Earlier"}).status_code, 404)
        self.assertEqual(self.client.get(post).status_code, 405)
        self.assertEqual(self.client.post(post, {"response": " "}).status_code, 404)
        saved = self.client.post(post, {"response": "Mine", "student": self.other.pk}, follow=True)
        self.assertContains(saved, "Private worked 1")
        self.assertContains(saved, "Mine")
        self.assertNotContains(saved, "Private worked 3")
        self.assertNotContains(saved, "Unrelated")
        self.assertEqual(self.client.post(post, {"response": "Second"}).status_code, 404)
        self.assertEqual(ProcessorExtra.objects.get(student=self.student).response, "Mine")
        ProcessorDraft.objects.create(student=self.student, chapter=self.chapter, position=39, form="A")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(reverse("processor_extra", args=[self.chapter.pk, "x3"]),
                                          {"response": "During assessment"}).status_code, 404)

    def test_release_controls_apply_to_analytics_and_revision_recommendations(self):
        self.client.force_login(self.student.user)
        self.attempt(2, "p", {"p": 1})
        self.attempt(39, "", {"a": 0}, form="A")
        self.attempt(39, "", {"b": 1}, form="B")
        url = reverse("processor_analytics", args=[self.chapter.pk])
        assignment = ProcessorAssignment.objects.create(
            student=self.student, chapter=self.chapter, reviewed_at=timezone.now(), approved_at=timezone.now(),
            approved_by=self.teacher, a_state="closed", b_state="closed", b_authorised=False,
        )
        hidden = self.client.get(url, {"form": "B", "released": "1"})
        for text in ("Assessment A", "Retake B", "What to revisit"):
            self.assertNotContains(hidden, text)
        assignment.b_authorised = True
        assignment.save()
        visible = self.client.get(url)
        self.assertContains(visible, "Assessment A")
        self.assertContains(visible, "Retake B")
        self.assertNotContains(visible, "What to revisit")

    @skipUnless(os.getenv("TAPSYRMA_PROCESSOR_FIXTURE"), "Supply a private Processor Fundamentals archive")
    @patch("courses.processor.analytics.released", return_value=True)
    def test_real_package_all_activities_and_delayed_extras(self, _permit):
        _, payload = read_package(os.environ["TAPSYRMA_PROCESSOR_FIXTURE"])
        self.chapter.payload = payload
        rows = []
        for unit in [*payload["units"], payload["retake"]]:
            tasks = unit["questions"]
            independent = unit["position"] in (13, 28, 37, 38, 39)
            for group in ([tasks] if independent else [[task] for task in tasks]):
                marks = {p["id"]: {"score": 1} for task in group for p in task["parts"]}
                rows.append(ProcessorAttempt(
                    chapter=self.chapter, student=self.student, position=unit["position"], form=unit["form"],
                    task="" if independent else group[0]["id"], points=len(marks), marks=marks, automatic_marks=marks,
                ))
        ProcessorAttempt.objects.bulk_create(rows)
        ProcessorAttempt.objects.update(submitted_at=timezone.now() - timedelta(days=7))
        mine = analytics(self.chapter, self.student)
        self.assertEqual([row["marks"].possible for row in mine["activities"]], [51, 256, 140, 45, 45])
        objectives = [row for domain in mine["domains"] for row in domain["rows"]]
        self.assertEqual(len(objectives), 63)
        for obj in objectives:
            for cell in obj["cells"]:
                self.assertEqual(cell["marks"].possible, cell["planned"])
        queues = revision(self.chapter, self.student)
        self.assertEqual(queues["due_count"], 51)
        self.assertEqual(len(queues["challenges"]), 17)
        self.assertEqual(insights(self.chapter)["patterns"], [])
