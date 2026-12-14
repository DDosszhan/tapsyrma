from decimal import Decimal
import hashlib
import hmac
import json
import secrets
import uuid

from django import forms
from django.contrib import admin
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import Q
from django.forms.models import BaseInlineFormSet
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from question_engine.marking import score_marking_model
from .ai import blueprint, suggest_marking_scheme
from .fixed_questions import (XLSX_COLUMNS, answer_items_from_question, normalize_question, read_fixed_questions,
                              validate_question_image, validate_question_set, validate_stored_questions)
from .models import Attempt, AttemptVisibilityEvent, Exam, ExamQuestionRule, GradeAppeal, Invitation, Question, RegradeJob, SharedCode, Student
from .regrade import enqueue_regrade
from .student_import import read_student_emails
from .syllabus import extract_syllabus_text, validate_syllabus_file
from .trace_answers import format_trace_answer, is_trace_question
from .part_answers import format_parts_answer, is_parts_question


def new_code():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(8))
        digest = hmac.new(settings.SECRET_KEY.encode(), code.encode(), hashlib.sha256).hexdigest()
        if not Invitation.objects.filter(code_hash=digest).exists() and not SharedCode.objects.filter(code_hash=digest).exists():
            return code, digest


def automatic_rules(count, total_points):
    if count < 1 or total_points != int(total_points) or total_points < count:
        raise ValidationError("Automatic allocation requires whole-number points: at least one per question.")
    total = int(total_points)
    for mcq_count in sorted(range(count), key=lambda value: (abs(value * 4 - count), value)):
        open_count = count - mcq_count
        open_points, remainder = divmod(total - mcq_count, open_count)
        if open_points >= 1 and remainder == 0:
            return ([(ExamQuestionRule.Kind.MCQ, mcq_count, 1)] if mcq_count else []) + [
                (ExamQuestionRule.Kind.OPEN, open_count, open_points)]
    raise ValidationError("Could not allocate points across questions.")


class ExamAdminForm(forms.ModelForm):
    questions_file = forms.FileField(label="Загрузить вопросы", required=False,
        help_text="XLSX, TXT, PDF или DOCX. Файл можно добавить сразу или позже в черновик.")

    class Meta:
        model = Exam
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            for name, label in (("title", "Название"), ("subject", "Предмет"),
                                ("grade", "Класс"), ("duration_minutes", "Длительность (минуты)")):
                if name in self.fields:
                    self.fields[name].label = label
            if "questions_file" in self.fields:
                url = reverse("admin:exams_exam_question_template")
                self.fields["questions_file"].help_text = format_html(
                    'XLSX, TXT, PDF или DOCX. <a href="{}">Скачать шаблон XLSX</a>.', url)
        if "mode" in self.fields:
            self.fields["mode"].required = False
        if "published" in self.fields:
            self.fields["published"].help_text = (
                "Show the exam in the list and allow new attempts. Students can finish attempts they "
                "already started and view their submitted work."
            )
        for name in ("question_count", "total_points"):
            if name in self.fields:
                self.fields[name].required = False

    def clean(self):
        cleaned = super().clean()
        mode = (Exam.Mode.FIXED if not self.instance.pk and "mode" not in self.fields
                else cleaned.get("mode") or self.instance.mode)
        cleaned["mode"] = mode
        self.instance.mode = mode
        self.imported_questions = None
        publishing = cleaned.get("published") and self.instance.pk
        if self.instance.pk and self.instance.portable_data and cleaned.get("answers_released"):
            if publishing or Attempt.objects.filter(invitation__exam=self.instance, status=Attempt.Status.ACTIVE).exists():
                self.add_error("answers_released", "Close this assessment and wait for active attempts before releasing feedback.")
        upload_questions = cleaned.get("questions_file")
        if upload_questions:
            try:
                rows = read_fixed_questions(upload_questions)
                if any(row["grading_mode"] == Question.GradingMode.MANUAL for row in rows):
                    raise ValidationError("В новом тесте используется проверка ИИ. Удалите режим manual из файла.")
                self.imported_questions = rows
            except ValidationError as exc:
                self.add_error("questions_file", exc)
        upload = self.files.get("syllabus_file") if mode == Exam.Mode.GENERATED else None
        if upload:
            try:
                validate_syllabus_file(upload)
                text = (cleaned.get("syllabus_text") or "").strip()
                original_text = (self.initial.get("syllabus_text") or "").strip()
                if not text or text == original_text:
                    cleaned["syllabus_text"] = extract_syllabus_text(upload)
            except ValidationError as exc:
                self.add_error("syllabus_file", exc)
        if mode == Exam.Mode.FIXED:
            if not self.instance.pk:
                cleaned["question_count"] = 0
                cleaned["total_points"] = Decimal("0")
                self.instance.question_count = 0
                self.instance.total_points = Decimal("0")
            if publishing and not self.instance.invitation_set.exists():
                try:
                    _, count, points = validate_stored_questions(self.instance)
                    if (not self.instance.published and self.instance.questions.filter(
                            invitation__isnull=True, grading_mode=Question.GradingMode.MANUAL).exists()):
                        raise ValidationError("Перед публикацией переключите вопросы из ручного режима на AI grading.")
                    if not self.instance.published:
                        for question in self.instance.questions.filter(invitation__isnull=True, kind="open"):
                            if (question.image or question.requires_image) and (
                                    _needs_marking_scheme(question) or not question.model_answer.strip()):
                                raise ValidationError(
                                    f"Для вопроса {question.slot} с изображением вручную задайте критерии и образец ответа.")
                    self.instance.question_count = count
                    self.instance.total_points = Decimal(points)
                    if "question_count" in self.fields:
                        cleaned["question_count"] = count
                    if "total_points" in self.fields:
                        cleaned["total_points"] = Decimal(points)
                except ValidationError as exc:
                    self.add_error("published", exc)
        elif cleaned.get("auto_structure") and cleaned.get("question_count") is not None and cleaned.get("total_points") is not None:
            try:
                automatic_rules(cleaned["question_count"], cleaned["total_points"])
            except ValidationError as exc:
                self.add_error("total_points", exc)
        if mode == Exam.Mode.GENERATED:
            for name in ("question_count", "total_points"):
                if cleaned.get(name) is None and name in self.fields:
                    self.add_error(name, "This field is required for generated exams.")
        if cleaned.get("published") and not self.instance.pk:
            self.add_error("published", "Save the exam and its questions first.")
        if mode == Exam.Mode.GENERATED and publishing:
            try:
                blueprint(self.instance)
            except ValidationError as exc:
                self.add_error("published", exc)
        return cleaned


class QuestionRuleFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return

        rows = [form.cleaned_data for form in self.forms if form.cleaned_data and not form.cleaned_data.get("DELETE")]
        if not rows:
            raise ValidationError("Add at least one question type.")
        kinds = [row["kind"] for row in rows]
        if len(kinds) != len(set(kinds)):
            raise ValidationError("A question type cannot be added twice.")

        question_count = sum(row["count"] for row in rows)
        total_points = sum((row["points_each"] * row["count"] for row in rows), Decimal("0"))
        if self.instance.question_count is not None and question_count != self.instance.question_count:
            raise ValidationError(f"The total number of questions across types must be {self.instance.question_count}; current total: {question_count}.")
        if self.instance.total_points is not None and total_points != self.instance.total_points:
            raise ValidationError(f"The total points across types must be {self.instance.total_points}; current total: {total_points}.")


class QuestionRuleInline(admin.TabularInline):
    model = ExamQuestionRule
    formset = QuestionRuleFormSet
    extra = 2
    min_num = 1
    validate_min = True
    max_num = len(ExamQuestionRule.Kind.choices)
    verbose_name = "Question type"
    verbose_name_plural = "Question types — delete a row to exclude a type"


class FixedQuestionForm(forms.ModelForm):
    answer_items = forms.CharField(
        label="Ответы по строкам", required=False, widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Пропуски: ответ на строку, варианты через |. Сопоставление: слева => справа. Несколько вариантов: 1,3. Порядок: один элемент на строку.")
    option_1 = forms.CharField(label="Option 1", required=False)
    option_2 = forms.CharField(label="Option 2", required=False)
    option_3 = forms.CharField(label="Option 3", required=False)
    option_4 = forms.CharField(label="Option 4", required=False)
    correct_option_number = forms.CharField(label="Correct option (1–4 or A–D)", required=False)
    criteria_text = forms.CharField(
        label="Criteria", required=False, widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional for open answers. One per line, e.g. '1: Correct method'.")

    class Meta:
        model = Question
        fields = ["slot", "kind", "grading_mode", "points", "subtopic", "stem", "image", "requires_image",
                  "model_answer", "subtopic_explanation", "answer_explanation"]
        widgets = {"stem": forms.Textarea(attrs={"rows": 4}),
                   "model_answer": forms.Textarea(attrs={"rows": 2}),
                   "subtopic_explanation": forms.Textarea(attrs={"rows": 2}),
                   "answer_explanation": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.grading_mode == Question.GradingMode.MANUAL:
            self.fields["grading_mode"].help_text = "Старый ручной режим: выберите AI grading для нового сценария."
        else:
            self.fields["grading_mode"].choices = [(Question.GradingMode.AI, "AI grading")]
            self.fields["grading_mode"].widget = forms.HiddenInput()
        if self.instance.pk:
            if self.instance.kind in (Question.Kind.CLOZE, Question.Kind.MATCHING,
                                      Question.Kind.MULTISELECT, Question.Kind.ORDERING):
                self.fields["answer_items"].initial = answer_items_from_question(self.instance)
                self.fields["criteria_text"].disabled = True
                self.fields["model_answer"].disabled = True
            for number, option in enumerate(self.instance.options[:4], 1):
                self.fields[f"option_{number}"].initial = option
            if self.instance.kind == "mcq" and self.instance.correct_option is not None:
                self.fields["correct_option_number"].initial = self.instance.correct_option + 1
            self.fields["criteria_text"].initial = "\n".join(
                f"{row['points']}: {row['criterion']}" for row in self.instance.rubric)

    def clean_image(self):
        image = self.cleaned_data.get("image")
        if isinstance(image, UploadedFile):
            validate_question_image(image)
        return image

    def clean(self):
        cleaned = super().clean()
        if any(name not in cleaned for name in ("slot", "kind", "grading_mode", "points", "stem")):
            return cleaned
        if (self.instance.pk and self.instance.kind in (Question.Kind.CLOZE, Question.Kind.MATCHING,
                                                       Question.Kind.MULTISELECT, Question.Kind.ORDERING)
                and cleaned["kind"] != self.instance.kind):
            raise ValidationError("Для смены типа составного вопроса загрузите его заново с новым ключом.")
        try:
            row = normalize_question({
                "slot": cleaned["slot"], "kind": cleaned["kind"],
                "grading_mode": cleaned["grading_mode"], "points": cleaned["points"],
                "subtopic": cleaned.get("subtopic"), "stem": cleaned["stem"],
                "options": (self.instance.options if cleaned["kind"] == Question.Kind.MATCHING
                            and self.instance.kind == Question.Kind.MATCHING else
                            [cleaned.get(f"option_{number}") for number in range(1, 5)]),
                "options_hint": (self.instance.options if cleaned["kind"] == Question.Kind.ORDERING
                                 and self.instance.kind == Question.Kind.ORDERING else None),
                "correct_option_number": cleaned.get("correct_option_number"),
                "rubric": cleaned.get("criteria_text"), "model_answer": cleaned.get("model_answer"),
                "answer_items": cleaned.get("answer_items"),
                "selection_rule": (self.instance.interaction or {}).get("selection_rule", "")
                if cleaned["kind"] == Question.Kind.MULTISELECT else "",
                "ordering_rule": (self.instance.interaction or {}).get("scoring_rule", "")
                if cleaned["kind"] == Question.Kind.ORDERING else "",
                "matching_rule": (self.instance.interaction or {}).get("scoring_rule", "")
                if cleaned["kind"] == Question.Kind.MATCHING else "",
                "cloze_group_sizes": (self.instance.interaction or {}).get("group_sizes", [])
                if cleaned["kind"] == Question.Kind.CLOZE else [],
                "response_layout": (self.instance.interaction or {}).get("response_layout", "")
                if cleaned["kind"] == Question.Kind.OPEN else "",
                "response_parts": (self.instance.interaction or {}).get("parts", [])
                if cleaned["kind"] == Question.Kind.OPEN else [],
                "subtopic_explanation": cleaned.get("subtopic_explanation"),
                "answer_explanation": cleaned.get("answer_explanation"),
                "requires_image": cleaned.get("requires_image"),
            }, reference=f"Question {cleaned['slot']}")
        except ValidationError as exc:
            raise ValidationError(exc.messages) from exc
        self.instance.options = row["options"]
        self.instance.interaction = row["interaction"]
        self.instance.correct_option = row["correct_option"]
        self.instance.rubric = row["rubric"]
        self.instance.requires_image = row["requires_image"]
        cleaned["model_answer"] = row["model_answer"]
        cleaned["_fixed"] = row
        return cleaned


class FixedQuestionFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(form.errors for form in self.forms):
            return
        rows = [form.cleaned_data["_fixed"] for form in self.forms
                if form.cleaned_data and not form.cleaned_data.get("DELETE")]
        _, count, points = validate_question_set(rows, require_questions=self.instance.published)
        if self.instance.published:
            if any(row["grading_mode"] == Question.GradingMode.MANUAL for row in rows):
                raise ValidationError("Перед публикацией переключите вопросы из ручного режима на AI grading.")
            for form in self.forms:
                if form.cleaned_data and not form.cleaned_data.get("DELETE"):
                    row = form.cleaned_data["_fixed"]
                    if row["requires_image"] and not form.cleaned_data.get("image"):
                        raise ValidationError(f"Question {row['slot']} needs its image before publishing.")
                    if row["kind"] == "open" and (form.cleaned_data.get("image") or row["requires_image"]):
                        if (row["rubric"] == [{"criterion": "Correct and complete answer", "points": row["points"]}]
                                or not row["model_answer"].strip()):
                            raise ValidationError(
                                f"Для вопроса {row['slot']} с изображением вручную задайте критерии и образец ответа.")
        self.instance.question_count = count
        self.instance.total_points = Decimal(points)


class FixedQuestionInline(admin.StackedInline):
    model = Question
    form = FixedQuestionForm
    formset = FixedQuestionFormSet
    extra = 0
    readonly_fields = ["scheme_link"]
    fieldsets = [
        (None, {"fields": [("slot", "kind", "points"), "stem", "answer_items", "criteria_text", "scheme_link"]}),
        ("Дополнительно", {"classes": ["collapse"], "fields": [
            "grading_mode", ("image", "requires_image"), ("option_1", "option_2"),
            ("option_3", "option_4"), "correct_option_number", "model_answer",
            "subtopic", "subtopic_explanation", "answer_explanation",
        ]}),
    ]
    verbose_name = "Fixed question"
    verbose_name_plural = "Fixed questions — exactly the same wording for every student"

    def get_queryset(self, request):
        return super().get_queryset(request).filter(invitation__isnull=True)

    @admin.display(description="Схема оценивания")
    def scheme_link(self, obj):
        if (not obj.pk or obj.kind != ExamQuestionRule.Kind.OPEN
                or obj.grading_mode != Question.GradingMode.AI
                or obj.image or obj.requires_image
                or obj.exam.published or obj.exam.invitation_set.exists()
                or not _needs_marking_scheme(obj)):
            return ""
        url = reverse("admin:exams_exam_generate_scheme", args=[obj.exam_id, obj.pk])
        return format_html('<a href="{}">Сгенерировать схему оценивания</a> (сначала сохраните изменения)', url)


def _needs_marking_scheme(question):
    return question.rubric == [{"criterion": "Correct and complete answer", "points": question.points}]


class FixedQuestionUploadForm(forms.Form):
    file = forms.FileField(label="Question file", help_text="XLSX, TXT, PDF or DOCX; up to 10 MB.")


def _legacy_generated_submission(request):
    if request.method != "POST" or request.POST.get("mode") == Exam.Mode.FIXED:
        return False
    return (request.POST.get("mode") == Exam.Mode.GENERATED
            or "syllabus_text" in request.POST or "question_rules-TOTAL_FORMS" in request.POST)


@admin.register(Exam)
class ExamAdmin(admin.ModelAdmin):
    form = ExamAdminForm
    inlines = [QuestionRuleInline, FixedQuestionInline]
    list_display = ["title", "subject", "grade", "mode", "question_count", "duration_minutes", "total_points", "published", "created_at"]
    list_filter = ["grade", "mode", "subject"]
    search_fields = ["title", "subject", "syllabus_text"]
    readonly_fields = ["created_by", "created_at", "updated_at", "upload_questions_link",
                       "generate_schemes_control", "portable_preview"]
    fieldsets = [
        ("Exam", {"fields": ["title", "subject", "grade", "mode"]}),
        ("Syllabus", {"fields": ["syllabus_file", "syllabus_text"], "description": "Upload a TXT, PDF or DOCX file, or paste the text. Check the extracted text after saving."}),
        ("Structure", {"fields": ["question_count", "total_points", "duration_minutes", "auto_structure", "published"], "description": "Automatic: about 25% MCQ and the rest open response; points are allocated to match your totals. To customize, clear the checkbox and edit the question types below."}),
        ("Upload fixed questions", {"fields": ["upload_questions_link"], "description": "Save a fixed exam draft, then upload a file or enter questions below."}),
        ("History", {"fields": ["created_by", "created_at", "updated_at"], "classes": ["collapse"]}),
    ]

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        # The chapter still uses the individual change and history views.
        if request.resolver_match and request.resolver_match.url_name == "exams_exam_changelist":
            return queryset.filter(course_chapters__isnull=True)
        return queryset

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        chapter = obj.course_chapters.select_related("course").first() if obj and change else None
        if chapter:
            context.update(assessment_chapter=chapter, title="Assessment settings", show_save_and_add_another=False)
            context["adminform"].form.fields["published"].help_text = (
                "Allow students to start this assessment in the published chapter. "
                "Students can finish attempts they already started and view their submitted work."
            )
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)

    def response_post_save_change(self, request, obj):
        chapter_id = obj.course_chapters.values_list("pk", flat=True).first()
        if chapter_id:
            return HttpResponseRedirect(reverse("admin:courses_section_change", args=[chapter_id]))
        return super().response_post_save_change(request, obj)

    def get_fieldsets(self, request, obj=None):
        if not obj and not _legacy_generated_submission(request):
            return [("Новый тест", {"fields": ["title", "subject", "grade", "duration_minutes", "questions_file"],
                "description": "Загрузите вопросы, затем проверьте схемы оценивания и опубликуйте тест."})]
        if obj and obj.portable_data:
            groups = [
                ("Тест", {"fields": ["title", "subject", "grade", "duration_minutes", "question_count", "total_points"]}),
                ("Импортированное задание", {"fields": ["portable_preview", "student_instructions"]}),
                ("Публикация", {"fields": ["published"]}),
            ]
            if obj.published or obj.invitation_set.exists():
                groups.append(("После проверки", {"fields": ["answers_released"]}))
            return groups
        if obj and obj.mode == Exam.Mode.FIXED:
            groups = [
                ("Тест", {"fields": ["title", "subject", "grade", "duration_minutes"]}),
                ("Для учеников", {"fields": ["student_instructions", "reference_text"]}),
                ("Вопросы", {"fields": ["question_count", "total_points", "upload_questions_link",
                                         "generate_schemes_control"],
                              "description": "Проверьте вопросы и схемы оценивания ниже. Сохраните изменения перед публикацией."}),
                ("Публикация", {"fields": ["published"]}),
            ]
            if obj.published or obj.invitation_set.exists():
                groups.append(("После завершения теста", {"fields": ["answers_released"],
                               "classes": ["collapse"],
                               "description": (
                                   "Пояснения и критерии появятся после снятия теста с публикации "
                                   "и окончания активных попыток. Галочка открывает также ключи и образцы ответов."
                               )}))
            return groups
        return super().get_fieldsets(request, obj)

    @admin.display(description="Предпросмотр и ключи")
    def portable_preview(self, obj):
        return format_html(
            '{} · <a href="{}">Предпросмотр для ученика</a> · <a href="{}?exam__id__exact={}">Ключи для учителя</a>',
            obj.portable_data["id"], reverse("exam_preview", args=[obj.pk]),
            reverse("admin:exams_question_changelist"), obj.pk,
        )

    @admin.display(description="Import questions")
    def upload_questions_link(self, obj):
        if not obj or not obj.pk:
            return "Сначала сохраните черновик."
        if obj.mode != Exam.Mode.FIXED:
            return "Available for fixed exams."
        if obj.published or obj.invitation_set.exists():
            return "После публикации или выдачи кода вопросы менять нельзя."
        url = reverse("admin:exams_exam_upload_questions", args=[obj.pk])
        return format_html('<a href="{}">Загрузить вопросы из файла</a>', url)

    @admin.display(description="Сгенерировать схемы")
    def generate_schemes_control(self, obj):
        if not obj or obj.mode != Exam.Mode.FIXED or obj.published or obj.invitation_set.exists():
            return ""
        questions = obj.questions.filter(invitation__isnull=True, kind=ExamQuestionRule.Kind.OPEN,
                                         grading_mode=Question.GradingMode.AI).order_by("slot")
        questions = list(questions)
        urls = [reverse("admin:exams_exam_generate_scheme", args=[obj.pk, question.pk])
                for question in questions if not question.image and not question.requires_image
                and _needs_marking_scheme(question)]
        image_note = "Для вопросов с изображением вручную задайте критерии и образец ответа."
        incomplete_image = any((question.image or question.requires_image)
                               and (_needs_marking_scheme(question) or not question.model_answer.strip())
                               for question in questions)
        if not urls:
            if incomplete_image:
                return image_note
            return "Все открытые вопросы уже имеют схемы оценивания."
        return format_html(
            '<button type="button" id="generate-schemes" data-urls="{}">'
            'Сгенерировать схемы для текстовых вопросов ({})</button> '
            '<span id="generate-schemes-progress"></span> {}',
            json.dumps(urls), len(urls), image_note if incomplete_image else "")

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        if change and form.instance.invitation_set.exists():
            return
        if not change and form.imported_questions:
            Question.objects.bulk_create([Question(exam=form.instance, **row) for row in form.imported_questions])
        if form.instance.mode == Exam.Mode.FIXED:
            points = list(form.instance.questions.filter(invitation__isnull=True).values_list("points", flat=True))
            form.instance.question_count = len(points)
            form.instance.total_points = Decimal(sum(points))
            form.instance.save(update_fields=["question_count", "total_points"])
        elif form.instance.auto_structure and (
                not change or {"auto_structure", "question_count", "total_points"}.intersection(form.changed_data)):
            form.instance.question_rules.all().delete()
            ExamQuestionRule.objects.bulk_create([
                ExamQuestionRule(exam=form.instance, kind=kind, count=count, points_each=points)
                for kind, count, points in automatic_rules(form.instance.question_count, form.instance.total_points)
            ])

    def get_readonly_fields(self, request, obj=None):
        base = list(self.readonly_fields)
        if obj:
            base.append("mode")
        if obj and obj.mode == Exam.Mode.FIXED:
            base += ["question_count", "total_points"]
        if obj and (obj.published or obj.questions.exists() or obj.invitation_set.exists()):
            base += ["subject", "grade", "syllabus_file", "syllabus_text", "question_count", "total_points", "auto_structure"]
        if obj and (obj.published or obj.invitation_set.exists()):
            base += ["student_instructions", "reference_text"]
        if obj and obj.portable_data:
            base += ["title", "student_instructions", "reference_text"]
        return base

    def get_inline_instances(self, request, obj=None):
        if obj and obj.portable_data:
            return []
        if not obj and not _legacy_generated_submission(request):
            return []
        instances = super().get_inline_instances(request, obj)
        mode = obj.mode if obj else (request.POST.get("mode") or Exam.Mode.GENERATED if request.method == "POST" else None)
        if obj and (obj.published or obj.invitation_set.exists()):
            return []
        if mode == Exam.Mode.FIXED:
            return [inline for inline in instances if isinstance(inline, FixedQuestionInline)]
        if mode == Exam.Mode.GENERATED:
            if (request.method == "POST" and request.POST.get("auto_structure") == "on") or (
                obj and obj.questions.exists()
            ):
                return []
            return [inline for inline in instances if isinstance(inline, QuestionRuleInline)]
        return instances

    def response_add(self, request, obj, post_url_continue=None):
        if obj.mode == Exam.Mode.FIXED and "_addanother" not in request.POST:
            return HttpResponseRedirect(reverse("admin:exams_exam_change", args=[obj.pk]))
        return super().response_add(request, obj, post_url_continue)

    def get_urls(self):
        custom = [
            path("question-template/", self.admin_site.admin_view(self.question_template_view),
                 name="exams_exam_question_template"),
            path("<int:object_id>/upload-questions/", self.admin_site.admin_view(self.upload_questions_view),
                 name="exams_exam_upload_questions"),
            path("<int:object_id>/questions/<int:question_id>/generate-scheme/",
                 self.admin_site.admin_view(self.generate_scheme_view), name="exams_exam_generate_scheme"),
        ]
        return custom + super().get_urls()

    def generate_scheme_view(self, request, object_id, question_id):
        exam = self.get_object(request, object_id)
        if not exam or not self.has_change_permission(request, exam):
            raise PermissionDenied
        question = get_object_or_404(Question, pk=question_id, exam=exam, invitation__isnull=True)
        if (exam.portable_data or exam.mode != Exam.Mode.FIXED or exam.published or exam.invitation_set.exists()
                or question.kind != ExamQuestionRule.Kind.OPEN
                or question.grading_mode != Question.GradingMode.AI
                or question.image or question.requires_image):
            raise PermissionDenied
        error = None
        wants_json = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        if request.method == "POST":
            if not _needs_marking_scheme(question):
                error = "Эта схема уже заполнена. Исправленную вручную схему ИИ не заменяет."
            else:
                original = (question.stem, question.points, question.kind, question.grading_mode)
                try:
                    rubric = suggest_marking_scheme(question)
                    with transaction.atomic():
                        locked_exam = Exam.objects.select_for_update().get(pk=exam.pk)
                        locked = (Question.objects.select_for_update()
                                  .filter(pk=question.pk, exam=locked_exam, invitation__isnull=True).first())
                        if (locked_exam.published or locked_exam.invitation_set.exists()
                                or not locked
                                or (locked.stem, locked.points, locked.kind, locked.grading_mode) != original
                                or not _needs_marking_scheme(locked)):
                            raise ValidationError("Вопрос изменился во время генерации. Проверьте его и повторите.")
                        locked.rubric = rubric
                        locked.save(update_fields=["rubric"])
                except ValidationError as exc:
                    error = exc.messages[0]
                else:
                    if wants_json:
                        return JsonResponse({"ok": True})
                    self.message_user(request, f"Схема для вопроса {question.slot} готова. Проверьте её перед публикацией.")
                    return HttpResponseRedirect(reverse("admin:exams_exam_change", args=[exam.pk]))
        if wants_json and request.method == "POST":
            return JsonResponse({"error": error or "Не удалось сгенерировать схему."}, status=400)
        context = {**self.admin_site.each_context(request),
                   "title": f"Схема оценивания: вопрос {question.slot}", "opts": self.model._meta,
                   "exam": exam, "question": question, "error": error,
                   "change_url": reverse("admin:exams_exam_change", args=[exam.pk])}
        return render(request, "admin/exams/exam/generate_scheme.html", context)

    def question_template_view(self, request):
        if not self.has_add_permission(request):
            raise PermissionDenied
        from openpyxl import Workbook
        from io import BytesIO

        book = Workbook()
        book.active.title = "Questions"
        book.active.append(XLSX_COLUMNS)
        output = BytesIO()
        book.save(output)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = 'attachment; filename="fixed_exam_questions.xlsx"'
        return response

    def upload_questions_view(self, request, object_id):
        exam = self.get_object(request, object_id)
        if not exam or not self.has_change_permission(request, exam):
            raise PermissionDenied
        if exam.portable_data or exam.mode != Exam.Mode.FIXED or exam.published or exam.invitation_set.exists():
            raise PermissionDenied("Only a fixed exam draft without issued codes can be replaced.")
        form = FixedQuestionUploadForm(request.POST or None, request.FILES or None)
        if request.method == "POST" and form.is_valid():
            try:
                rows = read_fixed_questions(form.cleaned_data["file"])
                if any(row["grading_mode"] == Question.GradingMode.MANUAL for row in rows):
                    raise ValidationError("В новом тесте используется проверка ИИ. Удалите режим manual из файла.")
                with transaction.atomic():
                    locked = Exam.objects.select_for_update().get(pk=exam.pk)
                    if locked.portable_data or locked.mode != Exam.Mode.FIXED or locked.published or locked.invitation_set.exists():
                        raise ValidationError("This exam was published or a code was issued during upload.")
                    locked.questions.filter(invitation__isnull=True).delete()
                    Question.objects.bulk_create([Question(exam=locked, **row) for row in rows])
                    locked.question_count = len(rows)
                    locked.total_points = sum(row["points"] for row in rows)
                    locked.save(update_fields=["question_count", "total_points"])
            except ValidationError as exc:
                form.add_error("file", exc)
            else:
                self.message_user(request, f"Imported {len(rows)} questions. Review them before publishing.")
                return HttpResponseRedirect(reverse("admin:exams_exam_change", args=[exam.pk]))
        context = {**self.admin_site.each_context(request), "title": f"Import questions: {exam.title}",
                   "opts": self.model._meta, "exam": exam, "form": form,
                   "template_url": reverse("admin:exams_exam_question_template")}
        return render(request, "admin/exams/exam/upload_questions.html", context)

    class Media:
        js = ("exams/exam_admin_v2.js",)


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ["exam", "invitation", "slot", "kind", "points", "subtopic", "stem"]
    list_filter = ["exam", "kind", "slot"]
    search_fields = ["stem", "subtopic", "invitation__student__name", "invitation__student__user__email"]
    readonly_fields = ["exam", "invitation", "slot", "kind", "points", "subtopic", "stem", "options", "interaction", "correct_option",
                       "rubric", "model_answer", "subtopic_explanation", "answer_explanation", "created_at"]
    actions = None

    @admin.display(description="Метаданные импортированного вопроса")
    def imported_metadata(self, obj):
        return format_html("<pre>{}</pre>", json.dumps(obj.portable_data, ensure_ascii=False, indent=2))

    def get_readonly_fields(self, request, obj=None):
        return (*self.readonly_fields, "imported_metadata") if obj and obj.curriculum_id else self.readonly_fields

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return (request.user.is_superuser and obj is not None and not obj.invitation_id
                and not obj.curriculum_id and not obj.exam.published and not obj.exam.invitation_set.exists())


class StudentAdminForm(forms.ModelForm):
    email = forms.EmailField(label="Sign-in email", max_length=150,
                             help_text="The student must change the initial password at first sign in.")

    class Meta:
        model = Student
        fields = ["email", "name", "grade"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.fields["email"].help_text = (
                f"Initial password: {settings.STUDENT_INITIAL_PASSWORD}. It must be changed at first sign in."
            )
        if self.instance.pk and self.instance.user_id:
            self.fields["email"].initial = self.instance.user.email

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        existing = get_user_model().objects.filter(Q(username__iexact=email) | Q(email__iexact=email))
        if self.instance.user_id:
            existing = existing.exclude(pk=self.instance.user_id)
        if existing.exists():
            raise ValidationError("This email address is already used by another account.")
        return email


class StudentImportForm(forms.Form):
    grade = forms.ChoiceField(label="Grade", choices=Exam.Grade.choices)
    file = forms.FileField(label="Excel file (.xlsx)")


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    form = StudentAdminForm
    change_list_template = "admin/exams/student/change_list.html"
    list_display = ["name", "email_address", "grade"]
    search_fields = ["name", "external_id", "user__email"]
    list_filter = ["grade"]
    actions = ["reset_passwords", "anonymize_accounts"]

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).filter(anonymized_at__isnull=True).select_related("user")

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not request.user.is_superuser:
            actions.pop("reset_passwords", None)
            actions.pop("anonymize_accounts", None)
        return actions

    @admin.action(description="Reset to the initial password and require a change")
    def reset_passwords(self, request, queryset):
        if not request.user.is_superuser:
            raise PermissionDenied
        count = 0
        with transaction.atomic():
            for student in queryset.filter(user__isnull=False).select_related("user"):
                student.user.set_password(settings.STUDENT_INITIAL_PASSWORD)
                student.user.save(update_fields=["password"])
                student.password_change_required = True
                student.save(update_fields=["password_change_required"])
                count += 1
        self.message_user(request, f"Password reset for {count} students. They must change it at sign in.")

    @admin.action(description="Remove access and anonymize history")
    def anonymize_accounts(self, request, queryset):
        if not request.user.is_superuser:
            raise PermissionDenied
        if request.POST.get("confirm_anonymize") != "yes":
            return render(request, "admin/exams/student/confirm_anonymize.html", {
                **self.admin_site.each_context(request), "title": "Deleting student accounts",
                "opts": self.model._meta, "count": queryset.count(),
                "selected_ids": request.POST.getlist(ACTION_CHECKBOX_NAME),
                "select_across": request.POST.get("select_across", "0"),
                "action_checkbox_name": ACTION_CHECKBOX_NAME,
            })
        count = 0
        with transaction.atomic():
            for student in queryset.select_related("user"):
                user = student.user if student.user_id else None
                if user and (user.is_staff or user.is_superuser):
                    raise PermissionDenied("A staff account cannot be deleted from the student list.")
                student.user = None
                student.name = "Deleted student"
                student.external_id = str(uuid.uuid4())
                student.anonymized_at = timezone.now()
                student.password_change_required = False
                student.save(update_fields=["user", "name", "external_id", "anonymized_at", "password_change_required"])
                if user:
                    user.delete()
                count += 1
        self.message_user(request, f"Accounts deleted: {count}. Attempt history was kept without names or email addresses.")

    @admin.display(description="Email")
    def email_address(self, obj):
        return obj.user.email if obj.user_id else "Add an email address in the student profile"

    def save_model(self, request, obj, form, change):
        email = form.cleaned_data["email"]
        if obj.user_id:
            user = obj.user
            if user.email != email or user.username != email:
                user.email = user.username = email
                user.save(update_fields=["email", "username"])
        else:
            obj.user = get_user_model().objects.create_user(username=email, email=email,
                                                            password=settings.STUDENT_INITIAL_PASSWORD)
        super().save_model(request, obj, form, change)

    def get_urls(self):
        return [path("import/", self.admin_site.admin_view(self.import_view), name="exams_student_import")] + super().get_urls()

    def import_view(self, request):
        if not self.has_add_permission(request):
            raise PermissionDenied
        form = StudentImportForm(request.POST or None, request.FILES or None)
        if request.method == "POST" and form.is_valid():
            try:
                rows = read_student_emails(form.cleaned_data["file"])
                created = skipped = 0
                with transaction.atomic():
                    for email, name in rows:
                        existing = get_user_model().objects.filter(Q(username__iexact=email) | Q(email__iexact=email)).first()
                        if existing:
                            if Student.objects.filter(user=existing).exists():
                                skipped += 1
                                continue
                            raise ValidationError(f"Email {email} is already used by another account.")
                        user = get_user_model().objects.create_user(username=email, email=email,
                                                                    password=settings.STUDENT_INITIAL_PASSWORD)
                        Student.objects.create(user=user, name=name, grade=int(form.cleaned_data["grade"]))
                        created += 1
            except ValidationError as exc:
                form.add_error("file", exc)
            else:
                self.message_user(request, f"Students created: {created}; already existed: {skipped}.")
                return HttpResponseRedirect(reverse("admin:exams_student_changelist"))
        context = {**self.admin_site.each_context(request), "title": "Import students from Excel", "form": form,
                   "opts": self.model._meta, "initial_password": settings.STUDENT_INITIAL_PASSWORD}
        return render(request, "admin/exams/student/import.html", context)


class InvitationForm(forms.ModelForm):
    class Meta:
        model = Invitation
        fields = ["exam", "student", "expires_at"]

    def clean(self):
        data = super().clean()
        exam, student = data.get("exam"), data.get("student")
        if exam and not exam.published:
            self.add_error("exam", "The exam has not been published yet.")
        if exam and student and exam.grade != student.grade:
            self.add_error("student", "The student grade does not match the exam.")
        if student and not student.user_id:
            self.add_error("student", "Add an email address to the student profile first.")
        if data.get("expires_at") and data["expires_at"] <= timezone.now():
            self.add_error("expires_at", "Choose a future date and time.")
        return data


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    form = InvitationForm
    list_display = ["student", "exam", "shared_code", "expires_at", "variant_status", "created_at", "attempt_status"]
    readonly_fields = ["created_by", "created_at", "shared_code", "variant_status", "generation_error", "attempt_status"]
    search_fields = ["student__name", "student__user__email", "student__external_id", "exam__title"]
    actions = ["reissue_code", "retry_generation"]

    def get_readonly_fields(self, request, obj=None):
        fields = list(self.readonly_fields)
        if obj:
            fields += ["exam", "student"]
        return fields

    def attempt_status(self, obj):
        return obj.attempt.get_status_display() if obj.pk and hasattr(obj, "attempt") else "Not started"
    attempt_status.short_description = "Attempt"

    def save_model(self, request, obj, form, change):
        if not change:
            code, obj.code_hash = new_code()
            obj.created_by = request.user
            super().save_model(request, obj, form, change)
            self.message_user(request, f"Code for {obj.student}: {code}. Save it now; it will not be shown again.")
        else:
            super().save_model(request, obj, form, change)

    @admin.action(description="Reissue codes for selected invitations")
    def reissue_code(self, request, queryset):
        for obj in queryset.filter(shared_code__isnull=True).select_related("student"):
            code, digest = new_code()
            obj.code_hash = digest
            obj.save(update_fields=["code_hash"])
            self.message_user(request, f"New code for {obj.student}: {code}. The old code no longer works.")

    @admin.action(description="Retry failed question set generation")
    def retry_generation(self, request, queryset):
        count = queryset.filter(variant_status=Invitation.VariantStatus.ERROR, attempt__isnull=True).update(
            variant_status=Invitation.VariantStatus.PENDING, generation_error="", generation_started_at=None)
        self.message_user(request, f"Queued for generation retry: {count}.")


class SharedCodeForm(forms.ModelForm):
    class Meta:
        model = SharedCode
        fields = ["expires_at", "is_active"]

    def clean_expires_at(self):
        expires_at = self.cleaned_data["expires_at"]
        if expires_at <= timezone.now() and (not self.instance.pk or "expires_at" in self.changed_data):
            raise ValidationError("Choose a future date and time.")
        return expires_at


@admin.register(SharedCode)
class SharedCodeAdmin(admin.ModelAdmin):
    form = SharedCodeForm
    exclude = ["code_hash"]
    list_display = ["id", "expires_at", "is_active", "redeemed_count", "created_at"]
    readonly_fields = ["created_by", "created_at", "redeemed_count"]
    actions = ["reissue_code"]

    def get_readonly_fields(self, request, obj=None):
        fields = list(self.readonly_fields)
        if obj and obj.invitations.exists():
            fields.append("expires_at")
        return fields

    @admin.display(description="Exam chosen")
    def redeemed_count(self, obj):
        return obj.invitations.count() if obj.pk else 0

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        if not change:
            code, obj.code_hash = new_code()
            obj.created_by = request.user
            super().save_model(request, obj, form, change)
            self.message_user(request, f"Shared code: {code}. Save it now; it will not be shown again.")
        else:
            super().save_model(request, obj, form, change)

    @admin.action(description="Reissue selected shared codes")
    def reissue_code(self, request, queryset):
        for obj in queryset:
            code, obj.code_hash = new_code()
            obj.save(update_fields=["code_hash"])
            self.message_user(request, f"New shared code #{obj.pk}: {code}. The old one no longer works.")


class AttemptVisibilityEventInline(admin.TabularInline):
    model = AttemptVisibilityEvent
    extra = 0
    can_delete = False
    fields = ["left_at", "returned_at", "duration"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="Duration")
    def duration(self, obj):
        return f"{int((obj.returned_at - obj.left_at).total_seconds())} s" if obj.returned_at else "No return signal"


@admin.register(Attempt)
class AttemptAdmin(admin.ModelAdmin):
    change_list_template = "admin/exams/attempt/change_list.html"
    change_form_template = "admin/exams/attempt/change_form.html"
    list_display = ["invitation", "status", "grading_progress", "score", "visibility_count", "started_at", "submitted_at", "graded_at"]
    list_filter = ["status", "invitation__exam"]
    inlines = [AttemptVisibilityEventInline]
    search_fields = ["invitation__student__name", "invitation__student__user__email",
                     "invitation__student__external_id", "invitation__exam__title"]
    actions = ["queue_regrade"]
    fields = ["invitation", "status", "score", "started_at", "deadline_at", "submitted_at", "graded_at",
              "grading_started_at", "error_message"]
    readonly_fields = ["invitation", "status", "score", "started_at", "submitted_at", "graded_at",
                       "grading_started_at", "error_message"]

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        if obj:
            questions = Question.objects.in_bulk(obj.question_ids)
            items = []
            for number, question_id in enumerate(obj.question_ids, 1):
                question = questions.get(question_id)
                answer = obj.answers.get(str(question_id), "")
                grade = obj.grades.get(str(question_id))
                rows = []
                answer_text = ""

                def option(index):
                    if isinstance(index, str) and index.isascii() and index.isdecimal():
                        position = int(index)
                        if 0 <= position < len(question.options):
                            return question.options[position]
                    return ""

                if not question:
                    answer_text = ", ".join(str(part) for part in answer) if isinstance(answer, list) else str(answer)
                elif question.kind == Question.Kind.MCQ:
                    answer_text = option(answer)
                elif question.kind == Question.Kind.OPEN:
                    answer_text = (format_trace_answer(answer, question) if is_trace_question(question)
                                   else format_parts_answer(answer, question) if is_parts_question(question)
                                   else answer)
                elif question.kind == Question.Kind.CLOZE:
                    values = answer if isinstance(answer, list) else []
                    count = len(question.interaction.get("answers", []))
                    rows = [(f"Пропуск {index + 1}", values[index] if index < len(values) else "")
                            for index in range(count)]
                elif question.kind == Question.Kind.MATCHING:
                    values = answer if isinstance(answer, list) else []
                    rows = [(left, option(values[index]) if index < len(values) else "")
                            for index, left in enumerate(question.interaction.get("left", []))]
                elif question.kind == Question.Kind.MULTISELECT:
                    values = answer if isinstance(answer, list) else []
                    rows = [("Выбранные варианты", ", ".join(filter(None, (option(value) for value in values))))]
                elif question.kind == Question.Kind.ORDERING:
                    values = answer if isinstance(answer, list) else []
                    rows = [(f"Позиция {index + 1}", option(values[index]) if index < len(values) else "")
                            for index in range(len(question.options))]

                criteria = []
                if question and grade:
                    scores = grade.get("criteria", [])
                    rubric = grade.get("rubric_snapshot", question.rubric)
                    criteria = [(row["criterion"], scores[index] if index < len(scores) else None, row["points"])
                                for index, row in enumerate(rubric)]
                items.append({"number": number, "question_id": question_id, "question": question,
                              "answer_text": answer_text, "answer_rows": rows, "grade": grade,
                              "criteria": criteria})
            context["attempt_items"] = items
        return super().render_change_form(request, context, add, change, form_url, obj)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Page exits")
    def visibility_count(self, obj):
        return obj.visibility_events.count()

    @admin.display(description="Questions graded")
    def grading_progress(self, obj):
        return f"{len(obj.grades)}/{len(obj.question_ids)}"

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not request.user.is_superuser:
            actions.pop("queue_regrade", None)
        return actions

    @admin.action(description="Перепроверить работу")
    def queue_regrade(self, request, queryset):
        if not request.user.is_superuser:
            raise PermissionDenied("Only a superuser can request a full regrade.")
        queued = 0
        skipped = 0
        for attempt_id in queryset.values_list("pk", flat=True).iterator():
            if enqueue_regrade(attempt_id, request.user):
                queued += 1
            else:
                skipped += 1
        self.message_user(request, f"Поставлено на перепроверку: {queued}. Пропущено: {skipped}. Прежние баллы видны до завершения проверки.")


@admin.register(RegradeJob)
class RegradeJobAdmin(admin.ModelAdmin):
    list_display = ["id", "attempt", "status", "original_score", "candidate_score", "created_at", "finished_at"]
    list_filter = ["status", "attempt__invitation__exam"]
    readonly_fields = ["attempt", "requested_by", "status", "original_score", "original_status", "original_grades",
                       "candidate_grades", "error_message", "created_at", "started_at", "finished_at"]

    @admin.display(description="Prepared score")
    def candidate_score(self, obj):
        return sum(grade.get("score", 0) for grade in obj.candidate_grades.values()) if obj.candidate_grades else None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False

    def has_module_permission(self, request):
        return request.user.is_superuser


class GradeAppealReviewForm(forms.ModelForm):
    decision = forms.ChoiceField(label="Teacher decision", choices=[
        (GradeAppeal.Status.ACCEPTED, "Change score"),
        (GradeAppeal.Status.REJECTED, "Keep score"),
    ])
    criterion_scores = forms.CharField(
        label="Points by criterion", required=False,
        help_text="When changing the score, enter points for each criterion in order, separated by commas, for example: 1, 0, 2.")

    class Meta:
        model = GradeAppeal
        fields = ["teacher_note"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            current_grade = self.instance.attempt.grades.get(
                str(self.instance.question_id), self.instance.original_grade)
            self.fields["criterion_scores"].initial = ", ".join(
                str(value) for value in current_grade.get("criteria", []))

    def clean(self):
        data = super().clean()
        if not (data.get("teacher_note") or "").strip():
            self.add_error("teacher_note", "Explain your decision to the student.")
        if data.get("decision") == GradeAppeal.Status.ACCEPTED:
            try:
                scores = [int(value.strip()) for value in data.get("criterion_scores", "").split(",")]
            except ValueError:
                scores = []
            rubric = self.instance.question.rubric
            if len(scores) != len(rubric) or any(
                score < 0 or score > criterion["points"] for score, criterion in zip(scores, rubric)
            ):
                self.add_error("criterion_scores", "Enter one whole-number score within the limit for each criterion.")
            elif self.instance.question.curriculum_id:
                question = self.instance.question
                try:
                    awarded = score_marking_model(
                        question.interaction.get("marking_model"), rubric, question.points, scores,
                    )
                except ValueError as exc:
                    self.add_error("criterion_scores", str(exc))
                else:
                    if awarded != scores:
                        self.add_error("criterion_scores", "The marks do not satisfy the authored caps or prerequisites.")
                    else:
                        data["parsed_scores"] = awarded
            else:
                data["parsed_scores"] = scores
        return data


@admin.register(GradeAppeal)
class GradeAppealAdmin(admin.ModelAdmin):
    form = GradeAppealReviewForm
    list_display = ["id", "attempt", "question", "status", "created_at", "reviewed_at"]
    list_filter = ["status", "attempt__invitation__exam"]
    search_fields = ["attempt__invitation__student__name", "attempt__invitation__student__user__email",
                     "attempt__invitation__exam__title", "question__stem"]
    readonly_fields = ["attempt", "question_text", "student_answer", "student_reason", "student_note", "original_grade", "current_grade",
                       "rubric_details", "status", "reviewed_by", "created_at", "reviewed_at"]

    def get_fields(self, request, obj=None):
        fields = ["attempt", "question_text", "student_answer", "student_reason", "student_note", "original_grade", "current_grade",
                  "rubric_details", "status"]
        if obj and obj.status == GradeAppeal.Status.PENDING:
            fields += ["decision", "criterion_scores", "teacher_note"]
        elif obj:
            fields += ["corrected_grade", "teacher_note"]
        return fields + ["reviewed_by", "created_at", "reviewed_at"]

    def get_readonly_fields(self, request, obj=None):
        fields = list(self.readonly_fields)
        if obj and obj.status != GradeAppeal.Status.PENDING:
            fields += ["corrected_grade", "teacher_note"]
        return fields

    @admin.display(description="Question text")
    def question_text(self, obj):
        return obj.question.stem

    @admin.display(description="Student answer")
    def student_answer(self, obj):
        value = obj.attempt.answers.get(str(obj.question_id), "")
        if isinstance(value, dict) and (is_trace_question(obj.question) or is_parts_question(obj.question)):
            formatted = (format_trace_answer(value, obj.question) if is_trace_question(obj.question)
                         else format_parts_answer(value, obj.question))
            return format_html('<pre style="white-space:pre-wrap">{}</pre>', formatted)
        if obj.question.kind == Question.Kind.MCQ and isinstance(value, str) and value.isdecimal() and int(value) < len(obj.question.options):
            return obj.question.options[int(value)]
        def chosen(index):
            if isinstance(index, int) or (isinstance(index, str) and index.isdecimal()):
                number = int(index)
                if 0 <= number < len(obj.question.options):
                    return obj.question.options[number]
            return "—"
        if obj.question.kind == Question.Kind.CLOZE and isinstance(value, list):
            return format_html_join("", "<div>Blank {}: {}</div>",
                                    ((index, item or "—") for index, item in enumerate(value, 1)))
        if obj.question.kind == Question.Kind.MATCHING and isinstance(value, list):
            return format_html_join("", "<div>{} → {}</div>",
                                    ((left, chosen(index)) for left, index in zip(
                                        obj.question.interaction.get("left", []), value)))
        if obj.question.kind == Question.Kind.MULTISELECT and isinstance(value, list):
            return format_html_join("", "<div>{}</div>", ((chosen(index),) for index in value))
        if obj.question.kind == Question.Kind.ORDERING and isinstance(value, list):
            return format_html_join("", "<div>{}. {}</div>",
                                    ((position, chosen(index)) for position, index in enumerate(value, 1)))
        return value or "No answer given"

    @admin.display(description="Current grade")
    def current_grade(self, obj):
        return obj.attempt.grades.get(str(obj.question_id)) or "Not graded"

    @admin.display(description="Criteria")
    def rubric_details(self, obj):
        grade = obj.attempt.grades.get(str(obj.question_id), {})
        rubric = grade.get("rubric_snapshot", obj.question.rubric)
        return format_html_join("", "<div>{} — up to {} points</div>",
                                ((row["criterion"], row["points"]) for row in rubric))

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (obj is None or obj.status == GradeAppeal.Status.PENDING)

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        with transaction.atomic():
            attempt = Attempt.objects.select_for_update().get(pk=obj.attempt_id)
            appeal = GradeAppeal.objects.select_for_update().get(pk=obj.pk)
            if appeal.status != GradeAppeal.Status.PENDING or attempt.status != Attempt.Status.DONE:
                raise PermissionDenied("This appeal has already been reviewed or the attempt has not been graded.")
            obj.student_note = appeal.student_note
            obj.status = form.cleaned_data["decision"]
            obj.reviewed_by = request.user
            obj.reviewed_at = timezone.now()
            if obj.status == GradeAppeal.Status.ACCEPTED:
                scores = form.cleaned_data["parsed_scores"]
                previous = attempt.grades[str(obj.question_id)]["score"]
                corrected = {"score": sum(scores), "criteria": scores,
                             "explanation": form.cleaned_data["teacher_note"].strip()}
                grades = dict(attempt.grades)
                grades[str(obj.question_id)] = corrected
                attempt.grades = grades
                attempt.score += corrected["score"] - previous
                attempt.save(update_fields=["grades", "score"])
                obj.corrected_grade = corrected
            super().save_model(request, obj, form, change)


admin.site.site_header = "Tapsyrma administration"
