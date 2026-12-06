from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404, render
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_safe

from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, Section


class SectionInline(admin.TabularInline):
    model = Section
    extra = 1
    show_change_link = True
    fields = ["position", "title", "description", "published"]

    def get_queryset(self, request):
        return super().get_queryset(request).filter(parent__isnull=True)


class LessonInline(admin.TabularInline):
    model = Lesson
    extra = 1
    show_change_link = True
    fields = ["position", "title", "content"]


class LessonQuestionInline(admin.StackedInline):
    model = LessonQuestion
    extra = 1
    show_change_link = True
    fields = [("position", "active", "kind", "points"), "prompt",
              ("option_a", "option_b"), ("option_c", "option_d"), "correct_option",
              "accepted_answers", "model_answer", "grading_criterion", "student_guidance"]
    verbose_name = "Question: fill in the fields for the selected type"


@admin.register(Course)
class CourseAdmin(admin.ModelAdmin):
    list_display = ["title", "subject", "grade", "published", "created_at"]
    list_filter = ["grade", "published", "subject"]
    search_fields = ["title", "subject"]
    readonly_fields = ["created_by", "created_at"]
    inlines = [SectionInline]

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(Section)
class SectionAdmin(admin.ModelAdmin):
    list_display = ["title", "course", "parent", "position", "publication_status"]
    list_filter = ["course__grade", "course", "parent"]
    list_select_related = ["course", "parent"]
    search_fields = ["title", "course__title", "parent__title"]
    inlines = [LessonInline]

    @admin.display(description="Chapter status")
    def publication_status(self, obj):
        chapter = obj.parent if obj.parent_id else obj
        return "Published" if chapter.published else "Draft"

    def get_exclude(self, request, obj=None):
        return ["published"] if obj and obj.parent_id else super().get_exclude(request, obj)

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.parent_id:
            return [*super().get_readonly_fields(request, obj), "publication_status"]
        return super().get_readonly_fields(request, obj)

    def save_model(self, request, obj, form, change):
        if obj.parent_id:
            obj.published = False
        super().save_model(request, obj, form, change)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "parent":
            kwargs["queryset"] = Section.objects.filter(parent__isnull=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_urls(self):
        return [path("<int:object_id>/preview/", self.admin_site.admin_view(require_safe(self.preview_view)),
                     name="courses_section_preview")] + super().get_urls()

    def preview_view(self, request, object_id):
        section = get_object_or_404(self.get_queryset(request).select_related("course", "parent"), pk=object_id)
        if not self.has_view_permission(request, section):
            raise PermissionDenied
        lesson_admin = self.admin_site.get_model_admin(Lesson)
        lessons = [lesson for lesson in section.lessons.all() if lesson_admin.has_view_permission(request, lesson)]
        topics = [topic for topic in section.subsections.all() if self.has_view_permission(request, topic)]
        context = {"section": section, "lessons": lessons, "topics": topics,
                   "publication_status": self.publication_status(section)}
        return render(request, "admin/courses/section/preview.html", context)


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    list_display = ["title", "section", "position"]
    list_filter = ["section__course"]
    search_fields = ["title", "section__title", "section__course__title"]
    inlines = [LessonQuestionInline]

    def get_urls(self):
        return [path("<int:object_id>/preview/", self.admin_site.admin_view(require_safe(self.preview_view)),
                     name="courses_lesson_preview")] + super().get_urls()

    def preview_view(self, request, object_id):
        lesson = get_object_or_404(self.get_queryset(request).select_related("section__course", "section__parent"),
                                   pk=object_id)
        if not self.has_view_permission(request, lesson):
            raise PermissionDenied
        section_admin = self.admin_site.get_model_admin(Section)
        question_admin = self.admin_site.get_model_admin(LessonQuestion)
        can_preview_questions = question_admin.has_view_permission(request)
        context = {"lesson": lesson, "section": lesson.section,
                   "can_preview_questions": can_preview_questions,
                   "questions": lesson.questions.filter(active=True) if can_preview_questions else [],
                   "can_preview_section": section_admin.has_view_permission(request, lesson.section)}
        return render(request, "admin/courses/lesson/preview.html", context)


@admin.register(LessonQuestion)
class LessonQuestionAdmin(admin.ModelAdmin):
    list_display = ["prompt", "lesson", "position", "kind", "points", "active", "revision"]
    list_filter = ["kind", "active", "lesson__section__course"]
    search_fields = ["prompt", "lesson__title"]
    readonly_fields = ["revision"]
    fieldsets = [
        (None, {"fields": ["lesson", "position", "active", "kind", "points", "prompt", "revision"]}),
        ("Four-option choice", {"fields": ["option_a", "option_b", "option_c", "option_d", "correct_option"]}),
        ("Short answer", {"fields": ["accepted_answers"]}),
        ("Extended response", {"fields": ["model_answer", "grading_criterion", "student_guidance"]}),
    ]


@admin.register(LessonAnswer)
class LessonAnswerAdmin(admin.ModelAdmin):
    list_display = ["student", "question", "status", "score", "created_at", "explanation_status"]
    list_filter = ["status", "explanation_status", "question__lesson__section__course"]
    search_fields = ["student__name", "student__user__email", "question__prompt"]
    readonly_fields = [field.name for field in LessonAnswer._meta.fields]
    actions = ["mark_correct", "mark_incorrect", "retry_failed"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(permissions=["change"], description="Accept selected answers")
    def mark_correct(self, request, queryset):
        self._apply_manual_grade(queryset, accepted=True)

    @admin.action(permissions=["change"], description="Reject selected answers")
    def mark_incorrect(self, request, queryset):
        self._apply_manual_grade(queryset, accepted=False)

    @transaction.atomic
    def _apply_manual_grade(self, queryset, *, accepted):
        from .jobs import sync_lesson_completion

        status = LessonAnswer.Status
        reviewable = [status.INCORRECT, status.REVIEW, status.ERROR]
        if not accepted:
            reviewable.append(status.CORRECT)
        answers = (queryset.filter(status__in=reviewable, question_revision=F("question__revision"))
                   .select_related("question").select_for_update(of=("self", "question")))
        for answer in answers:
            question = answer.question
            answer.status = status.CORRECT if accepted else status.INCORRECT
            answer.criteria_scores = [row["points"] if accepted else 0 for row in question.marking_rows()]
            answer.score = sum(answer.criteria_scores)
            answer.review_reason = LessonAnswer.TEACHER_REVIEWED
            answer.checked_at = timezone.now()
            answer.explanation = ""
            answer.explanation_status = LessonAnswer.ExplanationStatus.NONE
            answer.explanation_started_at = None
            answer.save(update_fields=["status", "score", "criteria_scores", "review_reason", "checked_at",
                                       "explanation", "explanation_status", "explanation_started_at"])
            sync_lesson_completion(answer.student_id, question.lesson_id)

    @admin.action(permissions=["change"], description="Retry failed grading")
    def retry_failed(self, request, queryset):
        queryset.filter(status=LessonAnswer.Status.ERROR).update(status=LessonAnswer.Status.PENDING,
                                                                  review_reason="", grading_started_at=None)


@admin.register(LessonProgress)
class LessonProgressAdmin(admin.ModelAdmin):
    list_display = ["student", "lesson", "opened_at", "completed_at"]
    list_filter = ["lesson__section__course", "completed_at"]
    search_fields = ["student__name", "student__user__email", "lesson__title"]
    readonly_fields = ["student", "lesson", "opened_at", "completed_at"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
