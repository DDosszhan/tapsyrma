from django.db import models


class QuestionReport(models.Model):
    class Category(models.TextChoices):
        WORDING = "wording", "Question wording"
        GRADING = "grading", "Grading"
        DISPLAY = "display", "Display"
        OTHER = "other", "Other"

    student = models.ForeignKey("exams.Student", on_delete=models.CASCADE)
    lesson_question = models.ForeignKey("courses.LessonQuestion", on_delete=models.CASCADE, null=True)
    lesson_revision = models.PositiveIntegerField(null=True)
    # A student's exam question is a snapshot belonging to exactly one invitation.
    exam_question = models.ForeignKey("exams.Question", on_delete=models.CASCADE, null=True)
    category = models.CharField(max_length=12, choices=Category.choices)
    comment = models.TextField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved = models.BooleanField(default=False)

    class Meta:
        ordering = ["resolved", "-created_at", "-pk"]
        default_permissions = ("view", "change")
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(lesson_question__isnull=False, lesson_revision__isnull=False, exam_question__isnull=True)
                    | models.Q(lesson_question__isnull=True, lesson_revision__isnull=True, exam_question__isnull=False)
                ),
                name="report_one_question",
            ),
            models.UniqueConstraint(
                fields=["student", "lesson_question", "lesson_revision", "category"],
                condition=models.Q(resolved=False), name="one_open_lesson_report",
            ),
            models.UniqueConstraint(
                fields=["student", "exam_question", "category"],
                condition=models.Q(resolved=False), name="one_open_exam_report",
            ),
        ]

    def __str__(self):
        return f"Report #{self.pk} · {self.get_category_display()}"
