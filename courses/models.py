import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction

from exams.models import Exam, Student
from question_engine import (
    STRUCTURED_KIND_CHOICES, STRUCTURED_KINDS, structured_rubric, validate_structured_question,
)
from question_engine.marking import PORTABLE_OPEN_FIELDS, validate_open_interaction

from .simulations import validate_simulation
from .templatetags.course_content import DIAGRAMS


class Course(models.Model):
    title = models.CharField("Title", max_length=200)
    subject = models.CharField("Subject", max_length=100)
    grade = models.PositiveSmallIntegerField("Grade", choices=[
        (Exam.Grade.NINE, Exam.Grade.NINE.label),
        (Exam.Grade.TEN, Exam.Grade.TEN.label),
        (Exam.Grade.ELEVEN, Exam.Grade.ELEVEN.label),
    ])
    description = models.TextField("Description", blank=True)
    published = models.BooleanField("Published", default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, editable=False)
    created_at = models.DateTimeField("Created", auto_now_add=True)

    class Meta:
        verbose_name = "Course"
        verbose_name_plural = "Courses"
        ordering = ["grade", "subject", "title"]
        constraints = [models.CheckConstraint(condition=models.Q(grade__in=[9, 10, 11]), name="course_grade_9_10_or_11")]

    def __str__(self):
        return f"{self.title} · Grade {self.grade}"

    @classmethod
    def for_student_with_progress(cls, student):
        visible_section = Section.publication_filter("sections__")
        return cls.objects.filter(published=True, grade=student.grade).annotate(
            lesson_count=models.Count("sections__lessons", filter=visible_section, distinct=True),
            opened_count=models.Count("sections__lessons__progress", filter=visible_section & models.Q(
                sections__lessons__progress__student=student), distinct=True),
        )


class Section(models.Model):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="sections", verbose_name="Course")
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, related_name="subsections", null=True, blank=True,
        verbose_name="Parent section (blank for a chapter)",
    )
    position = models.PositiveSmallIntegerField("Order", default=1)
    title = models.CharField("Title", max_length=200)
    description = models.TextField("Description", blank=True)
    published = models.BooleanField("Chapter published", default=False,
                                    help_text="Topics and lessons inherit publication from their chapter.")
    assessment = models.ForeignKey(
        Exam, on_delete=models.SET_NULL, related_name="course_chapters", null=True, blank=True, editable=False,
    )

    class Meta:
        verbose_name = "Section"
        verbose_name_plural = "Sections"
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["course", "position"], condition=models.Q(parent__isnull=True),
                name="unique_root_section_position",
            ),
            models.UniqueConstraint(
                fields=["parent", "position"], condition=models.Q(parent__isnull=False),
                name="unique_subsection_position",
            ),
        ]

    def __str__(self):
        return f"{self.course.title} · {self.title}"

    @staticmethod
    def publication_filter(prefix=""):
        """Match published chapters and topics belonging to published chapters."""
        return (models.Q(**{f"{prefix}parent__isnull": True, f"{prefix}published": True})
                | models.Q(**{f"{prefix}parent__published": True}))

    def _check_processor_location(self):
        indexed = type(self).objects.filter(processor_versions__active=True)
        if self.parent_id and indexed.filter(pk=self.parent_id).exists():
            raise ValidationError("A Processor Fundamentals chapter cannot contain other sections.")
        if self.pk and indexed.filter(pk=self.pk).exclude(
                course_id=self.course_id, parent_id=self.parent_id, position=self.position, title=self.title).exists():
            raise ValidationError("A Processor Fundamentals chapter cannot be moved, renamed or renumbered.")

    def save(self, *args, **kwargs):
        self._check_processor_location()
        return super().save(*args, **kwargs)

    def clean(self):
        self._check_processor_location()
        errors = {}
        if self.parent_id:
            if self.pk == self.parent_id:
                errors["parent"] = "A section cannot be its own parent."
            else:
                parent = type(self).objects.filter(pk=self.parent_id).only("course_id", "parent_id").first()
                if parent is None:
                    errors["parent"] = "Select an existing parent section."
                elif parent.course_id != self.course_id:
                    errors["parent"] = "The parent must belong to the same course."
                elif parent.parent_id:
                    errors["parent"] = "A topic cannot contain another topic."
            if self.pk and self.subsections.exists():
                errors["parent"] = "A section with topics cannot become a topic."
        if self.pk and self.subsections.exclude(course_id=self.course_id).exists():
            errors["course"] = "All topics must belong to the same course."
        if errors:
            raise ValidationError(errors)


