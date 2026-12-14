import os
from datetime import timedelta
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from courses.models import Course, Lesson, Section

from .attempts import prepare_fixed_invitation
from .fixed_questions import validate_stored_questions
from .grading import grade_attempt
from .models import Attempt, Exam, Invitation, SharedCode, Student
from .portable_assessment import import_portable_assessment


class IGCSEAssessmentTests(TestCase):
    def setUp(self):
        self.teacher = get_user_model().objects.create_superuser("igcse-editor@example.invalid")
        self.course = Course.objects.create(
            title="IGCSE 0478", subject="Computer Science", grade=9, created_by=self.teacher,
        )
        self.chapter = Section.objects.create(course=self.course, position=4, title="Software")
        Lesson.objects.create(section=self.chapter, position=1, title="First lesson")
        self.unit = {
            "id": "A01", "chapter_id": "IG0478-C04", "position": 18, "type": "assessment",
            "title": "Chapter 4 Assessment", "untimed": False, "separate_exam": True,
            "suggested_minutes": 50, "attempt_policy": "one_attempt", "feedback_policy": "after_teacher_release",
            "question_count": 1, "marks": 1,
        }
        self.question = {
            "id": "example-a01-choice", "group": "Assessment", "kind": "mcq",
            "options": ["First", "Second", "Third", "Fourth"], "hint": "", "points": 1,
            "prompt": "Choose an option.", "source_refs": ["Private source"],
        }
        self.key = {
            "id": self.question["id"], "answer": 2, "feedback": "Explanation after release",
            "rubric": [{"criterion": "Criterion after release", "points": 1}],
            "original": {"verified_source_references": ["Private key metadata"]},
        }
        self.content = "# Chapter 4 Assessment\n\nTime allowed: 50 minutes. One attempt only."
        user = get_user_model().objects.create_user("igcse-learner@example.invalid")
        self.student = Student.objects.create(user=user, name="Learner", grade=9, password_change_required=False)
        self.client.force_login(user)
        self.entry = reverse("chapter_assessment", args=[self.course.pk, self.chapter.pk])
        self.section = reverse("section_detail", args=[self.course.pk, self.chapter.pk])

    def import_exam(self, *, dry_run=False):
        return import_portable_assessment(
            self.chapter, self.unit, [self.question], [self.key], self.content, dry_run=dry_run,
        )

    def publish(self, exam):
        self.chapter.assessment = exam
        self.chapter.save(update_fields=["assessment"])
        for obj in (self.course, self.chapter, exam):
            obj.published = True
            obj.save(update_fields=["published"])

    def test_draft_preview_and_reimport_preserve_choice_and_teacher_timer(self):
        self.assertIsNone(self.import_exam(dry_run=True))
        self.assertFalse(Exam.objects.exists())
        exam = self.import_exam()
        self.chapter.assessment = exam
        self.chapter.save(update_fields=["assessment"])
        self.assertFalse(exam.published)
        self.assertFalse(exam.answers_released)
        self.assertEqual((exam.grade, exam.duration_minutes, exam.assessment_style), (9, 50, "IGCSE"))
        self.assertEqual(exam.student_instructions, "One attempt only.")
        self.assertEqual(exam.portable_data["content"], self.content)
        self.assertEqual(self.client.post(self.entry).status_code, 404)
        preview = reverse("exam_preview", args=[exam.pk])
        self.assertEqual(self.client.get(preview).status_code, 403)
        self.client.force_login(self.teacher)
        self.assertNotContains(self.client.get(reverse("admin:exams_exam_changelist")), exam.title)
        exam.duration_minutes = 55
        exam.save(update_fields=["duration_minutes"])
        self.assertEqual(self.import_exam().pk, exam.pk)
        self.assertEqual(validate_stored_questions(exam)[1:], (1, 1))
        page = self.client.get(preview)
        self.assertContains(page, "Unit A01")
        self.assertContains(page, "55 minutes")
        self.assertNotContains(page, "50 minutes")
        self.assertContains(page, 'type="radio"', count=4)
        self.assertNotContains(page, "Private")
        self.assertNotContains(page, "after release")
        exam.questions.update(correct_option=2)
        with self.assertRaises(ValidationError):
            validate_stored_questions(exam)

    def test_invalid_choice_key_hint_or_policy_fails_before_import(self):
        for data, field, value in (
            (self.key, "answer", 0), (self.key, "answer", 5), (self.key, "answer", True),
            (self.key, "id", "unrelated"), (self.question, "options", ["A", "A", "B", "C"]),
            (self.question, "hint", "Hidden hint"), (self.unit, "attempt_policy", "unlimited"),
            (self.unit, "feedback_policy", "immediate"), (self.unit, "suggested_minutes", 35),
        ):
            with self.subTest(field=field, value=value), patch.dict(data, {field: value}):
                with self.assertRaises(ValidationError):
                    self.import_exam()
        self.course.grade = 10
        with self.assertRaises(ValidationError):
            self.import_exam()
        self.assertFalse(Exam.objects.exists())

    def test_course_entry_only_for_published_grade_nine_chapter_and_never_shared_codes(self):
        exam = self.import_exam()
        self.publish(exam)
        self.assertContains(self.client.get(reverse("enter")), self.entry)
        self.assertContains(self.client.get(self.section), self.entry)
        for obj in (self.course, self.chapter, exam):
            obj.published = False
            obj.save(update_fields=["published"])
            self.assertNotContains(self.client.get(reverse("enter")), self.entry)
            self.assertEqual(self.client.post(self.entry).status_code, 404)
            obj.published = True
            obj.save(update_fields=["published"])
        self.student.grade = 10
        self.student.save(update_fields=["grade"])
        self.assertEqual(self.client.get(self.entry).status_code, 404)
        self.student.grade = 9
        self.student.save(update_fields=["grade"])
        other = Exam.objects.create(
            grade=9, mode=Exam.Mode.FIXED, title="Unrelated paper", subject=exam.subject, published=True,
            question_count=1, total_points=1, portable_data={"id": "A01", "chapter_id": "other"},
        )
        self.assertFalse(other.is_chapter_assessment)
        code = SharedCode.objects.create(
            code_hash="fixture-shared", expires_at=timezone.now() + timedelta(hours=1), created_by=self.teacher,
        )
        session = self.client.session
        session["shared_code_id"] = code.pk
        session.save()
        choose = reverse("choose_exam")
        self.assertContains(self.client.get(choose), other.title)
        self.assertNotContains(self.client.get(choose), exam.title)
        self.client.post(choose, {"exam_id": exam.pk})
        self.assertFalse(Invitation.objects.exists())

    def test_single_timer_and_release_even_if_another_invitation_is_issued(self):
        exam = self.import_exam()
        self.publish(exam)
        ready = self.client.get(self.entry)
        self.assertContains(ready, "Start assessment")
        self.assertContains(ready, "50 minutes")
        self.assertNotContains(ready, self.question["prompt"])
        self.assertFalse(Attempt.objects.exists())
        live = self.client.post(self.entry, follow=True)
        self.assertContains(live, "exams/assessment.css")
        self.assertContains(live, "Unit A01")
        self.assertNotContains(live, "after release")
        self.assertNotContains(live, "Private")
        attempt = Attempt.objects.get()
        self.assertAlmostEqual((attempt.deadline_at - attempt.started_at).total_seconds(), 3000, delta=5)
        question = attempt.invitation.questions.get()
        self.assertEqual((question.curriculum_id, question.correct_option), (self.question["id"], 1))
        self.client.post(reverse("exam_submit"), {"attempt_id": attempt.pk, f"q_{question.pk}": "1"})
        attempt.refresh_from_db()
        with patch("exams.grading.grade_open", side_effect=AssertionError("MCQ must use deterministic grading")):
            grade_attempt(attempt)
        self.assertEqual(attempt.score, 1)
        invitation = Invitation.objects.create(
            exam=exam, student=self.student, created_by=self.teacher, code_hash="fixture-personal",
            expires_at=timezone.now() + timedelta(hours=1),
        )
        prepare_fixed_invitation(invitation)
        session = self.client.session
        session["invitation_id"] = invitation.pk
        session.save()
        result_url = reverse("exam_result_history", args=[attempt.pk])
        for entry in (self.entry, reverse("exam_session")):
            hidden = self.client.post(entry, follow=True)
            self.assertContains(hidden, "after your teacher releases them")
            self.assertNotContains(hidden, "after release")
            self.assertNotContains(hidden, "Private")
            self.assertNotContains(hidden, 'class="result-score"')
            self.assertEqual(Attempt.objects.count(), 1)
        exam.published = False
        exam.save(update_fields=["published"])
        self.assertNotContains(self.client.get(result_url), "after release")
        exam.answers_released = True
        exam.save(update_fields=["answers_released"])
        released = self.client.get(result_url)
        self.assertContains(released, self.section)
        self.assertContains(released, "Explanation after release")
        self.assertNotContains(released, "Private")

    @skipUnless(os.environ.get("TAPSYRMA_IGCSE_CHAPTER_FIXTURE"), "Requires the reviewed IGCSE archive")
    def test_reviewed_archive_assessment(self):
        from courses.igcse_software import read_igcse_software

        unit = read_igcse_software(Path(os.environ["TAPSYRMA_IGCSE_CHAPTER_FIXTURE"])).units[-1]
        exam = import_portable_assessment(self.chapter, unit.metadata, unit.questions, unit.keys, unit.content)
        self.assertEqual(validate_stored_questions(exam)[1:], (19, 35))
        self.assertEqual(exam.questions.filter(kind="open").count(), 18)
        choice = exam.questions.get(kind="mcq")
        authored = unit.questions[choice.slot - 1]
        original_key = unit.keys[choice.slot - 1]["original"]
        self.assertEqual(choice.curriculum_id, authored["id"])
        self.assertEqual(authored["option_ids"][choice.correct_option], original_key["correct_answer"])
        self.assertEqual(choice.model_answer, choice.options[choice.correct_option])
        self.assertFalse(exam.published)
        self.assertFalse(exam.answers_released)
        self.publish(exam)
        live = self.client.post(self.entry, follow=True)
        self.assertContains(live, 'data-curriculum-id="IG0478-C04-A01-', count=19)
        self.assertContains(live, 'type="radio"', count=4)
        self.assertContains(live, "No notes, hints, calculators or external tools.")
        self.assertNotContains(live, "verified_source_references")
        self.assertNotContains(live, "partial_marking")
        self.assertNotContains(live, "accepted_alternatives")
        for key in unit.keys:
            self.assertNotContains(live, key["feedback"])
            for reference in key["original"]["verified_source_references"]:
                self.assertNotContains(live, reference["source_id"])
