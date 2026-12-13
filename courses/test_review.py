from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from exams.models import Student

from .models import Course, Lesson, LessonAnswer, LessonQuestion, ReviewProgress, Section
from .review import ReviewUnavailable, get_review_path, recommendations, record_review


class AdaptiveReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.teacher = users.create_user("review-teacher@example.test")
        cls.student = Student.objects.create(user=users.create_user("review-learner@example.test"),
                                             name="Review learner", grade=10)
        cls.other_student = Student.objects.create(user=users.create_user("someone-else@example.test"),
                                                   name="Someone else", grade=10)
        cls.course = cls.make_course("Computing")
        cls.chapter = Section.objects.create(course=cls.course, title="Foundations", published=True)
        cls.source = cls.make_question(cls.chapter, "Original practice")
        cls.alternative = cls.make_question(cls.chapter, "Another practice")

    @classmethod
    def make_course(cls, title, *, grade=10, published=True):
        return Course.objects.create(title=title, subject="Computer Science", grade=grade,
                                     created_by=cls.teacher, published=published)

    @staticmethod
    def make_question(section, title, *, objective_ids=("O1",), kind=LessonQuestion.Kind.SHORT,
                      lesson_type=Lesson.Type.PRACTICE, active=True, lesson=None):
        if lesson is None:
            lesson = Lesson.objects.create(
                section=section, title=title, position=section.lessons.count() + 1, lesson_type=lesson_type,
            )
        return LessonQuestion.objects.create(
            lesson=lesson, position=lesson.questions.count() + 1, prompt="Example question",
            kind=kind, points=2, objective_ids=list(objective_ids), active=active, accepted_answers="Example",
        )

    def record_lesson_answer(self, question, score, *, student=None, checked_at=None, revision=None):
        status = LessonAnswer.Status.PENDING
        if score is not None:
            status = LessonAnswer.Status.CORRECT if score == question.points else LessonAnswer.Status.INCORRECT
        return LessonAnswer.objects.create(
            student=student or self.student, question=question, status=status, score=score, answer="Example",
            question_revision=question.revision if revision is None else revision,
            checked_at=checked_at,
        )

    def submit(self, path, score, now, *, revision=None):
        question = path.candidate
        return record_review(
            self.student, path.course.pk, path.scope, question_id=question.pk,
            revision=question.revision if revision is None else revision, expected_count=path.review_count,
            evaluate=lambda q: score, now=now,
        )

    def test_prefers_related_published_practice_and_ignores_ineligible_mistakes(self):
        draft = Section.objects.create(course=self.course, title="Draft", position=2)
        wrong_grade = Section.objects.create(course=self.make_course("Other grade", grade=11),
                                             title="Not for this grade", published=True)
        alternate_course = Section.objects.create(course=self.make_course("Other course"),
                                                  title="Another course", published=True)
        hidden_course = Section.objects.create(course=self.make_course("Hidden", published=False),
                                               title="Hidden course", published=True)
        self.record_lesson_answer(self.source, 1)
        self.record_lesson_answer(self.source, 0)
        self.record_lesson_answer(self.source, 0, revision=self.source.revision + 1)
        self.record_lesson_answer(self.alternative, 0, student=self.other_student)
        for section in (draft, wrong_grade, hidden_course):
            self.record_lesson_answer(self.make_question(section, "Unavailable", objective_ids=("excluded",)), 0)
        self.record_lesson_answer(self.make_question(self.chapter, "Inactive", objective_ids=("excluded",), active=False), 0)
        self.make_question(alternate_course, "Same code in another course")
        self.make_question(self.chapter, "Open response", kind=LessonQuestion.Kind.OPEN)

        [path] = recommendations(self.student)
        self.assertEqual((path.source_question, path.candidate), (self.source, self.alternative))
        self.assertEqual((path.label, path.objective_id, path.mistake_count), ("Original practice", "O1", 2))
        self.assertTrue(path.due)
        self.assertTrue(path.unresolved)
        self.assertEqual(recommendations(self.other_student)[0].source_question, self.alternative)

    def test_untagged_mixed_lesson_falls_back_to_its_own_questions(self):
        legacy = self.make_question(self.chapter, "Untagged lesson", objective_ids=(), lesson_type=Lesson.Type.MIXED)
        sibling = self.make_question(self.chapter, "Second legacy question", objective_ids=(), lesson=legacy.lesson)
        self.make_question(self.chapter, "Untagged lesson", objective_ids=(), lesson_type=Lesson.Type.MIXED)
        self.record_lesson_answer(legacy, 0)

        [path] = recommendations(self.student)
        self.assertIsNone(path.objective_id)
        self.assertEqual(path.label, "Untagged lesson")
        self.assertEqual(path.candidate, sibling)

    def test_mastery_errors_wait_for_all_submissions_and_never_supply_review_questions(self):
        mastery = self.make_question(self.chapter, "Assessment", lesson_type=Lesson.Type.MASTERY)
        unfinished = self.make_question(self.chapter, "Unfinished question", lesson=mastery.lesson)
        self.record_lesson_answer(mastery, 0)
        self.assertEqual(recommendations(self.student), [])

        self.record_lesson_answer(unfinished, None)
        [path] = recommendations(self.student)
        self.assertEqual(path.source_question, mastery)
        self.assertIn(path.candidate, (self.source, self.alternative))

    def test_corrected_mistake_still_gets_spaced_reviews_and_stale_submit_is_rejected(self):
        self.record_lesson_answer(self.source, 0)
        self.record_lesson_answer(self.source, 2)
        now = timezone.now()
        [first] = recommendations(self.student, now=now)
        self.assertFalse(first.unresolved)

        result = self.submit(first, 2, now)
        self.assertTrue(result.correct)
        self.assertEqual((result.review_count, result.streak, result.due_at), (1, 1, now + timedelta(days=1)))
        with self.assertRaises(ReviewUnavailable):
            self.submit(first, 2, result.due_at)

        second = get_review_path(self.student, self.course.pk, first.scope, now=result.due_at)
        self.assertEqual(second.candidate, self.source)
        result = self.submit(second, 2, result.due_at)
        self.assertEqual((result.review_count, result.streak, result.due_at), (2, 2, now + timedelta(days=4)))

        third = get_review_path(self.student, self.course.pk, first.scope, now=result.due_at)
        result = self.submit(third, 1, result.due_at)
        self.assertFalse(result.correct)
        self.assertEqual((result.review_count, result.streak, result.due_at), (3, 0, now + timedelta(days=5)))
        self.assertEqual(LessonAnswer.objects.filter(student=self.student).count(), 2)

    def test_new_normal_mistake_resets_future_schedule(self):
        self.record_lesson_answer(self.source, 0)
        start = timezone.now()
        [path] = recommendations(self.student, now=start)
        self.submit(path, 2, start)
        future_error = start + timedelta(hours=1)
        self.record_lesson_answer(self.alternative, 0, checked_at=future_error)

        [path] = recommendations(self.student, now=future_error)
        self.assertTrue(path.due)
        self.assertEqual((path.due_at, path.streak, path.review_count), (future_error, 0, 1))

    def test_shared_exercise_advances_only_its_due_objectives_on_their_own_schedules(self):
        joint = self.make_question(self.chapter, "Combined", objective_ids=("A", "B", "C"))
        separate = self.make_question(self.chapter, "Other", objective_ids=("D",))
        self.record_lesson_answer(joint, 0)
        self.record_lesson_answer(separate, 0)
        start = timezone.now()
        cards = recommendations(self.student, now=start, limit=2)
        self.assertEqual({card.candidate.pk for card in cards}, {joint.pk, separate.pk})
        combined = next(card for card in cards if card.candidate == joint)
        self.assertEqual(combined.topics, ("A", "B", "C"))
        self.submit(combined, 2, start)
        self.assertEqual(ReviewProgress.objects.count(), 3)
        schedules = list(ReviewProgress.objects.order_by("scope"))
        future = start + timedelta(days=7)
        ReviewProgress.objects.filter(pk=schedules[0].pk).update(due_at=future)
        ReviewProgress.objects.filter(pk=schedules[1].pk).update(streak=2)
        later = start + timedelta(days=1)
        cards = recommendations(self.student, now=later)
        combined = next(card for card in cards if card.candidate == joint)
        self.assertEqual(len(combined.schedules), 2)
        self.assertNotIn(schedules[0].scope, [row.scope for row in combined.schedules])
        self.submit(combined, 2, later)
        self.assertEqual(list(ReviewProgress.objects.order_by("scope").values_list("review_count", "streak", "due_at")), [
            (1, 1, future), (2, 3, later + timedelta(days=7)), (2, 2, later + timedelta(days=3)),
        ])
        self.assertEqual([card.candidate for card in recommendations(self.student, now=later) if card.due], [separate])
        self.assertFalse(ReviewProgress.objects.filter(student=self.other_student).exists())

    def test_partial_score_on_one_shared_task_schedules_practice_without_granting_mastery(self):
        joint = self.make_question(self.chapter, "Combined", objective_ids=("A", "B"))
        self.record_lesson_answer(joint, 0)
        start = timezone.now()
        [combined] = recommendations(self.student, now=start)
        self.submit(combined, 1, start)
        [after] = recommendations(self.student, now=start)
        self.assertFalse(after.due)
        self.assertEqual(after.due_at, start + timedelta(days=1))
        self.assertEqual(list(ReviewProgress.objects.values_list("review_count", "streak")), [(1, 0), (1, 0)])
        self.assertEqual(LessonAnswer.objects.get().score, 0)

    def test_stale_revision_or_unpublished_question_cannot_record_a_mark(self):
        self.record_lesson_answer(self.source, 0)
        now = timezone.now()
        [path] = recommendations(self.student, now=now)
        with self.assertRaises(ReviewUnavailable):
            self.submit(path, 2, now, revision=path.candidate.revision + 1)
        self.alternative.active = False
        self.alternative.save(update_fields=["active"])
        with self.assertRaises(ReviewUnavailable):
            self.submit(path, 2, now)
        self.assertEqual(ReviewProgress.objects.count(), 0)

        self.chapter.published = False
        self.chapter.save(update_fields=["published"])
        self.assertEqual(recommendations(self.student), [])
