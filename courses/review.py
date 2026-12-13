"""Choose spaced review from a student's current, published practice evidence."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Window
from django.db.models.functions import Coalesce, RowNumber
from django.utils import timezone

from question_engine import STRUCTURED_KINDS

from .models import Course, Lesson, LessonAnswer, LessonQuestion, PortableChapterSource, ReviewProgress, Section


REVIEW_INTERVALS = (1, 3, 7, 14, 30)
REVIEW_KINDS = frozenset((LessonQuestion.Kind.MCQ, LessonQuestion.Kind.SHORT)) | STRUCTURED_KINDS
GRADED_STATUSES = (LessonAnswer.Status.CORRECT, LessonAnswer.Status.INCORRECT)


class ReviewUnavailable(Exception):
    """The review opportunity no longer exists or has already been used."""


@dataclass(frozen=True)
class _Schedule:
    scope: str
    evidence: "_ReviewEvidence"
    candidate_id: int | None
    due_at: datetime
    review_count: int
    streak: int
    unresolved: bool


@dataclass(frozen=True)
class ReviewPath:
    course: Course
    scope: str
    label: str
    objective_id: str | None
    source_question: LessonQuestion
    candidate: LessonQuestion | None
    mistake_count: int
    unresolved: bool
    latest_error_at: datetime
    due_at: datetime
    due: bool
    review_count: int
    streak: int
    schedules: tuple[_Schedule, ...]
    topics: tuple[str, ...]

    @property
    def snapshot(self):
        """Bind the form to exactly the due topics shown when it was opened."""
        snapshot = "|".join(
            f"{item.scope}:{item.review_count}:{item.evidence.latest_error_at.isoformat()}"
            for item in self.schedules
        )
        return sha256(snapshot.encode()).hexdigest()


@dataclass(frozen=True)
class ReviewResult:
    question: LessonQuestion
    score: int
    due_at: datetime
    review_count: int
    streak: int
    topics: tuple[str, ...]

    @property
    def correct(self):
        return self.score == self.question.points


@dataclass
class _ReviewEvidence:
    course_id: int
    lesson_id: int
    source_id: int
    objective_id: str | None
    latest_error_at: datetime
    unresolved: bool = False
    mistake_count: int = 0


def _scope_key(lesson_id, objective_id):
    scope = f"objective:{objective_id}" if objective_id is not None else f"lesson:{lesson_id}"
    return sha256(scope.encode("utf-8")).hexdigest()


def _objectives(value):
    if not isinstance(value, list):
        return ()
    return tuple(dict.fromkeys(item for item in value if isinstance(item, str) and item.strip()))


def _visibility(student, prefix=""):
    section = f"{prefix}lesson__section__"
    return Q(**{
        f"{prefix}active": True,
        f"{section}course__published": True,
        f"{section}course__grade": student.grade,
    }) & Section.publication_filter(section)


def _eligible_questions(student):
    return LessonQuestion.objects.filter(
        _visibility(student),
        lesson__lesson_type__in=(Lesson.Type.PRACTICE, Lesson.Type.MIXED),
        kind__in=REVIEW_KINDS,
    )


def _review_evidence(student, course_id=None):
    current_submissions = LessonAnswer.objects.filter(
        student=student, question_id=OuterRef("pk"), question_revision=OuterRef("revision"),
    )
    # Mirror the regular lesson's feedback gate before using a Mastery's mistakes.
    unsubmitted_mastery_questions = LessonQuestion.objects.filter(
        ~Exists(current_submissions), active=True, lesson_id=OuterRef("question__lesson_id"),
    )
    current_grades = LessonAnswer.objects.filter(
        student=student, question_id=OuterRef("question_id"),
        question_revision=OuterRef("question_revision"),
        status__in=GRADED_STATUSES, score__isnull=False,
    ).order_by("-created_at", "-pk")
    errors = (LessonAnswer.objects.filter(
        _visibility(student, "question__"),
        ~Q(question__lesson__lesson_type=Lesson.Type.MASTERY) | ~Exists(unsubmitted_mastery_questions),
        student=student,
        status__in=GRADED_STATUSES,
        question_revision=F("question__revision"),
        score__lt=F("question__points"),
    ).annotate(error_at=Coalesce("checked_at", "created_at")).annotate(
        error_number=Window(
            RowNumber(), partition_by=F("question_id"),
            order_by=(F("error_at").desc(), F("pk").desc()),
        ),
        error_count=Window(Count("pk"), partition_by=F("question_id")),
        current_score=Subquery(current_grades.values("score")[:1]),
    ).filter(error_number=1).order_by("-error_at", "-pk"))
    if course_id is not None:
        errors = errors.filter(question__lesson__section__course_id=course_id)
    rows = errors.values_list(
        "question__lesson__section__course_id", "question__lesson_id", "question_id", "question__objective_ids",
        "error_at", "error_count", "current_score", "question__points",
    )
    evidence = {}
    for course_id, lesson_id, question_id, objective_ids, error_at, count, current_score, possible in rows.iterator():
        for objective_id in _objectives(objective_ids) or (None,):
            key = _scope_key(lesson_id, objective_id)
            item = evidence.setdefault((course_id, key), _ReviewEvidence(
                course_id, lesson_id, question_id, objective_id, error_at,
            ))
            item.unresolved |= current_score < possible
            item.mistake_count += count
    return evidence


def _review_bank(student, evidence):
    by_objective = {(item.course_id, item.objective_id): key for key, item in evidence.items()
                    if item.objective_id is not None}
    by_lesson = {item.lesson_id: key for key, item in evidence.items() if item.objective_id is None}
    tagged_courses = {course_id for course_id, _ in by_objective}
    bank = defaultdict(list)
    rows = (_eligible_questions(student)
            .filter(Q(lesson_id__in=by_lesson) | Q(lesson__section__course_id__in=tagged_courses))
            .order_by("pk").values_list("pk", "lesson__section__course_id", "lesson_id", "objective_ids"))
    for question_id, course_id, lesson_id, objective_ids in rows.iterator():
        if lesson_id in by_lesson:
            bank[by_lesson[lesson_id]].append(question_id)
        for objective_id in _objectives(objective_ids):
            key = by_objective.get((course_id, objective_id))
            if key is not None:
                bank[key].append(question_id)
    return bank


def _group_exercises(selected, now, scope, limit):
    """Collapse duplicate exercises before applying the dashboard limit.

    Schedules stay independent. A later date on the same question must never
    move just because another topic is ready today.
    """
    selected.sort(key=lambda row: (
        row.candidate_id is None, row.due_at > now, not row.unresolved, row.due_at,
        -row.evidence.mistake_count, row.evidence.course_id, row.scope,
    ))
    groups = defaultdict(list)
    for row in selected:
        key = ("exercise", row.candidate_id) if row.candidate_id else ("lesson", row.evidence.source_id)
        groups[key].append(row)
    output = []
    for rows in groups.values():
        lead = rows[0] if scope is None else next((row for row in rows if row.scope == scope), None)
        if lead is None:
            continue
        active = tuple(row for row in rows if row.due_at <= now) if lead.due_at <= now else tuple(
            row for row in rows if row.due_at == lead.due_at
        )
        output.append((lead, active))
    return output[:limit]


def _objective_titles(sources):
    # Project only the student-facing objective titles, never the source register or keys.
    roots = {q.lesson.section.parent_id or q.lesson.section_id for q in sources.values()}
    titles = {}
    for root, objectives in PortableChapterSource.objects.filter(
        section_id__in=roots,
    ).values_list("section_id", "metadata__objectives"):
        if isinstance(objectives, list):
            for item in objectives:
                if (isinstance(item, dict) and isinstance(item.get("id"), str)
                        and isinstance(item.get("title"), str) and item["title"].strip()):
                    titles[(root, item["id"])] = item["title"].strip()
    return titles


def _paths(student, *, now, limit, course_id=None, scope=None):
    evidence = _review_evidence(student, course_id)
    if not evidence:
        return []
    bank = _review_bank(student, evidence)
    progress = {
        (item.course_id, item.scope): item
        for item in ReviewProgress.objects.filter(student=student, course_id__in={key[0] for key in evidence})
    }
    selected = []
    for key, item in evidence.items():
        current = progress.get(key)
        review_count = current.review_count if current else 0
        mistake_is_new = current is None or current.last_reviewed_at is None or item.latest_error_at > current.last_reviewed_at
        due_at = item.latest_error_at if mistake_is_new else current.due_at
        streak = 0 if mistake_is_new else current.streak
        choices = sorted(bank[key], key=lambda pk: (pk == item.source_id, pk))
        candidate = choices[review_count % len(choices)] if choices else None
        unresolved = item.unresolved and (mistake_is_new or not streak)
        selected.append(_Schedule(key[1], item, candidate, due_at, review_count, streak, unresolved))

    groups = _group_exercises(selected, now, scope, limit)
    source_ids = {row.evidence.source_id for _, rows in groups for row in rows}
    candidate_ids = {lead.candidate_id for lead, _ in groups if lead.candidate_id is not None}
    sources = (LessonQuestion.objects.filter(_visibility(student))
               .select_related("lesson__section__course").in_bulk(source_ids))
    candidates = _eligible_questions(student).select_related("lesson__section__course").in_bulk(candidate_ids)
    titles = _objective_titles(sources)
    paths = []
    for lead, schedules in groups:
        item = lead.evidence
        source = sources.get(item.source_id)
        if source is None or any(row.evidence.source_id not in sources for row in schedules):
            continue
        topics = []
        for row in schedules:
            objective = row.evidence.objective_id
            if objective:
                section = sources[row.evidence.source_id].lesson.section
                topics.append(titles.get((section.parent_id or section.pk, objective), objective))
        paths.append(ReviewPath(
            course=source.lesson.section.course, scope=lead.scope, label=source.lesson.title,
            objective_id=item.objective_id, source_question=source, candidate=candidates.get(lead.candidate_id),
            mistake_count=item.mistake_count, unresolved=lead.unresolved, latest_error_at=item.latest_error_at,
            due_at=lead.due_at, due=lead.due_at <= now, review_count=lead.review_count, streak=lead.streak,
            schedules=schedules, topics=tuple(sorted(set(topics))),
        ))
    return paths


def recommendations(student, *, now=None, limit=8):
    """Find review paths, prioritizing due work on unresolved mistakes."""
    return _paths(student, now=now or timezone.now(), limit=limit)


def get_review_path(student, course_id, scope, *, now=None):
    if not isinstance(scope, str) or len(scope) != 64:
        raise ReviewUnavailable("This review is no longer available.")
    paths = _paths(student, now=now or timezone.now(), limit=1, course_id=course_id, scope=scope)
    if not paths:
        raise ReviewUnavailable("This review is no longer available.")
    return paths[0]


def review_exercise(student, course_id, question_id, revision, *, lock=False):
    """Recheck visibility for the exact exercise, including on a saved receipt."""
    questions = _eligible_questions(student)
    if lock:
        questions = questions.select_for_update(of=("self",))
    question = questions.filter(
        pk=question_id, revision=revision, lesson__section__course_id=course_id,
    ).first()
    if question is None:
        raise ReviewUnavailable("This review question is no longer available.")
    return question


@transaction.atomic
def record_review(student, course_id, scope, *, question_id, revision, expected_count, evaluate, now=None,
                  expected_snapshot=None):
    """Evaluate one exercise once and advance only its currently due schedules."""
    now = now or timezone.now()
    question = review_exercise(student, course_id, question_id, revision, lock=True)
    path = get_review_path(student, course_id, scope, now=now)
    if (not path.due or path.candidate is None or path.candidate.pk != question_id
            or path.review_count != expected_count
            or (expected_snapshot is not None and expected_snapshot != path.snapshot)):
        raise ReviewUnavailable("This review has changed. Open your review list to continue.")

    score = evaluate(question)
    if type(score) is not int or not 0 <= score <= question.points:
        raise ValueError("Review mark is outside the question's point range.")
    objectives = _objectives(question.objective_ids)
    updated = {}
    for target in sorted(path.schedules, key=lambda item: item.scope):
        item = target.evidence
        matches = (item.objective_id in objectives if item.objective_id is not None
                   else question.lesson_id == item.lesson_id)
        if not matches or target.candidate_id != question.pk or target.due_at > now:
            raise ReviewUnavailable("This review question no longer matches what you are reviewing.")
        progress, _ = ReviewProgress.objects.select_for_update().get_or_create(
            student=student, course_id=course_id, scope=target.scope, defaults={"due_at": target.due_at},
        )
        if progress.review_count != target.review_count:
            raise ReviewUnavailable("You already submitted an answer to this review.")
        # A partial answer is a practice attempt, never evidence of full mastery.
        streak = target.streak + 1 if score == question.points else 0
        delay = REVIEW_INTERVALS[min(streak - 1, len(REVIEW_INTERVALS) - 1)] if streak else 1
        progress.review_count += 1
        progress.streak = streak
        progress.last_reviewed_at = now
        progress.due_at = now + timedelta(days=delay)
        progress.save(update_fields=["review_count", "streak", "last_reviewed_at", "due_at"])
        updated[target.scope] = progress
    lead = updated[scope]
    return ReviewResult(question, score, min(item.due_at for item in updated.values()),
                        lead.review_count, lead.streak, path.topics)
