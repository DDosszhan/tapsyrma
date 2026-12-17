"""Persist the package and immutable learner work separately from the legacy per-question flow."""
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class ProcessorChapter(models.Model):
    section = models.ForeignKey("courses.Section", on_delete=models.CASCADE, related_name="processor_versions")
    sha256 = models.CharField(max_length=64)
    revision = models.PositiveIntegerField()
    active = models.BooleanField(default=True)
    payload = models.JSONField()
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["section", "revision"], name="processor_revision"),
            models.UniqueConstraint(fields=["section"], condition=Q(active=True), name="processor_active_version"),
        ]

    def unit(self, position, form=""):
        if form == "B" and position == 39:
            return self.payload["retake"]
        if not 1 <= position <= 39 or form not in ("", "A" if position == 39 else ""):
            raise ValueError("Unknown unit or form.")
        return self.payload["units"][position - 1]


class ProcessorArchive(models.Model):
    # The exact source is private. No public storage URL or admin file widget.
    chapter = models.OneToOneField(ProcessorChapter, on_delete=models.CASCADE, related_name="archive")
    content = models.BinaryField()


class LearnerRecord(models.Model):
    chapter = models.ForeignKey(ProcessorChapter, on_delete=models.PROTECT)
    student = models.ForeignKey("exams.Student", on_delete=models.PROTECT)

    class Meta:
        abstract = True


class Work(LearnerRecord):
    position = models.PositiveSmallIntegerField()
    form = models.CharField(max_length=1, blank=True)
    task = models.CharField(max_length=80, blank=True)
    responses = models.JSONField(default=dict)
    hints = models.JSONField(default=list)
    scratch = models.JSONField(default=dict)
    number = models.PositiveIntegerField(default=1)
    # Only the most recent acknowledgement is needed. Each task serialises
    # its writes and keeps a separate monotonic version for stale tabs.
    last_operation = models.UUIDField(null=True, editable=False)
    operation_hash = models.CharField(max_length=64, default="", editable=False)

    class Meta:
        abstract = True


class ProcessorDraft(Work):
    version = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deadline_at = models.DateTimeField(null=True, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["chapter", "student", "position", "form", "task"], name="processor_one_draft")]


class ProcessorAttempt(Work):
    submitted_at = models.DateTimeField(auto_now_add=True)
    marks = models.JSONField()
    automatic_marks = models.JSONField()
    points = models.PositiveSmallIntegerField()
    timed_out = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["chapter", "student", "position", "form", "task", "number"], name="processor_submission")]

    @property
    def completed(self):
        return len(self.marks) == self.points and all(
            row.get("score") is not None and not row.get("moderate") for row in self.marks.values()
        )

    @property
    def score(self):
        return sum(row["score"] for row in self.marks.values()) if self.completed else None


class ProcessorClosure(models.Model):
    """Private record of the exact saved draft submitted by a teacher."""
    attempt = models.OneToOneField(ProcessorAttempt, on_delete=models.PROTECT, related_name="closure")
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)
    started_at = models.DateTimeField()
    saved_at = models.DateTimeField()
    version = models.PositiveIntegerField()


class ProcessorExtra(LearnerRecord):
    extra_id = models.CharField(max_length=80)
    response = models.TextField()
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["chapter", "student", "extra_id"], name="processor_extra")]


class ProcessorMarkJob(models.Model):
    """One independently retryable AI request per submitted question group."""
    attempt = models.ForeignKey(ProcessorAttempt, on_delete=models.CASCADE, related_name="mark_jobs")
    task = models.CharField(max_length=80)
    available_at = models.DateTimeField(default=timezone.now, null=True, db_index=True)
    lease = models.UUIDField(null=True)
    runs = models.PositiveSmallIntegerField(default=0)
    outcome = models.CharField(max_length=20, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["attempt", "task"], name="processor_mark_once")]


class ProcessorAssignment(LearnerRecord):
    # Unassigned is deliberately different from explicitly closed.
    a_state = models.CharField(max_length=12, default="unassigned")
    b_state = models.CharField(max_length=12, default="unassigned")
    b_authorised = models.BooleanField(default=False)
    a_timed = models.BooleanField(default=False)
    b_timed = models.BooleanField(default=False)
    reviewed_at = models.DateTimeField(null=True)
    approved_at = models.DateTimeField(null=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    history = models.JSONField(default=list)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["chapter", "student"], name="processor_assignment")]


class ProcessorReview(models.Model):
    attempt = models.ForeignKey(ProcessorAttempt, on_delete=models.PROTECT, related_name="decisions")
    teacher = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    decided_at = models.DateTimeField(auto_now_add=True)
    changes = models.JSONField()
    reason = models.TextField()


class ProcessorAppeal(models.Model):
    attempt = models.ForeignKey(ProcessorAttempt, on_delete=models.PROTECT, related_name="appeals")
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_by = models.ForeignKey(ProcessorReview, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["attempt"], condition=Q(resolved_by=None),
                                               name="processor_pending_appeal")]
