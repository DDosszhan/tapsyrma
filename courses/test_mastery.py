from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exams.models import Student

from .mastery import first_pass_submitted, objective_mastery, unit_mastery
from .models import Course, Lesson, LessonAnswer, LessonQuestion, Section


class MasteryMetricsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        teacher = get_user_model().objects.create_user("mastery-teacher@example.invalid")
        cls.course = Course.objects.create(
            title="Computing", subject="Computer Science", grade=10, created_by=teacher, published=True,
        )
        cls.chapter = Section.objects.create(course=cls.course, title="Chapter", published=True)
        cls.topic = Section.objects.create(course=cls.course, parent=cls.chapter, title="Topic")
        cls.lesson = Lesson.objects.create(
            section=cls.topic, title="Mastery", lesson_type=Lesson.Type.MASTERY, objective_ids=["O1", "O2", "O3"],
        )
        cls.primary = LessonQuestion.objects.create(
            lesson=cls.lesson, position=1, kind=LessonQuestion.Kind.SHORT, prompt="Question", points=4,
            accepted_answers="Example", objective_ids=["O1"],
        )
        cls.secondary = LessonQuestion.objects.create(
            lesson=cls.lesson, position=2, kind=LessonQuestion.Kind.SHORT, prompt="Question", points=1,
            accepted_answers="Example", objective_ids=["O2"],
        )
        cls.learner = cls.student("learner")

    @staticmethod
    def student(name, *, grade=10, active=True):
        user = get_user_model().objects.create_user(f"{name}@example.invalid", is_active=active)
        return Student.objects.create(user=user, name=name, grade=grade, password_change_required=False)

    @staticmethod
    def answer(student, question, score, *, revision=None):
        if score is None:
            status = LessonAnswer.Status.PENDING
        else:
            status = LessonAnswer.Status.CORRECT if score == question.points else LessonAnswer.Status.INCORRECT
        return LessonAnswer.objects.create(
            student=student, question=question, status=status, score=score, answer="Example",
            question_revision=question.revision if revision is None else revision,
        )

    def test_first_pass_keeps_pending_marks_and_counts_retries_separately(self):
        self.answer(self.learner, self.primary, 4)
        self.assertFalse(first_pass_submitted(self.learner, self.lesson))
        first_secondary = self.answer(self.learner, self.secondary, None)
        self.answer(self.learner, self.secondary, 1)

        report = unit_mastery(self.learner, self.lesson)
        self.assertTrue(first_pass_submitted(self.learner, self.lesson))
        self.assertTrue(report.first_pass_submitted)
        self.assertIsNone(report.first_points)
        self.assertEqual(report.best_points, 5)
        self.assertEqual(report.submissions, 3)
        self.assertFalse(report.mastered)

        LessonAnswer.objects.filter(pk=first_secondary.pk).update(status=LessonAnswer.Status.INCORRECT, score=0)
        report = unit_mastery(self.learner, self.lesson)
        self.assertEqual(report.first_points, 4)
        self.assertEqual(report.possible_points, 5)
        self.assertTrue(report.mastered)

    def test_higher_retry_and_old_revision_do_not_replace_first_score(self):
        self.answer(self.learner, self.primary, 4, revision=self.primary.revision - 1)
        self.answer(self.learner, self.primary, 3)
        self.answer(self.learner, self.primary, 4)
        self.answer(self.learner, self.secondary, 0)
        self.answer(self.learner, self.secondary, 1)

        report = unit_mastery(self.learner, self.lesson)
        self.assertEqual((report.first_points, report.best_points, report.submissions), (3, 5, 4))
        self.assertFalse(report.mastered)

    def test_mastery_withholds_feedback_and_retries_until_first_pass_is_submitted(self):
        self.client.force_login(self.learner.user)
        args = [self.course.pk, self.topic.pk, self.lesson.pk]
        lesson_url = reverse("lesson_detail", args=args)
        refresh_url = reverse("lesson_practice", args=args)

        def submit(question, text, previous=0):
            return self.client.post(reverse("lesson_answer", args=[*args, question.pk]), {
                "answer": text, "revision": question.revision, "previous_answer_id": previous,
            })

        self.assertEqual(submit(self.primary, "wrong").status_code, 302)
        first = self.primary.answers.get()
        for url in (lesson_url, refresh_url):
            response = self.client.get(url)
            self.assertContains(response, "Answer submitted.")
            self.assertNotContains(response, "0/4 points")
            self.assertNotContains(response, 'class="practice-result is-incorrect"')
            self.assertNotContains(response, "Try again")

        explain = reverse("lesson_explain", args=[*args, self.primary.pk, first.pk])
        self.assertEqual(self.client.post(explain).status_code, 302)
        first.refresh_from_db()
        self.assertEqual(first.explanation_status, LessonAnswer.ExplanationStatus.NONE)
        self.assertEqual(submit(self.primary, "Example", first.pk).status_code, 302)
        self.assertEqual(self.primary.answers.count(), 1)

        self.assertEqual(submit(self.secondary, "Example").status_code, 302)
        self.assertContains(self.client.get(lesson_url), "Revision recommended.")
        self.assertContains(self.client.get(refresh_url), "0/4 points")
        self.assertEqual(submit(self.primary, "Example", first.pk).status_code, 302)

        report = unit_mastery(self.learner, self.lesson)
        self.assertEqual((report.first_points, report.best_points, report.submissions), (1, 5, 3))
        page = self.client.get(lesson_url)
        self.assertContains(page, "Revision recommended.")
        self.assertNotContains(page, "Mastery achieved.")
        self.assertContains(page, "<dd>1/5</dd>", html=True)
        self.assertContains(page, "<dd>5/5</dd>", html=True)

    def test_teacher_summary_scopes_grade_accounts_current_versions_and_first_answers(self):
        same_grade = self.student("another-learner")
        other_grade = self.student("different-grade", grade=11)
        inactive = self.student("inactive", active=False)
        for student in (other_grade, inactive):
            self.answer(student, self.primary, 4)
        self.answer(self.learner, self.primary, 4, revision=self.primary.revision - 1)
        self.answer(self.learner, self.primary, 2)
        self.answer(self.learner, self.primary, 4)
        self.answer(same_grade, self.primary, None)
        self.answer(same_grade, self.primary, 4)
        self.answer(same_grade, self.secondary, 0)

        report = objective_mastery(self.chapter)
        self.assertEqual(report.cohort_size, 2)
        o1, o2, o3 = report.objectives
        self.assertEqual((o1.objective_id, o1.percent, o1.assessed_students, o1.graded_responses), ("O1", 50, 1, 1))
        self.assertEqual((o2.objective_id, o2.percent), ("O2", 0))
        self.assertEqual((o3.objective_id, o3.question_count, o3.percent), ("O3", 0, None))
