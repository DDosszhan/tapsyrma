from pathlib import PurePosixPath

from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.core.exceptions import PermissionDenied
from django.core.files.storage import default_storage
from django.db import connection
from django.http import FileResponse, Http404, JsonResponse
from django.urls import include, path
from django.views.generic import RedirectView
from exams import views as exam_views
from exams.accounts import StudentLoginView, StudentPasswordChangeView
from courses import views as course_views
from courses import review_views
from .reports.views import report_question


def healthz(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok"})


def private_media(request, path):
    if not request.user.is_superuser:
        raise PermissionDenied
    parts = PurePosixPath(path).parts
    if len(parts) < 2 or parts[0] not in {"syllabi", "exam_question_images"} or ".." in parts:
        raise Http404
    try:
        stored_file = default_storage.open(path, "rb")
    except (FileNotFoundError, ValueError):
        raise Http404 from None
    return FileResponse(stored_file, as_attachment=True, filename=parts[-1])


urlpatterns = [
    path("", exam_views.enter, name="enter"),
    path("questions/<str:source>/<int:question_id>/report/", report_question, name="report_question"),
    path("courses/", course_views.course_list, name="course_list"),
    path("courses/processor/", include("courses.processor.urls")),
    path("courses/review/", review_views.course_review, name="course_review"),
    path("courses/review/<str:token>/", review_views.review_question, name="course_review_question"),
    path("courses/simulations/", review_views.simulation_library, name="course_simulations"),
    path("courses/diagrams/<int:lesson_id>/<slug:asset>.svg", course_views.lesson_diagram,
         name="course_lesson_diagram"),
    path("courses/<int:course_id>/", course_views.course_detail, name="course_detail"),
    path("courses/<int:course_id>/sections/<int:section_id>/", course_views.section_detail, name="section_detail"),
    path("courses/<int:course_id>/sections/<int:section_id>/assessment/",
         exam_views.chapter_assessment, name="chapter_assessment"),
    path("courses/<int:course_id>/sections/<int:section_id>/lessons/<int:lesson_id>/",
         course_views.section_detail, name="lesson_detail"),
    path("courses/<int:course_id>/sections/<int:section_id>/lessons/<int:lesson_id>/practice/",
         course_views.lesson_practice, name="lesson_practice"),
    path("courses/<int:course_id>/sections/<int:section_id>/lessons/<int:lesson_id>/complete/",
         course_views.complete_theory_unit, name="complete_theory_unit"),
    path("courses/<int:course_id>/sections/<int:section_id>/lessons/<int:lesson_id>/questions/<int:question_id>/answer/",
         course_views.submit_lesson_answer, name="lesson_answer"),
    path("courses/<int:course_id>/sections/<int:section_id>/lessons/<int:lesson_id>/questions/<int:question_id>/answers/<int:answer_id>/explain/",
         course_views.request_lesson_explanation, name="lesson_explain"),
    path("choose/", exam_views.choose_exam, name="choose_exam"),
    path("exam/", exam_views.session, name="exam_session"),
    path("exam/<int:attempt_id>/", exam_views.exam_attempt, name="exam_attempt"),
    path("exam/<int:attempt_id>/resume/", exam_views.resume, name="exam_resume"),
    path("exam/preview/<int:exam_id>/", exam_views.preview, name="exam_preview"),
    path("exam/questions/<int:question_id>/image/", exam_views.question_image, name="exam_question_image"),
    path("exam/save/", exam_views.save, name="exam_save"),
    path("exam/visibility/", exam_views.visibility, name="exam_visibility"),
    path("exam/submit/", exam_views.submit, name="exam_submit"),
    path("exam/result/", exam_views.result, name="exam_result"),
    path("exam/result/<int:attempt_id>/", exam_views.result, name="exam_result_history"),
    path("exam/result/<int:attempt_id>/appeal/<int:question_id>/", exam_views.appeal, name="exam_appeal"),
    path("history/", exam_views.history, name="history"),
    path("dashboard/", RedirectView.as_view(pattern_name="enter"), name="home"),
    path("login/", StudentLoginView.as_view(), name="login"),
    path("password/change/", StudentPasswordChangeView.as_view(), name="password_change"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("admin/private-media/<path:path>", admin.site.admin_view(private_media)),
    path("admin/", admin.site.urls),
    path("healthz/", healthz, name="healthz"),
]
