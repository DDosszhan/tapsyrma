from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exams.models import Student

from .models import Course, Lesson, LessonAnswer, LessonQuestion, Section


class UnitProgressTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.student = Student.objects.create(
            user=users.create_user("unit-learner"), name="Test student", grade=10,
            password_change_required=False,
        )
        course = Course.objects.create(
            title="Computing", subject="Computer Science", grade=10, published=True,
            created_by=users.create_user("unit-teacher"),
        )
        chapter = Section.objects.create(course=course, title="Software", position=5, published=True)
        cls.lesson = Lesson.objects.create(
            section=chapter, position=9, title="Mastery", unit_id="9618-5-u09", lesson_type=Lesson.Type.MASTERY,
            content_blocks=[
                {"type": "question_group", "title": "First", "question_ids": ["A"]},
                {"type": "question_group", "title": "Second", "question_ids": ["B"]},
            ],
        )
        cls.questions = [
            LessonQuestion.objects.create(
                lesson=cls.lesson, question_id=name, position=index, kind=LessonQuestion.Kind.SHORT,
                prompt=f"Question {name}", accepted_answers="SECRET-ANSWER", points=2,
                metadata={"portable_key": {"feedback": "AFTER-FIRST-PASS"}},
            )
            for index, name in enumerate(["A", "B"], 1)
        ]
        cls.args = [course.pk, chapter.pk, cls.lesson.pk]

    def setUp(self):
        self.client.force_login(self.student.user)

    def submit(self, question, text):
        response = self.client.post(reverse("lesson_answer", args=[*self.args, question.pk]), {
            "answer": text, "revision": question.revision,
        })
        self.assertEqual(response.status_code, 302)

    def test_submit_status_is_only_enabled_for_chapter_lesson_forms(self):
        url = reverse("lesson_detail", args=self.args)
        page = self.client.get(url)
        self.assertContains(page, 'role="status" data-unit-submit-notice', count=1)
        self.assertContains(page, 'data-unit-submit="Submitting…"', count=2)
        self.assertNotContains(page, 'aria-busy="true"')
        self.lesson.unit_id = "other-unit"
        self.lesson.save(update_fields=["unit_id"])
        self.assertNotContains(self.client.get(url), "data-unit-submit")

    def test_in_place_submission_checks_revision_and_never_unlocks_early(self):
        question, other = self.questions
        def submit(card, text, revision=None):
            return self.client.post(reverse("lesson_answer", args=[*self.args, card.pk]), {
                "revision": card.revision if revision is None else revision, "answer": text,
            }, headers={"X-Practice-Update": "1"})

        self.assertEqual(submit(question, "    ").status_code, 422)
        self.assertEqual(submit(question, "first", revision=0).status_code, 409)
        self.assertFalse(LessonAnswer.objects.exists())
        page = submit(question, "first")
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertContains(page, "data-practice-questions")
        self.assertContains(page, 'data-study-status="In progress · 1/2"')
        self.assertNotContains(page, "AFTER-FIRST-PASS")
        self.assertNotContains(page, "SECRET-ANSWER")
        self.assertNotContains(page, "Needs revision")
        self.assertEqual(submit(question, "duplicate").status_code, 409)
        self.assertEqual(LessonAnswer.objects.count(), 1)
        end = submit(other, "second")
        self.assertContains(end, "AFTER-FIRST-PASS", count=2)
        self.assertContains(end, 'data-study-status="Review needed"')
        self.lesson.section.published = False
        self.lesson.section.save(update_fields=["published"])
        self.assertEqual(submit(other, "duplicate").status_code, 404)

    def test_resume_and_grading_labels_only_use_active_revisions(self):
        chapter = reverse("section_detail", args=self.args[:2])
        first, other = self.questions
        self.submit(first, "SECRET-ANSWER")
        LessonAnswer.objects.create(student=self.student, question=other, question_revision=other.revision - 1,
                                    status=LessonAnswer.Status.CORRECT, score=2, answer="old")
        page = self.client.get(chapter)
        self.assertContains(page, f'href="{reverse("lesson_detail", args=self.args)}#question-{other.pk}"')
        self.assertContains(page, "In progress · 1/2")
        self.assertNotContains(page, "Mastered")
        response = LessonAnswer.objects.create(student=self.student, question=other,
                                                question_revision=other.revision, answer="pending")
        self.assertContains(self.client.get(chapter), "Awaiting grading")
        response.status = LessonAnswer.Status.REVIEW
        response.save(update_fields=["status"])
        self.assertContains(self.client.get(chapter), "With teacher")
        response.status = LessonAnswer.Status.INCORRECT
        response.score = 1
        response.save(update_fields=["status", "score"])
        self.assertContains(self.client.get(chapter), "Review needed")

    def test_mastery_pending_indicator_is_hidden_before_all_answers(self):
        first, second = self.questions
        LessonAnswer.objects.create(
            student=self.student, question=first, question_revision=first.revision,
            status=LessonAnswer.Status.PENDING, answer="Pending answer",
        )
        url = reverse("lesson_practice", args=self.args)
        page = self.client.get(url)
        self.assertContains(page, 'data-state="submitted"', count=1)
        self.assertNotContains(page, "unit-wait")
        self.assertNotContains(page, "being graded")
        self.submit(second, "incorrect")
        self.assertContains(self.client.get(url), 'class="unit-wait"', count=1)

    def test_progress_never_exposes_mastery_grades_until_all_questions_are_submitted(self):
        first, second = self.questions
        self.submit(first, "incorrect")
        for route in ("lesson_detail", "lesson_practice"):
            page = self.client.get(reverse(route, args=self.args))
            self.assertContains(page, 'id="unit-progress"', count=1)
            self.assertContains(page, 'class="unit-question-link"', count=2)
            self.assertContains(page, 'data-state="submitted"', count=1)
            self.assertContains(page, 'data-state="unanswered"', count=1)
            self.assertContains(page, f'href="#question-{second.pk}">Continue with question 2')
            self.assertNotContains(page, 'data-state="incorrect"')
            self.assertNotContains(page, "AFTER-FIRST-PASS")
            self.assertNotContains(page, "SECRET-ANSWER")
            self.assertNotContains(page, "0/2 points")
        self.submit(second, "incorrect")
        for route in ("lesson_detail", "lesson_practice"):
            page = self.client.get(reverse(route, args=self.args))
            self.assertContains(page, 'data-state="incorrect"', count=2)
            self.assertContains(page, "AFTER-FIRST-PASS")
            self.assertContains(page, "Revision recommended.")
            self.assertContains(page, f'href="#question-{first.pk}">Review question 1')

    def test_practice_partial_updates_progress_after_grading_and_ignores_old_revisions(self):
        self.lesson.lesson_type = Lesson.Type.PRACTICE
        self.lesson.save(update_fields=["lesson_type"])
        first, second = self.questions
        self.submit(first, "SECRET-ANSWER")
        LessonAnswer.objects.create(student=self.student, question=second, question_revision=second.revision - 1,
                                    status=LessonAnswer.Status.CORRECT, answer="Old answer", score=2)
        refresh = reverse("lesson_practice", args=self.args)
        self.assertContains(self.client.get(refresh), "1 of 2 answered")
        answer = LessonAnswer.objects.create(
            student=self.student, question=second, question_revision=second.revision,
            status=LessonAnswer.Status.PENDING, answer="Pending answer",
        )
        page = self.client.get(refresh)
        self.assertContains(page, "2 of 2 answered")
        self.assertContains(page, 'data-state="pending"')
        self.assertContains(page, 'class="unit-wait"', count=1)
        self.assertNotContains(page, "Latest answers")
        answer.status = LessonAnswer.Status.INCORRECT
        answer.score = 1
        answer.save(update_fields=["status", "score"])
        page = self.client.get(refresh)
        self.assertContains(page, "Partial credit")
        self.assertNotContains(page, "unit-wait")
        self.assertContains(page, "Latest answers · 3/4 points")
        self.assertContains(page, f'href="#question-{second.pk}">Review question 2')
