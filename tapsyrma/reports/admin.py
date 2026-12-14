from django.contrib import admin

from .models import QuestionReport


@admin.register(QuestionReport)
class QuestionReportAdmin(admin.ModelAdmin):
    list_display = ("location", "category", "created_at", "resolved")
    list_filter = ("resolved", "category")
    list_select_related = ("lesson_question__lesson__section", "exam_question__exam")
    search_fields = ("comment", "lesson_question__question_id", "lesson_question__prompt", "exam_question__stem")
    readonly_fields = ("created_at", "location", "question_text", "category", "comment")
    fields = (*readonly_fields, "resolved")

    @admin.display(description="Question")
    def location(self, obj):
        if obj.lesson_question_id:
            return f"{obj.lesson_question} · revision {obj.lesson_revision}"
        return str(obj.exam_question)

    @admin.display(description="Question text")
    def question_text(self, obj):
        return obj.lesson_question.prompt if obj.lesson_question_id else obj.exam_question.stem

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
