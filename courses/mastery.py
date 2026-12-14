"""Read mastery metrics from existing lesson submissions."""

from collections import defaultdict
from dataclasses import dataclass

from django.db.models import Count, Exists, F, OuterRef, Q, Window
from django.db.models.functions import RowNumber

from exams.models import Student

from .models import Lesson, LessonAnswer, LessonQuestion


MASTERY_THRESHOLD = 80
GRADED_STATUSES = {LessonAnswer.Status.CORRECT, LessonAnswer.Status.INCORRECT}


@dataclass(frozen=True)
class UnitMastery:
    possible_points: int
    first_points: int | None
    best_points: int | None
    submissions: int
    question_count: int
    answered_questions: int
    pending_first_ids: frozenset[int]
    first_rechecks: tuple[int, ...]
    first_reviews: tuple[int, ...]

    @property
    def first_pass_submitted(self):
        return self.question_count > 0 and self.answered_questions == self.question_count

    @property
    def mastered(self):
        return (self.possible_points > 0 and self.first_points is not None
                and self.first_points * 100 >= self.possible_points * MASTERY_THRESHOLD)


@dataclass(frozen=True)
class ObjectiveResult:
    objective_id: str
    question_count: int
    assessed_students: int
    graded_responses: int
    earned_points: int
    available_points: int

    @property
    def percent(self):
        if self.available_points:
            return round(self.earned_points * 100 / self.available_points, 1)
        return None


@dataclass(frozen=True)
class ObjectiveMastery:
    cohort_size: int
    objectives: tuple[ObjectiveResult, ...]


def _current_answers(question_ids):
    return LessonAnswer.objects.filter(question_id__in=question_ids, question_revision=F("question__revision"))


def mark_prerequisites(student, lessons):
    """A graded pass through the required units suffices, even with mistakes."""
    guarded = [lesson for lesson in lessons if lesson.lesson_type == Lesson.Type.MASTERY and lesson.prerequisites]
    if not guarded:
        return
    required = {unit for lesson in guarded for unit in lesson.prerequisites}
    graded = LessonAnswer.objects.filter(student=student, question_id=OuterRef("pk"),
                                        question_revision=OuterRef("revision"), status__in=GRADED_STATUSES)
    rows = (LessonQuestion.objects.filter(lesson__section_id=guarded[0].section_id,
                                          lesson__unit_id__in=required, active=True)
            .annotate(done=Exists(graded)).values_list("lesson__unit_id", "done"))
    seen, incomplete = set(), set()
    for unit, done in rows:
        seen.add(unit)
        if not done:
            incomplete.add(unit)
    ready = seen - incomplete
    for lesson in guarded:
        lesson.missing_prerequisites = [unit for unit in lesson.prerequisites if unit not in ready]


def first_pass_submitted(student, lesson):
    """Check for every current submission even if its grading is still pending."""
    answers = LessonAnswer.objects.filter(
        student=student, question_id=OuterRef("pk"), question_revision=OuterRef("revision"),
    )
    counts = (lesson.questions.filter(active=True)
              .annotate(submitted=Exists(answers))
              .aggregate(total=Count("id"), answered=Count("id", filter=Q(submitted=True))))
    return counts["total"] > 0 and counts["total"] == counts["answered"]


def unit_mastery(student, lesson, questions=None):
    """First score uses the first submission per question; best combines question highs.

    Submissions are individual answers, including retries and answers awaiting grading.
    A missing or provisional first mark prevents an independent overall score.
    """
    if lesson.lesson_type != Lesson.Type.MASTERY:
        return None
    if questions is None:
        questions = lesson.questions.filter(active=True)
    questions = {question.pk: question for question in questions if question.active and question.lesson_id == lesson.pk}
    first_scores = {}
    pending_first_ids = set()
    first_rechecks = []
    first_reviews = []
    best_scores = {}
    submissions = 0
    rows = (_current_answers(questions.keys()).filter(student=student).order_by("created_at", "pk")
            .values_list("question_id", "question_revision", "status", "score", "grading_retry_at"))
    for question_id, revision, status, score, retry_at in rows.iterator():
        if revision != questions[question_id].revision:
            continue
        submissions += 1
        earned = score if status in GRADED_STATUSES else None
        if question_id not in first_scores:
            first_scores[question_id] = earned
            if status == LessonAnswer.Status.REVIEW:
                first_reviews.append(questions[question_id].position)
            elif status not in GRADED_STATUSES:
                pending_first_ids.add(question_id)
                if status == LessonAnswer.Status.ERROR or retry_at:
                    first_rechecks.append(questions[question_id].position)
        if earned is not None:
            best_scores[question_id] = max(best_scores.get(question_id, 0), earned)

    first_points = None
    if questions and len(first_scores) == len(questions) and None not in first_scores.values():
        first_points = sum(first_scores.values())
    return UnitMastery(
        possible_points=sum(question.points for question in questions.values()),
        first_points=first_points,
        best_points=sum(best_scores.values()) if best_scores else None,
        submissions=submissions,
        question_count=len(questions),
        answered_questions=len(first_scores),
        pending_first_ids=frozenset(pending_first_ids),
        first_rechecks=tuple(sorted(first_rechecks)),
        first_reviews=tuple(sorted(first_reviews)),
    )


def objective_mastery(section):
    """Summarize first graded responses for this section and its direct topics."""
    lessons = Lesson.objects.filter(
        Q(section=section) | Q(section__parent=section),
        section__course_id=section.course_id,
    )
    declared_objectives = {objective for ids in lessons.values_list("objective_ids", flat=True) for objective in ids}
    questions = {question.pk: question for question in LessonQuestion.objects.filter(lesson__in=lessons, active=True)
                 .exclude(objective_ids=[]).only("id", "objective_ids", "points")}
    students = Student.objects.filter(
        grade=section.course.grade, anonymized_at__isnull=True, user__is_active=True,
    ).order_by()
    question_counts = defaultdict(int)
    for question in questions.values():
        for objective in set(question.objective_ids):
            question_counts[objective] += 1

    assessed_students = defaultdict(set)
    graded_responses = defaultdict(int)
    earned_points = defaultdict(int)
    available_points = defaultdict(int)
    first_answers = (_current_answers(questions.keys()).filter(student__in=students).order_by()
                     .annotate(submission_number=Window(
                         RowNumber(), partition_by=(F("student_id"), F("question_id")),
                         order_by=(F("created_at").asc(), F("pk").asc()),
                     )).filter(submission_number=1)
                     .values_list("student_id", "question_id", "status", "score"))
    for student_id, question_id, status, score in first_answers.iterator():
        if status not in GRADED_STATUSES or score is None:
            continue
        question = questions[question_id]
        for objective in set(question.objective_ids):
            assessed_students[objective].add(student_id)
            graded_responses[objective] += 1
            earned_points[objective] += score
            available_points[objective] += question.points

    return ObjectiveMastery(students.count(), tuple(
        ObjectiveResult(
            objective, question_counts[objective], len(assessed_students[objective]),
            graded_responses[objective], earned_points[objective], available_points[objective],
        )
        for objective in sorted(declared_objectives | question_counts.keys())
    ))