class PortableChapterSource(models.Model):
    """Teacher-side import provenance and optional original paper references."""

    section = models.OneToOneField(Section, on_delete=models.CASCADE, related_name="portable_source")
    sha256 = models.CharField(max_length=64)
    metadata = models.JSONField(default=dict)
    approved_paper_ids = models.JSONField(default=list, editable=False, blank=True)

    def student_papers(self, unit_id):
        approved = set(self.approved_paper_ids)
        papers = []
        for item in self.metadata.get("optional_references", {}).get(unit_id, []):
            reference = item["reference"]
            if reference["id"] in approved:
                papers.append({key: reference[key] for key in ("paper", "question", "points", "qp_url")})
        return papers


class Lesson(models.Model):
    class Type(models.TextChoices):
        MIXED = "mixed", "Mixed (legacy)"
        THEORY = "theory", "Learn"
        PRACTICE = "practice", "Practice"
        MASTERY = "mastery", "Mastery"

    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name="lessons", verbose_name="Section")
    position = models.PositiveSmallIntegerField("Order", default=1)
    title = models.CharField("Title", max_length=200)
    content = models.TextField("Lesson content", blank=True)
    unit_id = models.CharField("Curriculum unit ID", max_length=100, blank=True)
    lesson_type = models.CharField("Unit type", max_length=8, choices=Type.choices, default=Type.MIXED)
    estimated_minutes = models.PositiveSmallIntegerField("Estimated minutes", default=0)
    objective_ids = models.JSONField("Learning objective IDs", default=list, blank=True)
    prerequisites = models.JSONField("Prerequisite unit IDs", default=list, blank=True)
    content_blocks = models.JSONField("Structured content blocks", default=list, blank=True)

    class Meta:
        verbose_name = "Lesson"
        verbose_name_plural = "Lessons"
        ordering = ["position", "id"]
        constraints = [models.UniqueConstraint(fields=["section", "position"], name="unique_section_lesson_position")]

    def __str__(self):
        return f"{self.section.title} · {self.title}"

    def _check_processor_index(self):
        if self.pk is None and self.section_id is None:  # Offline package validation.
            return
        # Check both ends of a move, including when section_id was already
        # replaced on the in-memory instance by a ModelForm.
        location = models.Q(pk=self.section_id)
        if self.pk:
            location |= models.Q(lessons__pk=self.pk)
        if Section.objects.filter(location, processor_versions__active=True).exists():
            raise ValidationError("Processor Fundamentals units are managed by the chapter importer.")

    def save(self, *args, **kwargs):
        self._check_processor_index()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        self._check_processor_index()
        return super().delete(*args, **kwargs)

    def clean(self):
        self._check_processor_index()
        errors = {}
        for field in ("objective_ids", "prerequisites"):
            value = getattr(self, field)
            if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
                errors[field] = "Enter a list of nonempty IDs."
        if not isinstance(self.content_blocks, list) or any(
            not isinstance(block, dict) or not isinstance(block.get("type"), str) or not block["type"].strip()
            for block in self.content_blocks
        ):
            errors["content_blocks"] = "Enter a list of blocks with a type."
        else:
            for index, block in enumerate(self.content_blocks, 1):
                if block["type"] == "simulation":
                    try:
                        validate_simulation(block.get("name"), block.get("params"))
                    except ValueError as exc:
                        errors["content_blocks"] = f"Simulation block {index}: {exc}."
                        break
        if errors:
            raise ValidationError(errors)


class LessonProgress(models.Model):
    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="lesson_progress", verbose_name="Student")
    lesson = models.ForeignKey(Lesson, on_delete=models.PROTECT, related_name="progress", verbose_name="Lesson")
    opened_at = models.DateTimeField("Opened", auto_now_add=True)
    last_opened_at = models.DateTimeField("Last opened", null=True, editable=False)
    completed_at = models.DateTimeField("Practice completed", null=True, blank=True)

    class Meta:
        verbose_name = "Lesson progress"
        verbose_name_plural = "Lesson progress records"
        constraints = [models.UniqueConstraint(fields=["student", "lesson"], name="unique_student_lesson_progress")]

    def __str__(self):
        return f"{self.student} · {self.lesson}"


