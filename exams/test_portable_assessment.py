from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from courses.models import Course, Section

from .fixed_questions import validate_stored_questions
from .grading import grade_attempt
from .models import Attempt, Exam, GradeAppeal, Invitation, SharedCode, Student
from .portable_assessment import import_portable_assessment


class ImportedAssessmentTests(TestCase):
    def setUp(self):
        self.teacher = get_user_model().objects.create_superuser("chapter-editor@example.invalid")
        course = Course.objects.create(title="Cambridge 9618", subject="Computer Science", grade=10, created_by=self.teacher)
        self.chapter = Section.objects.create(course=course, position=5, title="System Software")
        self.unit = {
            "id": "test-u20", "position": 20, "type": "assessment", "title": "Chapter assessment", "untimed": False,
            "separate_exam": True, "feedback_policy": "after_teacher_release", "suggested_minutes": 35,
            "attempt_policy": "one_attempt_unless_teacher_allows_retake",
            "question_count": 1, "marks": 2,
        }
        self.questions = [{
            "id": "test-q01", "group": "Libraries", "kind": "open", "options": [], "hint": "", "points": 2,
            "prompt": "Give one benefit and explain it.", "source_refs": ["teacher-provenance"],
        }]
        self.keys = [{
            "id": "test-q01", "answer": "PRIVATE model answer", "feedback": "PRIVATE feedback",
            "rubric": [{"criterion": "PRIVATE benefit", "points": 1}, {"criterion": "PRIVATE explanation", "points": 1}],
            "grading_rule": "Only award an explanation for a valid benefit.",
            "marking_model": {"type": "paired", "pairs": 1, "marks_per_pair": 2, "explanation_requires_benefit": True},
        }]
        self.content = "# Chapter assessment\n\nAnswer independently. Suggested time: 35 minutes.\n"

    def import_exam(self, *, dry_run=False):
        return import_portable_assessment(
            self.chapter, self.unit, self.questions, self.keys, self.content, dry_run=dry_run,
        )

    def test_exam_admin_lists_only_standalone_exams_even_when_titles_match(self):
        assessment = self.publish_for_student()
        standalone = Exam.objects.create(
            title=assessment.title, subject=assessment.subject, grade=10, mode=Exam.Mode.FIXED,
            question_count=1, total_points=1,
        )
        self.client.force_login(self.teacher)
        url = reverse("admin:exams_exam_changelist")
        for filters in ({}, {"q": assessment.title}, {"grade__exact": 10}):
            with self.subTest(filters=filters):
                page = self.client.get(url, filters)
                self.assertEqual(page.status_code, 200)
                listing = page.context["cl"]
                self.assertEqual(list(listing.result_list), [standalone])
                self.assertEqual(listing.full_result_count, 1)
                self.assertNotContains(page, reverse("admin:exams_exam_change", args=[assessment.pk]))
        self.assertContains(self.client.get(reverse("admin:exams_exam_change", args=[standalone.pk])),
                            "Show the exam in the list")
        self.client.post(url, {"action": "delete_selected", "index": "0", "post": "yes",
                               "_selected_action": str(assessment.pk)})
        self.chapter.refresh_from_db()
        self.assertEqual(self.chapter.assessment_id, assessment.pk)
        self.assertTrue(Exam.objects.get(pk=assessment.pk).published)

    def test_draft_import_is_read_only_on_preview_and_idempotent_after_teacher_changes_timer(self):
        self.assertIsNone(self.import_exam(dry_run=True))
        self.assertFalse(Exam.objects.exists())
        exam = self.import_exam()
        self.chapter.assessment = exam
        self.chapter.save(update_fields=["assessment"])
        self.assertFalse(exam.published)
        self.assertFalse(exam.answers_released)
        self.assertEqual(exam.duration_minutes, 35)
        self.assertEqual(exam.student_instructions, "Answer independently.")
        self.assertEqual(exam.portable_data["content"], self.content)
        self.assertEqual(validate_stored_questions(exam)[1:], (1, 2))
        self.client.force_login(self.teacher)
        url = reverse("admin:exams_exam_change", args=[exam.pk])
        chapter_url = reverse("admin:courses_section_change", args=[self.chapter.pk])
        self.assertNotContains(self.client.get(reverse("admin:exams_exam_changelist")), exam.title)
        self.assertContains(self.client.get(chapter_url), url)
        settings = self.client.get(url)
        self.assertContains(settings, chapter_url)
        self.assertContains(settings, "Assessment settings")
        self.assertNotContains(settings, "Show the exam in the list")
        self.assertNotContains(settings, 'name="_addanother"')
        self.assertEqual(self.client.get(reverse("admin:exams_exam_history", args=[exam.pk])).status_code, 200)
        self.assertRedirects(self.client.post(url, {"duration_minutes": "40"}), chapter_url)
        exam.refresh_from_db()
        self.assertEqual(exam.duration_minutes, 40)
        self.assertEqual(self.import_exam().pk, exam.pk)
        self.assertEqual(exam.questions.count(), 1)
        self.assertEqual(self.client.post(reverse("admin:exams_exam_upload_questions", args=[exam.pk])).status_code, 403)

        preview = self.client.get(reverse("exam_preview", args=[exam.pk]))
        self.assertContains(preview, "40 minutes")
        self.assertContains(preview, "Give one benefit and explain it.")
        self.assertNotContains(preview, "PRIVATE")
        self.assertNotContains(preview, "teacher-provenance")

        self.keys[0]["answer"] = "Changed key"
        with self.assertRaises(ValidationError):
            self.import_exam()

    def test_chapter_editor_can_preview_and_edit_only_the_draft_timer(self):
        exam = self.import_exam()
        self.chapter.assessment = exam
        self.chapter.save(update_fields=["assessment"])
        editor = get_user_model().objects.create_user("chapter-staff@example.invalid", is_staff=True)
        editor.user_permissions.add(Permission.objects.get(content_type__app_label="courses", codename="change_section"))
        self.client.force_login(editor)
        preview_url = reverse("exam_preview", args=[exam.pk])
        duration_url = reverse("admin:courses_section_assessment_duration", args=[self.chapter.pk])
        admin_url = reverse("admin:exams_exam_change", args=[exam.pk])
        preview = self.client.get(preview_url)
        self.assertContains(preview, "35 minutes")
        self.assertNotContains(preview, "PRIVATE")
        self.assertEqual(self.client.post(duration_url, {"duration_minutes": 42}).status_code, 403)

        editor.user_permissions.add(Permission.objects.get(content_type__app_label="exams", codename="change_exam"))
        self.assertNotContains(self.client.get(reverse("admin:courses_section_change", args=[self.chapter.pk])), admin_url)
        self.assertEqual(self.client.get(duration_url).status_code, 405)
        self.assertEqual(self.client.get(admin_url).status_code, 403)
        self.assertEqual(self.client.post(duration_url, {"duration_minutes": 42, "published": True}).status_code, 302)
        exam.refresh_from_db()
        self.assertEqual(exam.duration_minutes, 42)
        self.assertFalse(exam.published)
        self.assertContains(self.client.get(preview_url), "42 minutes")

        exam.published = True
        exam.save(update_fields=["published"])
        self.assertEqual(self.client.post(duration_url, {"duration_minutes": 45}).status_code, 403)

    def publish_for_student(self):
        self.unit["id"] = Exam.SYSTEM_SOFTWARE_UNIT_ID
        exam = self.import_exam()
        exam.published = True
        exam.save(update_fields=["published"])
        self.chapter.assessment = exam
        self.chapter.published = True
        self.chapter.save(update_fields=["assessment", "published"])
        self.chapter.course.published = True
        self.chapter.course.save(update_fields=["published"])
        user = get_user_model().objects.create_user("chapter-learner")
        self.learner = Student.objects.create(user=user, name="Learner", grade=10, password_change_required=False)
        self.client.force_login(user)
        self.entry = reverse("chapter_assessment", args=[self.chapter.course_id, self.chapter.pk])
        return exam

    def test_direct_entry_only_starts_on_post_and_keeps_answers_across_tabs(self):
        exam = self.publish_for_student()
        self.assertContains(self.client.get(reverse("enter")), self.entry)
        for _ in range(2):
            page = self.client.get(self.entry)
            self.assertContains(page, 'action="' + self.entry + '"')
            self.assertContains(page, "35 minutes")
            self.assertNotContains(page, "PRIVATE")
            self.assertNotContains(page, "Give one benefit")
            self.assertNotContains(page, "code from")
            self.assertNotContains(page, "<nav>")
        self.assertFalse(Invitation.objects.exists())
        self.assertFalse(Attempt.objects.exists())
        session = self.client.session
        session["invitation_id"] = 991
        session.save()
        page = self.client.post(self.entry, follow=True)
        self.assertEqual(page.redirect_chain, [(self.entry, 302)])
        self.assertContains(page, "Give one benefit")
        self.assertNotContains(page, "PRIVATE")
        self.assertNotContains(page, "teacher-provenance")
        self.assertEqual(self.client.session["invitation_id"], 991)
        attempt = Attempt.objects.get(invitation__student=self.learner, invitation__exam=exam)
        self.assertAlmostEqual((attempt.deadline_at - attempt.started_at).total_seconds(), 2100, delta=5)
        clone = attempt.invitation.questions.get()
        self.assertEqual(attempt.question_ids, [clone.pk])
        self.assertEqual(clone.curriculum_id, "test-q01")
        self.assertEqual(clone.interaction["marking_model"], self.keys[0]["marking_model"])
        data = {"attempt_id": attempt.pk, f"q_{clone.pk}": "Saved draft"}
        self.assertTrue(self.client.post(reverse("exam_save"), data).json()["saved"])
        self.assertContains(self.client.post(self.entry, follow=True), "Saved draft")
        self.assertEqual(Attempt.objects.get().deadline_at, attempt.deadline_at)
        self.assertEqual(Invitation.objects.count(), 1)
        self.client.post(reverse("exam_submit"), data)
        status = self.client.post(self.entry, follow=True)
        self.assertContains(status, "after your teacher releases them")
        self.assertContains(status, "Assessment result")
        self.assertNotContains(status, "PRIVATE")
        self.assertNotContains(status, "data-exam-start")
        self.assertEqual(Attempt.objects.get().status, Attempt.Status.PENDING)
        self.assertEqual(Invitation.objects.count(), 1)

    def test_direct_start_checks_publication_and_eligibility_again(self):
        exam = self.publish_for_student()
        self.assertContains(self.client.get(self.entry), "Start assessment")
        for obj in (exam, self.chapter, self.chapter.course):
            obj.published = False
            obj.save(update_fields=["published"])
            self.assertNotContains(self.client.get(reverse("enter")), self.entry)
            self.assertEqual(self.client.get(self.entry).status_code, 404)
            self.assertEqual(self.client.post(self.entry).status_code, 404)
            obj.published = True
            obj.save(update_fields=["published"])
        self.learner.grade = 9
        self.learner.save(update_fields=["grade"])
        self.assertEqual(self.client.post(self.entry).status_code, 404)
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.post(self.entry).status_code, 403)
        self.client.logout()
        self.assertRedirects(self.client.get(self.entry), reverse("login") + "?next=" + self.entry)
        self.assertFalse(Invitation.objects.exists())

    def test_direct_paper_failure_rolls_back_and_expired_attempt_cannot_restart(self):
        exam = self.publish_for_student()
        Exam.objects.filter(pk=exam.pk).update(question_count=2)
        self.assertContains(self.client.post(self.entry), "Your timer has not started")
        self.assertFalse(Invitation.objects.exists())
        Exam.objects.filter(pk=exam.pk).update(question_count=1, duration_minutes=42)
        self.client.post(self.entry)
        attempt = Attempt.objects.get()
        self.assertAlmostEqual((attempt.deadline_at - attempt.started_at).total_seconds(), 2520, delta=5)
        Attempt.objects.update(deadline_at=timezone.now() - timedelta(seconds=1))
        self.assertContains(self.client.post(self.entry, follow=True), "after your teacher releases them")
        self.assertEqual(Attempt.objects.get().status, Attempt.Status.PENDING)

    def test_direct_assessment_does_not_consume_shared_code_or_unlock_other_exams(self):
        exam = self.publish_for_student()
        regular = Exam.objects.create(title="Class exam", grade=10, subject="Computer Science",
                                      question_count=1, total_points=1, published=True)
        shared = SharedCode.objects.create(code_hash="shared-fixture", created_by=self.teacher,
                                           expires_at=timezone.now() + timedelta(hours=1))
        session = self.client.session
        session["shared_code_id"] = shared.pk
        session.save()
        choose = reverse("choose_exam")
        self.assertContains(self.client.get(choose), regular.title)
        self.assertNotContains(self.client.get(choose), exam.title)
        self.assertEqual(self.client.post(choose, {"exam_id": exam.pk}).status_code, 200)
        self.assertFalse(shared.invitations.exists())
        self.assertEqual(self.client.get(reverse("exam_session")).status_code, 404)
        self.chapter.assessment = regular
        self.chapter.save(update_fields=["assessment"])
        self.assertEqual(self.client.post(self.entry).status_code, 404)
        self.assertEqual(self.client.post(choose, {"exam_id": regular.pk}).status_code, 302)
        self.assertEqual(shared.invitations.get().exam_id, regular.pk)

    def test_retake_requires_a_personal_invitation(self):
        exam = self.import_exam()
        exam.published = True
        exam.save(update_fields=["published"])
        user = get_user_model().objects.create_user("retake-learner@example.invalid")
        student = Student.objects.create(user=user, name="Learner", grade=10, password_change_required=False)
        expires = timezone.now() + timedelta(hours=1)
        codes = [SharedCode.objects.create(code_hash=f"shared-{i}", expires_at=expires, created_by=self.teacher)
                 for i in range(3)]
        invitations = [Invitation.objects.create(
            student=student, exam=exam, shared_code=code, created_by=self.teacher, code_hash=f"invitation-{i}",
            expires_at=expires,
        ) for i, code in enumerate([codes[0], codes[1], None])]
        for _ in invitations:
            call_command("prepare_invitations", once=True)
        self.client.force_login(user)
        url = reverse("exam_session")
        for index, invitation in enumerate(invitations):
            session = self.client.session
            session["invitation_id"] = invitation.pk
            session.save()
            response = self.client.post(url)
            if index == 1:
                self.assertContains(response, "personal code to retake")
                self.assertFalse(Attempt.objects.filter(invitation=invitation).exists())
            else:
                self.assertEqual(response.status_code, 302)
                attempt = Attempt.objects.get(invitation=invitation)
                self.assertAlmostEqual((attempt.deadline_at - attempt.started_at).total_seconds(), 2100, delta=5)
                attempt.status = Attempt.Status.DONE
                attempt.save(update_fields=["status"])

        session = self.client.session
        session["shared_code_id"] = codes[2].pk
        session.save()
        self.assertContains(self.client.post(reverse("choose_exam"), {"exam_id": exam.pk}), "personal code to retake")
        self.assertFalse(codes[2].invitations.exists())

    def test_system_software_layout_keeps_navigation_inside_the_attempt(self):
        self.unit["id"] = "9618-5-u20"
        exam = self.import_exam()
        self.chapter.assessment = exam
        self.chapter.save(update_fields=["assessment"])
        self.client.force_login(self.teacher)
        preview = self.client.get(reverse("exam_preview", args=[exam.pk]))
        self.assertContains(preview, "Unit 20")
        self.assertContains(preview, "exams/assessment.css")
        self.assertContains(preview, "35 minutes")
        self.assertNotContains(preview, 'name="answer_version"')
        self.assertNotContains(preview, 'id="save-status"')
        self.assertNotContains(preview, 'id="exam-submit-confirmation"')
        self.assertNotContains(preview, "PRIVATE")
        self.assertNotContains(preview, "teacher-provenance")

        # This disposable exam is selectable while its chapter is still a draft.
        exam.published = True
        exam.save(update_fields=["published"])
        user = get_user_model().objects.create_user("assessment-learner@example.invalid")
        learner = Student.objects.create(user=user, name="Learner", grade=10, password_change_required=False)
        self.client.force_login(user)
        invitation = Invitation.objects.create(
            exam=exam, student=learner, created_by=self.teacher, code_hash="exam-layout-fixture",
            expires_at=timezone.now() + timedelta(hours=1),
        )
        call_command("prepare_invitations", once=True)
        session = self.client.session
        session["invitation_id"] = invitation.pk
        session.save()
        exam_url = reverse("exam_session")
        chapter_url = reverse("section_detail", args=[self.chapter.course_id, self.chapter.pk])
        ready = self.client.get(exam_url)
        self.assertContains(ready, "exams/assessment.css")
        self.assertNotContains(ready, chapter_url)

        self.chapter.course.published = True
        self.chapter.course.save(update_fields=["published"])
        self.chapter.published = True
        self.chapter.save(update_fields=["published"])
        self.assertContains(self.client.get(exam_url), chapter_url)
        live = self.client.post(exam_url, follow=True)
        self.assertContains(live, 'href="#assessment-map"')
        self.assertContains(live, 'data-answer-progress max="1"')
        self.assertContains(live, 'data-exam-questions hidden')
        self.assertContains(live, 'id="countdown"')
        self.assertContains(live, 'id="save-status"', count=1)
        self.assertContains(live, 'data-submit-missing hidden')
        self.assertContains(live, 'data-first-missing')
        self.assertContains(live, 'aria-describedby="exam-missing-list"')
        self.assertNotContains(live, chapter_url)
        self.assertNotContains(live, "<nav>")
        self.assertNotContains(live, "PRIVATE")

        self.client.post(reverse("exam_submit"), {"attempt_id": invitation.attempt.pk})
        result = self.client.get(reverse("exam_result_history", args=[invitation.attempt.pk]))
        self.assertContains(result, "after your teacher releases them")
        self.assertContains(result, chapter_url)
        self.assertNotContains(result, "PRIVATE")
        self.assertNotContains(result, 'class="result-score"')

    def test_assessment_advice_is_saved_but_private_until_release(self):
        exam = self.publish_for_student()
        self.client.post(self.entry)
        attempt = Attempt.objects.get(invitation__student=self.learner)
        key = str(attempt.question_ids[0])
        self.client.post(reverse("exam_submit"), {"attempt_id": attempt.pk, "q_" + key: "Reusable code."})
        attempt.refresh_from_db()
        grade = {
            "score": 1, "criteria": [1, 0], "explanation": "Awarded 1 of 2 marks.",
            "feedback": "You identified <reuse> but did not explain its benefit.",
            "suggestion": "Explain which work the developer can skip.",
            "review_reason": "Private grading trace",
        }
        with patch("exams.grading.grade_open", return_value=grade):
            grade_attempt(attempt)
        attempt.refresh_from_db()
        self.assertEqual(attempt.grades[key]["feedback"], grade["feedback"])
        self.assertEqual(attempt.grades[key]["suggestion"], grade["suggestion"])
        url = reverse("exam_result_history", args=[attempt.pk])
        for published in (True, False):
            exam.published = published
            exam.save(update_fields=["published"])
            hidden = self.client.get(url)
            self.assertNotContains(hidden, "You identified")
            self.assertNotContains(hidden, grade["suggestion"])
            self.assertNotContains(hidden, "PRIVATE")

        exam.answers_released = True
        exam.save(update_fields=["answers_released"])
        released = self.client.get(url)
        self.assertContains(released, "You identified &lt;reuse&gt;", count=1)
        self.assertContains(released, grade["suggestion"], count=1)
        self.assertNotContains(released, grade["explanation"])
        self.assertNotContains(released, grade["review_reason"])
        self.assertNotContains(released, "teacher-provenance")
        self.assertNotContains(released, self.keys[0]["grading_rule"])
        self.assertIn("no-store", released.headers["Cache-Control"])
        exam.answers_released = False
        exam.save(update_fields=["answers_released"])
        self.assertNotContains(self.client.get(url), grade["suggestion"])

    def test_fixed_copy_keeps_model_and_feedback_requires_teacher_release(self):
        exam = self.import_exam()
        # An isolated test deliberately starts an exam to exercise the live attempt flow.
        exam.published = True
        exam.save(update_fields=["published"])
        user = get_user_model().objects.create_user("chapter-learner@example.invalid")
        student = Student.objects.create(user=user, name="Learner", grade=10, password_change_required=False)
        invitation = Invitation.objects.create(
            student=student, exam=exam, created_by=self.teacher, code_hash="test-fixture",
            expires_at=timezone.now() + timedelta(hours=1),
        )
        call_command("prepare_invitations", once=True)
        clone = invitation.questions.get()
        self.assertEqual(clone.curriculum_id, "test-q01")
        self.assertEqual(clone.interaction["marking_model"], self.keys[0]["marking_model"])
        attempt = Attempt.objects.create(
            invitation=invitation, status=Attempt.Status.PENDING, question_ids=[clone.pk],
            answers={str(clone.pk): "Reuse existing code."}, submitted_at=timezone.now(),
        )
        with patch("exams.ai.structured_response", side_effect=[
            {"needs_review": True, "criteria": [], "route": "", "feedback": "", "suggestion": ""},
            {"route": "", "criteria": [{"score": 1, "evidence": "Reuse existing code"}, {"score": 0, "evidence": ""}],
             "feedback": "You identified code reuse but did not explain how it benefits a developer.",
             "suggestion": "Describe what the developer no longer needs to write."},
        ]) as grader:
            grade_attempt(attempt)
        self.assertEqual(grader.call_count, 2)
        self.assertEqual(attempt.status, Attempt.Status.DONE)
        self.assertEqual(attempt.score, 1)
        self.assertFalse(GradeAppeal.objects.filter(attempt=attempt).exists())
        self.client.force_login(user)
        result_url = reverse("exam_result_history", args=[attempt.pk])
        exam.published = False
        exam.save(update_fields=["published"])
        unreleased = self.client.get(result_url)
        self.assertContains(unreleased, "after your teacher releases them")
        self.assertNotContains(unreleased, "PRIVATE")
        self.assertNotContains(unreleased, "You identified code reuse")
        self.assertNotContains(unreleased, "Describe what the developer")
        self.assertNotContains(unreleased, "points")
        self.assertContains(self.client.get(reverse("history")), "Awaiting release")
        home = self.client.get(reverse("enter"))
        self.assertContains(home, "Awaiting release")
        self.assertNotContains(home, "Provisional score")
        self.assertNotContains(home, "Awaiting teacher review")
        self.assertEqual(self.client.post(reverse("exam_appeal", args=[attempt.pk, clone.pk]),
                                          {"reason": "Please check again."}).status_code, 403)

        exam.answers_released = True
        exam.save(update_fields=["answers_released"])
        released = self.client.get(result_url)
        self.assertContains(released, "PRIVATE model answer")
        self.assertContains(released, "You identified code reuse", count=1)
        self.assertContains(released, "Describe what the developer", count=1)
        self.assertNotContains(released, "teacher-provenance")
        self.assertNotContains(self.client.get(reverse("enter")), "Provisional score")
