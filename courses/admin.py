from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_POST, require_safe

from .lesson_layout import chapter_navigation
from .mastery import objective_mastery
from exams.models import Exam

from .models import Course, Lesson, LessonAnswer, LessonProgress, LessonQuestion, PortableChapterSource, Section
from .practice import prepare_structured_controls
from .views import _display_blocks, _processor_id


def _processor_redirect(request, section, view, *args):
    chapter_id = _processor_id(section)
    if not chapter_id:
        return None
    if not request.user.is_superuser and section.course.created_by_id != request.user.pk:
        raise PermissionDenied
    return redirect(view, chapter_id, *args)


class SectionInline(admin.TabularInline):
    model = Section
    extra = 1
    show_change_link = True
    fields = ["position", "title", "description", "published"]

    def get_queryset(self, request):
        return super().get_queryset(request).filter(parent__isnull=True).exclude(processor_versions__active=True)


class LessonInline(admin.TabularInline):
    model = Lesson
    extra = 1
    show_change_link = True
    fields = ["position", "title", "content"]


class LessonQuestionInline(admin.StackedInline):
    model = LessonQuestion
    extra = 1
    show_change_link = True
    fieldsets = [
        (None, {"fields": [("position", "active", "kind", "points"), "prompt",
                           ("option_a", "option_b"), ("option_c", "option_d"), "correct_option",
                           "accepted_answers", "model_answer", "grading_criterion", "student_guidance"]}),
        ("Structured question", {"classes": ["collapse"], "fields": ["structured_options", "interaction"]}),
    ]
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


class AssessmentDurationForm(forms.Form):
    duration_minutes = forms.IntegerField(min_value=1, max_value=1440, label="Duration in minutes")