class LessonQuestion(models.Model):
    class Kind(models.TextChoices):
        MCQ = "mcq", "Four-option choice"
        SHORT = "short", "Short answer"
        OPEN = "open", "Extended response"

    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="questions", verbose_name="Lesson")
    position = models.PositiveSmallIntegerField("Order", default=1)
    active = models.BooleanField("Visible to students", default=True)
    kind = models.CharField(
        "Type", max_length=20, choices=[*Kind.choices, *STRUCTURED_KIND_CHOICES], default=Kind.MCQ,
    )
    prompt = models.TextField("Question")
    points = models.PositiveSmallIntegerField("Points", default=1)
    option_a = models.CharField("Option 1", max_length=500, blank=True)
    option_b = models.CharField("Option 2", max_length=500, blank=True)
    option_c = models.CharField("Option 3", max_length=500, blank=True)
    option_d = models.CharField("Option 4", max_length=500, blank=True)
    correct_option = models.PositiveSmallIntegerField("Correct option", choices=[(n, str(n)) for n in range(1, 5)],
                                                       null=True, blank=True)
    accepted_answers = models.TextField("Accepted short answers (one per line)", blank=True)
    model_answer = models.TextField("Model extended response", blank=True)
    grading_criterion = models.TextField(
        "Marking criterion", blank=True,
        help_text="For itemized marks, write one line per criterion, for example: 1: Correct method",
    )
    student_guidance = models.TextField(
        "Student marking guidance", blank=True,
        help_text="Shown only after submission. Write one answer-free hint per marking criterion, in the same order.",
    )
    question_id = models.CharField("Curriculum question ID", max_length=100, blank=True)
    objective_ids = models.JSONField("Learning objective IDs", default=list, blank=True)
    metadata = models.JSONField("Question metadata", default=dict, blank=True)
    structured_options = models.JSONField(
        "Structured question options", default=list, blank=True,
        help_text="JSON list of choices for multiple selection, matching and ordering.",
    )
    interaction = models.JSONField(
        "Structured answer key", default=dict, blank=True,
        help_text="Enter the interaction and marking key using the V2 question format.",
    )
    revision = models.PositiveIntegerField("Question revision", default=1, editable=False)

    class Meta:
        verbose_name = "Lesson question"
        verbose_name_plural = "Lesson questions"
        ordering = ["position", "id"]
        constraints = [models.UniqueConstraint(fields=["lesson", "position"], name="unique_lesson_question_position")]

    def __str__(self):
        return f"{self.lesson}: question {self.position}"

    @property
    def is_structured(self):
        return self.kind in STRUCTURED_KINDS

    @property
    def has_portable_marking(self):
        return (self.kind == self.Kind.OPEN and isinstance(self.interaction, dict)
                and bool(PORTABLE_OPEN_FIELDS & self.interaction.keys()))

    @property
    def stem(self):
        return self.prompt

    @property
    def options(self):
        if self.is_structured:
            return self.structured_options
        return [self.option_a, self.option_b, self.option_c, self.option_d]

    @property
    def rubric(self):
        return self.marking_rows()

    def _check_processor_lesson(self):
        if self.pk is None and self.lesson_id is None:  # Offline package validation.
            return
        location = models.Q(pk=self.lesson_id)
        if self.pk:
            location |= models.Q(questions__pk=self.pk)
        if Lesson.objects.filter(location, section__processor_versions__active=True).exists():
            raise ValidationError("Processor Fundamentals questions are managed by the chapter importer.")

    def delete(self, *args, **kwargs):
        self._check_processor_lesson()
        return super().delete(*args, **kwargs)

    def clean(self):
        self._check_processor_lesson()
        errors = {}
        if (not isinstance(self.objective_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in self.objective_ids
        )):
            errors["objective_ids"] = "Enter a list of nonempty IDs."
        if not isinstance(self.metadata, dict):
            errors["metadata"] = "Enter an object of question metadata."
        if not self.prompt.strip():
            errors["prompt"] = "Enter the question text."
        if self.points is None or self.points < 1:
            errors["points"] = "Points must be greater than zero."
        if self.is_structured:
            try:
                validate_structured_question(self)
            except ValueError as exc:
                errors["interaction"] = str(exc)
            else:
                if self.kind == "diagram_labelling" and self.interaction.get("diagram_slug") not in DIAGRAMS:
                    errors["interaction"] = "Choose a reviewed diagram slug registered in Tapsyrma."
        elif self.structured_options != [] or (self.kind != self.Kind.OPEN and self.interaction != {}):
            errors["interaction"] = "Structured options and keys require a structured question type."
        if self.kind == self.Kind.MCQ:
            for field in ("option_a", "option_b", "option_c", "option_d"):
                if not getattr(self, field).strip():
                    errors[field] = "Fill in all four options."
            if all(option.strip() for option in self.options) and len({option.strip().casefold() for option in self.options}) < 4:
                errors["option_d"] = "Answer options must be different."
            if self.correct_option not in (1, 2, 3, 4):
                errors["correct_option"] = "Choose a number from 1 to 4."
        elif self.kind == self.Kind.SHORT and not self.accepted_answers.strip():
            errors["accepted_answers"] = "Enter at least one accepted answer."
        elif self.kind == self.Kind.OPEN:
            if not self.model_answer.strip():
                errors["model_answer"] = "Enter a model answer."
            if not self.grading_criterion.strip():
                errors["grading_criterion"] = "Enter a marking criterion."
            else:
                try:
                    self.marking_rows()
                except ValidationError as exc:
                    errors["grading_criterion"] = exc.messages[0]
        hints = self._student_hint_lines()
        if (hints and not {"grading_criterion", "interaction"} & errors.keys()
                and len(hints) != len(self.marking_rows())):
            errors["student_guidance"] = "Add one student hint for each marking criterion."
        if errors:
            raise ValidationError(errors)

    def marking_rows(self):
        """Each `1: ...` line is a fixed criterion; older prose remains one criterion."""
        if self.is_structured:
            return structured_rubric(self)
        if self.kind != self.Kind.OPEN:
            description = "Select the correct option." if self.kind == self.Kind.MCQ else "Give a correct short answer."
            return [{"criterion": description, "points": self.points}]
        lines = [line.strip() for line in self.grading_criterion.splitlines() if line.strip()]
        if not lines or not re.match(r"^\d+\s*:", lines[0]):
            rows = [{"criterion": self.grading_criterion.strip(), "points": self.points}]
        else:
            rows = []
            for line in lines:
                match = re.fullmatch(r"(\d+)\s*:\s*(\S.*)", line)
                if not match or int(match.group(1)) < 1:
                    raise ValidationError("Use one criterion per line: '1: What earns the mark'.")
                rows.append({"criterion": match.group(2), "points": int(match.group(1))})
        if self.interaction != {}:
            try:
                validate_open_interaction(self.interaction, rows, self.points)
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
        elif sum(row["points"] for row in rows) != self.points:
            raise ValidationError("Criterion marks must add up to the question points.")
        return rows

    def _student_hint_lines(self):
        return [line.strip() for line in (self.student_guidance or "").splitlines() if line.strip()]

    def student_marking_rows(self):
        """Safe display labels never fall back to private answer-bearing criteria."""
        if self.has_portable_marking:
            return [{"criterion": "Marks awarded", "points": self.points}]
        rows = self.marking_rows()
        hints = self._student_hint_lines()
        if len(hints) != len(rows):
            hints = []
        if self.kind != self.Kind.OPEN and not hints:
            return rows
        return [{"criterion": hints[index] if hints else f"Marking point {index + 1}",
                 "points": row["points"]} for index, row in enumerate(rows)]

    @transaction.atomic
    def save(self, *args, **kwargs):
        self._check_processor_lesson()
        tracked = ("lesson_id", "active", "kind", "prompt", "points", "option_a", "option_b",
                   "option_c", "option_d", "correct_option", "accepted_answers", "model_answer",
                   "grading_criterion", "interaction", "structured_options")
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            if not update_fields:
                return super().save(*args, **kwargs)
            tracked = tuple(field for field in tracked if field in update_fields or
                            (field == "lesson_id" and "lesson" in update_fields))
        fields = {*tracked, "lesson_id", "active", "revision"}
        previous = (type(self).objects.select_for_update().filter(pk=self.pk).values(*fields).first()
                    if self.pk else None)
        changed = previous is None or any(previous[field] != getattr(self, field) for field in tracked)
        old_lesson_id = previous["lesson_id"] if previous else None
        if previous:
            self.revision = previous["revision"] + int(changed)
            if changed and update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "revision"}
        super().save(*args, **kwargs)
        active = self.active if not previous or "active" in tracked else previous["active"]
        lesson_id = self.lesson_id if not previous or "lesson_id" in tracked else old_lesson_id
        if changed and (active or previous and previous["active"]):
            affected = {lesson_id, old_lesson_id} - {None}
            LessonProgress.objects.filter(lesson_id__in=affected).update(completed_at=None)
            if previous and previous["active"] and (not active or old_lesson_id != lesson_id):
                from .jobs import sync_lesson_completion
                for lesson_id in affected:
                    for student_id in LessonProgress.objects.filter(lesson_id=lesson_id).values_list("student_id", flat=True):
                        sync_lesson_completion(student_id, lesson_id)


