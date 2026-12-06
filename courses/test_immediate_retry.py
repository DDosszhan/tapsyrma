from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from exams.models import Student

from .models import Course, Lesson, LessonAnswer, LessonQuestion, Section


class ImmediateRetryTests(TestCase):
    def test_mcq_and_short_retry_while_optional_explanation_is_in_progress(self):
        users = get_user_model().objects
        teacher = users.create_user("teacher@example.invalid")
        learner = users.create_user("learner@example.invalid")
        student = Student.objects.create(user=learner, name="Learner", grade=9, password_change_required=False)
        course = Course.objects.create(title="Computing", subject="Computing", grade=9,
                                       published=True, created_by=teacher)
        section = Section.objects.create(course=course, title="Logic", published=True)
        lesson = Lesson.objects.create(section=section, title="Logic gates")
        choice = LessonQuestion.objects.create(
            lesson=lesson, kind=LessonQuestion.Kind.MCQ, prompt="Which is a logic gate?",
            option_a="AND", option_b="EQUAL", option_c="SPLIT", option_d="COPY", correct_option=1,
        )
        short = LessonQuestion.objects.create(
            lesson=lesson, position=2, kind=LessonQuestion.Kind.SHORT,
            prompt="Write the opposite of 1 in binary logic.", accepted_answers="0",
        )
        self.client.force_login(learner)

        for question, wrong, correct in ((choice, "2", "1"), (short, "1", "0")):
            with self.subTest(kind=question.kind):
                args = [course.pk, section.pk, lesson.pk, question.pk]
                submit = reverse("lesson_answer", args=args)
                self.assertEqual(self.client.post(submit, {"answer": wrong, "revision": question.revision}).status_code,
                                 302)
                first = LessonAnswer.objects.get(student=student, question=question)
                self.assertEqual((first.status, first.score, first.explanation_status),
                                 (LessonAnswer.Status.INCORRECT, 0, LessonAnswer.ExplanationStatus.NONE))

                explain = reverse("lesson_explain", args=[*args, first.pk])
                self.assertEqual(self.client.post(explain).status_code, 302)
                first.refresh_from_db()
                self.assertEqual(first.explanation_status, LessonAnswer.ExplanationStatus.PENDING)
                if question == short:
                    # Also cover retry after the worker has already claimed an explanation.
                    first.explanation_status = LessonAnswer.ExplanationStatus.GENERATING
                    first.save(update_fields=["explanation_status"])

                retry = {"answer": correct, "revision": question.revision, "previous_answer_id": first.pk}
                self.assertEqual(self.client.post(submit, retry).status_code, 302)
                latest = LessonAnswer.objects.filter(student=student, question=question).first()
                self.assertNotEqual(latest.pk, first.pk)
                self.assertEqual((latest.status, latest.score), (LessonAnswer.Status.CORRECT, question.points))