@admin.register(Section)
class SectionAdmin(admin.ModelAdmin):
    list_display = ["title", "course", "parent", "position", "publication_status"]
    list_filter = ["course__grade", "course", "parent"]
    list_select_related = ["course", "parent"]
    search_fields = ["title", "course__title", "parent__title"]
    inlines = [LessonInline]

    def has_change_permission(self, request, obj=None):
        if obj and _processor_id(obj) and not request.user.is_superuser and obj.course.created_by_id != request.user.pk:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj and _processor_id(obj)) and super().has_delete_permission(request, obj)

    def get_inlines(self, request, obj=None):
        if obj and _processor_id(obj):
            return []
        return super().get_inlines(request, obj)

    @admin.display(description="Chapter status")
    def publication_status(self, obj):
        chapter = obj.parent if obj.parent_id else obj
        return "Published" if chapter.published else "Draft"

    def get_exclude(self, request, obj=None):
        return ["published"] if obj and obj.parent_id else super().get_exclude(request, obj)

    def get_readonly_fields(self, request, obj=None):
        if obj and _processor_id(obj):
            return ["course", "parent", "position", "title"]
        if obj and obj.parent_id:
            return [*super().get_readonly_fields(request, obj), "publication_status"]
        return super().get_readonly_fields(request, obj)

    def save_model(self, request, obj, form, change):
        if obj.parent_id:
            obj.published = False
        super().save_model(request, obj, form, change)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "parent":
            kwargs["queryset"] = Section.objects.filter(parent__isnull=True).exclude(processor_versions__active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_urls(self):
        return [
            path("<int:object_id>/preview/", self.admin_site.admin_view(require_safe(self.preview_view)),
                 name="courses_section_preview"),
            path("<int:object_id>/mastery/", self.admin_site.admin_view(require_safe(self.mastery_view)),
                 name="courses_section_mastery"),
            path("<int:object_id>/sources/", self.admin_site.admin_view(require_safe(self.sources_view)),
                 name="courses_section_sources"),
            path("<int:object_id>/sources/visibility/",
                 self.admin_site.admin_view(require_POST(self.paper_visibility_view)),
                 name="courses_section_paper_visibility"),
            path("<int:object_id>/assessment-duration/",
                 self.admin_site.admin_view(require_POST(self.assessment_duration_view)),
                 name="courses_section_assessment_duration"),
        ] + super().get_urls()

    def _can_view_objective_mastery(self, request, section=None):
        answer_admin = self.admin_site.get_model_admin(LessonAnswer)
        return self.has_view_permission(request, section) and answer_admin.has_view_permission(request)

    def _can_view_sources(self, request, section=None):
        question_admin = self.admin_site.get_model_admin(LessonQuestion)
        return self.has_view_permission(request, section) and question_admin.has_view_permission(request)

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        context["can_view_assessment"] = (
            obj is not None and obj.assessment_id is not None
            and self.admin_site.get_model_admin(Exam).has_view_permission(request, obj.assessment)
        )
        context["can_view_objective_mastery"] = obj is not None and self._can_view_objective_mastery(request, obj)
        context["can_view_sources"] = (obj is not None and self._can_view_sources(request, obj)
                                       and hasattr(obj, "portable_source"))
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)

    def mastery_view(self, request, object_id):
        if not self._can_view_objective_mastery(request):
            raise PermissionDenied
        section = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self.has_view_permission(request, section):
            raise PermissionDenied
        processor = _processor_redirect(request, section, "processor_insights")
        if processor:
            return processor
        context = {
            **self.admin_site.each_context(request),
            "title": "Objective mastery",
            "section": section,
            "mastery": objective_mastery(section),
        }
        return render(request, "admin/courses/section/mastery.html", context)

    def sources_view(self, request, object_id):
        section = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self._can_view_sources(request, section):
            raise PermissionDenied
        source = get_object_or_404(PortableChapterSource, section=section)
        manifest = source.metadata.get("manifest", {})
        units = {unit["id"]: unit["title"] for unit in manifest.get("units", [])}
        refs = [(units.get(unit_id, unit_id), rows)
                for unit_id, rows in source.metadata.get("optional_references", {}).items()]
        return render(request, "admin/courses/section/sources.html", {
            **self.admin_site.each_context(request),
            "title": "Teacher sources",
            "section": section,
            "references": refs,
            "adaptations": [row for row in source.metadata.get("source_register", [])
                            if isinstance(row, dict) and row.get("final_used_by")]
                           if source.metadata.get("manifest", {}).get("id") == "IG0478-C04" else [],
            "approved_papers": source.approved_paper_ids,
            "can_approve": self.has_change_permission(request, section),
            "objectives": source.metadata.get("objectives", []),
            "report": source.metadata.get("validation_report", {}),
        })

    @transaction.atomic
    def paper_visibility_view(self, request, object_id):
        section = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self._can_view_sources(request, section) or not self.has_change_permission(request, section):
            raise PermissionDenied
        source = get_object_or_404(PortableChapterSource.objects.select_for_update(), section=section)
        known = {item["reference"]["id"] for rows in source.metadata["optional_references"].values()
                 for item in rows}
        identifier, action = request.POST.get("paper"), request.POST.get("action")
        if identifier not in known or action not in ("approve", "hide"):
            return HttpResponseBadRequest("Choose a paper in this chapter.")
        approved = set(source.approved_paper_ids)
        if action == "approve":
            approved.add(identifier)
        else:
            approved.discard(identifier)
        source.approved_paper_ids = sorted(approved)
        source.save(update_fields=["approved_paper_ids"])
        return redirect("admin:courses_section_sources", object_id=section.pk)

    def preview_view(self, request, object_id):
        section = get_object_or_404(self.get_queryset(request).select_related("course", "parent", "assessment"),
                                    pk=object_id)
        if not self.has_view_permission(request, section):
            raise PermissionDenied
        processor = _processor_redirect(request, section, "processor_teacher")
        if processor:
            return processor
        lesson_admin = self.admin_site.get_model_admin(Lesson)
        lessons = [lesson for lesson in section.lessons.all() if lesson_admin.has_view_permission(request, lesson)]
        topics = [topic for topic in section.subsections.all() if self.has_view_permission(request, topic)]
        assessment = section.assessment if section.assessment_id and section.assessment.portable_data else None
        duration_form = None
        if assessment and self._can_set_assessment_duration(request, section, assessment):
            duration_form = AssessmentDurationForm(initial={"duration_minutes": assessment.duration_minutes})
        navigation = chapter_navigation(section, lessons, preview=True)
        context = {"section": section, "lessons": lessons, "topics": topics, "assessment": assessment,
                   "preview": True, "course": section.course, **navigation,
                   "duration_form": duration_form, "exam_admin": request.user.is_superuser,
                   "publication_status": self.publication_status(section)}
        template = "courses/unit/map.html" if navigation else "admin/courses/section/preview.html"
        return render(request, template, context)

    def _can_set_assessment_duration(self, request, section, assessment):
        return (self.has_change_permission(request, section) and request.user.has_perm("exams.change_exam")
                and not assessment.published and not assessment.answers_released
                and not assessment.invitation_set.exists())

    @transaction.atomic
    def assessment_duration_view(self, request, object_id):
        section = get_object_or_404(self.get_queryset(request), pk=object_id, assessment__isnull=False)
        assessment = get_object_or_404(Exam.objects.select_for_update(), pk=section.assessment_id)
        if not assessment.portable_data or not self._can_set_assessment_duration(request, section, assessment):
            raise PermissionDenied
        form = AssessmentDurationForm(request.POST)
        if not form.is_valid():
            messages.error(request, form.errors["duration_minutes"][0])
        else:
            assessment.duration_minutes = form.cleaned_data["duration_minutes"]
            assessment.save(update_fields=["duration_minutes"])
            messages.success(request, "Assessment duration saved.")
        return redirect("admin:courses_section_preview", object_id=section.pk)


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    list_display = ["title", "section", "position", "lesson_type", "estimated_minutes"]
    list_filter = ["section__course", "lesson_type"]
    search_fields = ["title", "section__title", "section__course__title"]
    inlines = [LessonQuestionInline]

    def has_change_permission(self, request, obj=None):
        return not (obj and _processor_id(obj.section)) and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return not (obj and _processor_id(obj.section)) and super().has_delete_permission(request, obj)

    def get_inlines(self, request, obj=None):
        if obj and _processor_id(obj.section):
            return []
        return super().get_inlines(request, obj)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "section":
            kwargs["queryset"] = Section.objects.exclude(processor_versions__active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_exclude(self, request, obj=None):
        if obj is None or obj.lesson_type == Lesson.Type.MIXED:
            return ["unit_id", "lesson_type", "estimated_minutes", "objective_ids", "prerequisites",
                    "content_blocks"]
        return super().get_exclude(request, obj)

    def get_urls(self):
        return [path("<int:object_id>/preview/", self.admin_site.admin_view(require_safe(self.preview_view)),
                     name="courses_lesson_preview")] + super().get_urls()

    def preview_view(self, request, object_id):
        lesson = get_object_or_404(self.get_queryset(request).select_related("section__course", "section__parent"),
                                   pk=object_id)
        if not self.has_view_permission(request, lesson):
            raise PermissionDenied
        processor = _processor_redirect(request, lesson.section, "processor_preview", lesson.position)
        if processor:
            return processor
        section_admin = self.admin_site.get_model_admin(Section)
        question_admin = self.admin_site.get_model_admin(LessonQuestion)
        can_preview_questions = question_admin.has_view_permission(request)
        questions = list(lesson.questions.filter(active=True)) if can_preview_questions else []
        for question in questions:
            prepare_structured_controls(question)
        layout = _display_blocks(lesson, questions)
        if layout["unit_design"] and section_admin.has_view_permission(request, lesson.section):
            lessons = [row for row in lesson.section.lessons.defer("content", "content_blocks")
                       if self.has_view_permission(request, row)]
            layout.update(chapter_navigation(lesson.section, lessons, lesson, preview=True))
            layout["lessons"] = lessons
            layout["assessment"] = lesson.section.assessment
        context = {"lesson": lesson, "section": lesson.section,
                   "can_preview_questions": can_preview_questions, "questions": questions,
                   **layout, "preview": True, "current": lesson,
                   "can_preview_section": section_admin.has_view_permission(request, lesson.section)}
        return render(request, "admin/courses/lesson/preview.html", context)


@admin.register(LessonQuestion)
class LessonQuestionAdmin(admin.ModelAdmin):
    list_display = ["prompt", "lesson", "position", "kind", "points", "active", "revision"]
    list_filter = ["kind", "active", "lesson__section__course"]
    search_fields = ["prompt", "lesson__title"]
    readonly_fields = ["revision"]

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(lesson__section__processor_versions__active=True)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "lesson":
            kwargs["queryset"] = Lesson.objects.exclude(section__processor_versions__active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    fieldsets = [
        (None, {"fields": ["lesson", "position", "active", "kind", "points", "prompt", "revision",
                           "question_id", "objective_ids", "metadata"]}),
        ("Four-option choice", {"fields": ["option_a", "option_b", "option_c", "option_d", "correct_option"]}),
        ("Short answer", {"fields": ["accepted_answers"]}),
        ("Extended response", {"fields": ["model_answer", "grading_criterion", "student_guidance"]}),
        ("Structured question", {"fields": ["structured_options", "interaction"]}),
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
            if question.has_portable_marking:
                answer.score = question.points if accepted else 0
                answer.criteria_scores = []
            else:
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
        queryset.filter(status=LessonAnswer.Status.ERROR, score__isnull=True).update(
            status=LessonAnswer.Status.PENDING, review_reason="", grading_started_at=None,
            grading_retry_at=None, grading_failures=None,
        )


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
