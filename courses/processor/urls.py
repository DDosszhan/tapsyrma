from django.contrib.auth.decorators import login_required
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import assets, views, teacher


def route(suffix, view, name, *, post=False, **kwargs):
    checked = (require_POST if post else require_GET)(view)
    return path("<int:chapter_id>/" + suffix, never_cache(login_required(checked)), kwargs, name="processor_" + name)


urlpatterns = [
    route("", views.overview, "overview"),
    route("unit/<int:position>/", views.unit_view, "unit"),
    route("unit/<int:position>/<str:form>/", views.unit_view, "form"),
    route("preview/<int:position>/", views.unit_view, "preview", preview=True),
    route("preview/<int:position>/<str:form>/", views.unit_view, "preview_form", preview=True),
    route("asset/<str:mode>/<int:position>/<str:form>/<path:path>", assets.asset, "asset"),
    route("start/<str:form>/", views.begin, "start", post=True),
    route("start-mastery/<int:position>/", views.begin_mastery, "start_mastery", post=True),
    route("work/<int:position>/<str:form>/<str:task>/", views.save, "save", post=True),
    route("status/<int:attempt_id>/", views.status, "status"),
    route("appeal/<int:attempt_id>/", views.appeal, "appeal", post=True),
    route("progress/", views.study, "analytics", report="analytics"),
    route("revision/", views.study, "revision", report="revision"),
    route("extra/<slug:extra_id>/", views.extra, "extra", post=True),
    route("teacher/", teacher.dashboard, "teacher"),
    route("teacher/insights/", teacher.insights, "insights"),
    route("teacher/window/<int:student_id>/", teacher.assignment, "assignment", post=True),
    route("teacher/window/<int:student_id>/finish/<int:draft_id>/", teacher.close_draft, "close_draft", post=True),
    route("teacher/review/<int:attempt_id>/", teacher.review, "review"),
    route("teacher/review/<int:attempt_id>/decide/", teacher.decide, "decide", post=True),
    route("teacher/export/<int:student_id>/", teacher.export, "export"),
    route("teacher/resource/<str:filename>", teacher.resource, "resource"),
]