class LessonAnswer(models.Model):
    TEACHER_REVIEWED = "Reviewed by teacher."

    class Status(models.TextChoices):
        PENDING = "pending", "Awaiting grading"
        GRADING = "grading", "Being graded"
        CORRECT = "correct", "Correct"
        INCORRECT = "incorrect", "Needs improvement"
        REVIEW = "review", "Teacher review required"
        ERROR = "error", "Grading error"

    class ExplanationStatus(models.TextChoices):
        NONE = "none", "Not requested"
        PENDING = "pending", "Pending"
        GENERATING = "generating", "Preparing"
        READY = "ready", "Ready"
        ERROR = "error", "Error"

    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="lesson_answers", verbose_name="Student")
    question = models.ForeignKey(LessonQuestion, on_delete=models.PROTECT, related_name="answers", verbose_name="Question")
    question_revision = models.PositiveIntegerField("Question revision")
    answer = models.TextField("Student answer")
    status = models.CharField("Grading", max_length=12, choices=Status.choices, default=Status.PENDING)
    score = models.PositiveSmallIntegerField("Points", null=True, blank=True)
    criteria_scores = models.JSONField("Marks by criterion", default=list, blank=True)
    review_reason = models.CharField("Review reason", max_length=500, blank=True)
    created_at = models.DateTimeField("Submitted", auto_now_add=True)
    grading_started_at = models.DateTimeField(null=True, blank=True)
    grading_retry_at = models.DateTimeField(null=True, blank=True, editable=False)
    grading_failures = models.PositiveSmallIntegerField(null=True, editable=False)
    checked_at = models.DateTimeField(null=True, blank=True)
    explanation_status = models.CharField("Explanation", max_length=12, choices=ExplanationStatus.choices,
                                          default=ExplanationStatus.NONE)
    explanation = models.TextField("AI explanation", blank=True)
    explanation_started_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Lesson answer"
        verbose_name_plural = "Lesson answers"
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "created_at"], name="lesson_answer_queue_idx"),
                   models.Index(fields=["explanation_status", "created_at"], name="lesson_explain_queue_idx")]

    def __str__(self):
        return f"{self.student} · {self.question}"

    @property
    def reviewed_by_teacher(self):
        return self.review_reason == self.TEACHER_REVIEWED

    @property
    def explanation_parts(self):
        """Split the two-part grading response without rewriting earlier free-form feedback."""
        text = self.explanation.strip()
        prefix = "Why marks were lost:"
        if not text.startswith(prefix):
            return None
        reason, _, next_step = text[len(prefix):].partition("\nFor full marks:")
        if reason.strip() and next_step.strip():
            return {"reason": reason.strip(), "next_step": next_step.strip()}
        return None

    @classmethod
    def first_mastery_answers(cls):
        """Original responses only, including ones superseded by a later attempt."""
        first = cls.objects.filter(
            student_id=models.OuterRef("student_id"), question_id=models.OuterRef("question_id"),
            question_revision=models.OuterRef("question_revision"),
        ).order_by("created_at", "pk").values("pk")[:1]
        return cls.objects.filter(
            pk=models.Subquery(first), question__active=True, question_revision=models.F("question__revision"),
            question__lesson__lesson_type=Lesson.Type.MASTERY,
        )

    @property
    def can_retry(self):
        if self.status not in (self.Status.CORRECT, self.Status.INCORRECT, self.Status.ERROR):
            return False
        if self.status == self.Status.ERROR and self.first_mastery_answers().filter(pk=self.pk).exists():
            # The worker retries the original response. A new response cannot fix that mark.
            return False
        waiting_for_explanation = self.explanation_status in (
            self.ExplanationStatus.PENDING, self.ExplanationStatus.GENERATING,
        )
        if not waiting_for_explanation or self.question.kind != LessonQuestion.Kind.OPEN:
            return True
        return (self.status in (self.Status.CORRECT, self.Status.INCORRECT)
                and self.score is not None and self.question.has_portable_marking)


class ReviewProgress(models.Model):
    """Independent review schedule for one learning objective or legacy lesson."""

    student = models.ForeignKey(Student, on_delete=models.PROTECT, related_name="review_progress")
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="review_progress")
    scope = models.CharField(max_length=64)
    due_at = models.DateTimeField()
    last_reviewed_at = models.DateTimeField(null=True, blank=True)
    review_count = models.PositiveIntegerField(default=0)
    streak = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["student", "course", "scope"], name="unique_student_review_scope"),
        ]


from .processor.models import (  # noqa: E402,F401
    ProcessorAppeal, ProcessorArchive, ProcessorAssignment, ProcessorAttempt, ProcessorChapter,
    ProcessorDraft, ProcessorExtra, ProcessorMarkJob, ProcessorReview,
)
