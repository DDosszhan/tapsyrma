from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from exams.models import Student

from .models import (
    Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, PortableChapterSource, ReviewProgress, Section,
)


class ReviewViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.teacher = users.create_user("review-teacher@example.invalid")
        cls.student = cls.make_student("review-learner")
        cls.other_student = cls.make_student("another-review-learner")
        cls.course = Course.objects.create(
            title="Computing", subject="Computer Science", grade=10, published=True, created_by=cls.teacher,
        )
        cls.chapter = Section.objects.create(course=cls.course, title="Data representation", published=True)
        cls.lesson = Lesson.objects.create(section=cls.chapter, title="Binary numbers", lesson_type="practice")
        cls.question = LessonQuestion.objects.create(
            lesson=cls.lesson, kind="short", points=1, prompt="Enter the test binary answer.",
            accepted_answers="private-review-key", objective_ids=["CS.BINARY"],
        )

    @classmethod
    def make_student(cls, username, *, grade=10):
        user = get_user_model().objects.create_user(f"{username}@example.invalid")
        return Student.objects.create(user=user, name=username, grade=grade, password_change_required=False)

    def setUp(self):
        self.client.force_login(self.student.user)
        self.dashboard = reverse("course_review")

    def mistake(self, question=None, *, student=None):
        question = question or self.question
        return LessonAnswer.objects.create(
            student=student or self.student, question=question, question_revision=question.revision,
            status=LessonAnswer.Status.INCORRECT, answer="Earlier incorrect answer", score=0, criteria_scores=[0],
        )

    def get_start(self):
        response = self.client.get(self.dashboard)
        self.assertEqual(response.status_code, 200)
        hrefs = [row["start_url"] for row in response.context["recommendations"] if row["start_url"]]
        self.assertEqual(len(hrefs), 1)
        return hrefs[0]

    def test_feedback_and_schedule_are_separate_from_lesson_history(self):
        mistake = self.mistake()
        original_progress = LessonProgress.objects.create(student=self.student, lesson=self.lesson)
        first_url = self.get_start()
        exercise = self.client.get(first_url)
        self.assertContains(exercise, "Enter the test binary answer.")
        self.assertContains(exercise, 'name="answer"')
        self.assertNotContains(exercise, "private-review-key")
        self.assertRegex(exercise.content.decode(), r"/static/courses/question-widgets\.js\?v=[0-9a-f]{16}")

        invalid = self.client.post(first_url, {"answer": ""})
        self.assertContains(invalid, 'role="alert"')
        self.assertFalse(ReviewProgress.objects.filter(review_count__gt=0).exists())

        wrong = self.client.post(first_url, {"answer": "Wrong answer"}, follow=True)
        self.assertContains(wrong, "Keep practising")
        self.assertContains(wrong, "Wrong answer")
        self.assertNotContains(wrong, "private-review-key")
        self.assertContains(wrong, "0/1 point")
        schedule = ReviewProgress.objects.get(student=self.student, course=self.course)
        first_due = schedule.due_at
        self.assertGreater(first_due, timezone.now())
        self.assertEqual((schedule.review_count, schedule.streak), (1, 0))
        self.assertNotContains(self.client.get(self.dashboard), "Start review")

        # A repeat POST from the same browser only returns its existing result.
        self.assertRedirects(self.client.post(first_url, {"answer": "private-review-key"}), first_url)
        schedule.refresh_from_db()
        self.assertEqual((schedule.review_count, schedule.streak, schedule.due_at), (1, 0, first_due))

        ReviewProgress.objects.filter(pk=schedule.pk).update(due_at=timezone.now() - timedelta(minutes=1))
        second_url = self.get_start()
        self.assertNotEqual(second_url, first_url)
        # A fresh browser has no receipt, so the signed old review count protects against replay.
        fresh = Client()
        fresh.force_login(self.student.user)
        self.assertRedirects(fresh.post(first_url, {"answer": "private-review-key"}), self.dashboard)
        correct = self.client.post(second_url, {"answer": "private-review-key"}, follow=True)
        self.assertContains(correct, "1/1 point")
        self.assertContains(correct, "Next review from")
        schedule.refresh_from_db()
        self.assertEqual((schedule.review_count, schedule.streak), (2, 1))
        self.assertGreater(schedule.due_at, first_due)

        self.assertQuerySetEqual(LessonAnswer.objects.filter(student=self.student), [mistake])
        self.assertQuerySetEqual(LessonProgress.objects.filter(student=self.student), [original_progress])
        original_progress.refresh_from_db()
        self.assertIsNone(original_progress.completed_at)

    def test_prefers_a_related_question_and_reuses_structured_controls(self):
        self.mistake()
        related = LessonQuestion.objects.create(
            lesson=self.lesson, position=2, kind="trace_table", points=1,
            objective_ids=["CS.BINARY"], prompt="Trace the binary value.",
            interaction={"headers": ["Step", "Value"], "rows": [["1", None]], "answers": [["0101"]]},
        )
        url = self.get_start()
        exercise = self.client.get(url)
        self.assertContains(exercise, "Trace the binary value.")
        self.assertContains(exercise, f'name="q_{related.pk}_0"')
        self.assertNotContains(exercise, "0101")
        result = self.client.post(url, {f"q_{related.pk}_0": "0101"}, follow=True)
        self.assertContains(result, "1/1 point")
        self.assertContains(result, "Trace the binary value.")
        self.assertContains(result, "0101")
        self.assertNotContains(result, "Enter the test binary answer.")
        self.assertEqual(ReviewProgress.objects.get(student=self.student).review_count, 1)
        self.assertFalse(related.answers.exists())

    def test_one_matching_exercise_for_five_topics_with_student_only_receipt(self):
        identifiers = ["LT07", "LT08", "LT11", "LT12", "LT15"]
        PortableChapterSource.objects.create(
            section=self.chapter, sha256="a" * 64, metadata={
                "objectives": [{"id": code, "title": f"Topic {i}", "notes": "private objectives note"}
                               for i, code in enumerate(identifiers)],
                "source_register": "private sources",
            },
        )
        question = LessonQuestion.objects.create(
            lesson=self.lesson, position=2, kind="matching", points=4, prompt="Match five tools.",
            objective_ids=identifiers, structured_options=["One", "Two", "Three", "Four", "Five"],
            interaction={"left": ["A", "B", "C", "D", "E"], "answers": [1, 2, 0, 4, 3],
                         "scoring_rule": "score_lookup", "correct_count_to_marks": [0, 0, 1, 2, 3, 4]},
            metadata={"portable_key": {"feedback": "private feedback"}},
        )
        original = self.mistake(question)
        start = self.get_start()
        dashboard = self.client.get(self.dashboard)
        self.assertEqual(len(dashboard.context["recommendations"]), 1)
        self.assertContains(dashboard, "Topic 0 · Topic 1 · Topic 2 · Topic 3 · Topic 4")
        exercise = self.client.get(start)
        self.assertNotContains(exercise, '<dl class="practice-answer-rows">')
        data = {f"q_{question.pk}_{index}": value for index, value in enumerate(["1", "2", "0", "4", "3"])}
        result = self.client.post(start, data, follow=True)
        self.assertContains(result, "4/4 points")
        self.assertContains(result, "Match five tools.")
        self.assertContains(result, "<div><dt>A</dt><dd>Two</dd></div>", html=True)
        self.assertContains(result, "<div><dt>E</dt><dd>Four</dd></div>", html=True)
        for response in (dashboard, exercise, result):
            for hidden in ("private sources", "private objectives note", "private feedback", "LT07"):
                self.assertNotContains(response, hidden)
        after = self.client.get(self.dashboard)
        self.assertEqual(len(after.context["recommendations"]), 1)
        self.assertNotContains(after, "Start review")
        self.assertEqual(ReviewProgress.objects.filter(student=self.student, review_count=1, streak=1).count(), 5)
        self.assertQuerySetEqual(LessonAnswer.objects.all(), [original])
        self.assertEqual(LessonAnswer.objects.get().score, 0)
        self.assertRedirects(self.client.post(start, data), start)
        self.assertFalse(ReviewProgress.objects.filter(review_count__gt=1).exists())
        question.prompt = "Question changed."
        question.save()
        self.assertRedirects(self.client.get(start), self.dashboard)

    def test_previously_signed_review_cannot_silently_advance_a_newly_due_topic(self):
        question = LessonQuestion.objects.create(
            lesson=self.lesson, position=2, kind="short", prompt="Combined prompt",
            objective_ids=["ONE", "TWO"], accepted_answers="Correct",
        )
        self.mistake(question)
        start = self.get_start()
        question.objective_ids = ["ONE", "TWO", "NEW"]
        question.save(update_fields=["objective_ids"])
        self.assertRedirects(self.client.post(start, {"answer": "Correct"}), self.dashboard)
        self.assertFalse(ReviewProgress.objects.exists())
        self.assertNotEqual(self.get_start(), start)

    def test_choice_receipt_shows_the_selected_text_without_hinting_the_key(self):
        question = LessonQuestion.objects.create(
            lesson=self.lesson, position=2, kind="mcq", points=1, prompt="Select one.",
            option_a="Apple", option_b="Banana", option_c="Orange", option_d="Peach",
            correct_option=2, objective_ids=["FOOD"], metadata={"portable_key": {"feedback": "Private note"}},
        )
        self.mistake(question)
        result = self.client.post(self.get_start(), {"answer": "3"}, follow=True)
        self.assertContains(result, "<p><strong>Your answer</strong> Orange</p>", html=True)
        self.assertContains(result, "<summary>View question</summary>", html=True)
        self.assertNotContains(result, "Private note")
        self.assertNotContains(result, "correct_option")

    def test_token_is_student_bound_and_cannot_open_draft_content(self):
        self.mistake()
        url = self.get_start()
        replacement = "A" if url[-2] != "A" else "B"
        self.assertEqual(self.client.get(f"{url[:-2]}{replacement}/").status_code, 404)

        foreign = Client()
        foreign.force_login(self.other_student.user)
        self.assertEqual(foreign.get(url).status_code, 404)
        self.assertEqual(foreign.post(url, {"answer": "private-review-key"}).status_code, 404)

        self.chapter.published = False
        self.chapter.save(update_fields=["published"])
        self.assertNotContains(self.client.get(self.dashboard), "Start review")
        self.assertNotContains(self.client.get(self.dashboard), "Computing")
        self.assertRedirects(self.client.get(url), self.dashboard)
        self.assertRedirects(self.client.post(url, {"answer": "private-review-key"}), self.dashboard)
        self.assertFalse(ReviewProgress.objects.filter(review_count__gt=0).exists())

    def test_empty_recommendations_exclude_unfinished_mastery_and_other_grades(self):
        mastery = Lesson.objects.create(
            section=self.chapter, position=2, title="Independent pass", lesson_type=Lesson.Type.MASTERY,
        )
        first = LessonQuestion.objects.create(
            lesson=mastery, position=1, kind="short", prompt="Mastery prompt", accepted_answers="ok",
            objective_ids=["PRIVATE MASTERY"],
        )
        LessonQuestion.objects.create(
            lesson=mastery, position=2, kind="short", prompt="Remaining prompt", accepted_answers="ok",
        )
        self.mistake(first)
        self.mistake(student=self.other_student)
        grade_nine = Course.objects.create(
            title="Restricted grade", subject="Computer Science", published=True, grade=9, created_by=self.teacher,
        )
        section_nine = Section.objects.create(course=grade_nine, title="Different grade", published=True)
        lesson_nine = Lesson.objects.create(section=section_nine, title="Previously accessible question")
        current_wrong_grade = LessonQuestion.objects.create(
            lesson=lesson_nine, kind="short", prompt="Different grade prompt", accepted_answers="ok",
        )
        self.mistake(current_wrong_grade)
        dashboard = self.client.get(self.dashboard)
        self.assertContains(dashboard, "No topics to review yet")
        self.assertNotContains(dashboard, "Restricted grade")
        self.assertNotContains(dashboard, "PRIVATE MASTERY")
        self.assertContains(dashboard, reverse("course_simulations"))

    def test_legacy_lesson_uses_a_title_and_simulations_are_standalone(self):
        legacy = Lesson.objects.create(section=self.chapter, position=2, title="Legacy binary practice")
        question = LessonQuestion.objects.create(
            lesson=legacy, kind="short", prompt="Enter a binary answer.", accepted_answers="ok",
        )
        self.mistake(question)
        self.assertContains(self.client.get(self.dashboard), "Legacy binary practice")
        self.assertContains(self.client.get(self.get_start()), "Enter a binary answer.")

        simulator_url = reverse("course_simulations")
        anonymous = Client().get(simulator_url)
        self.assertEqual(anonymous.status_code, 302)
        teacher = Client()
        teacher.force_login(self.teacher)
        self.assertEqual(teacher.get(simulator_url).status_code, 403)
        library = self.client.get(simulator_url)
        self.assertContains(library, "Disk defragmentation")
        self.assertContains(library, "Binary place values")
        self.assertContains(library, "Logic gates")
        self.assertContains(library, "Program translation")
        self.assertNotContains(library, "System Software")
        self.assertRegex(library.content.decode(), r"/static/courses/simulations\.js\?v=[0-9a-f]{16}")
