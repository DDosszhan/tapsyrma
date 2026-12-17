"""Exact resource allowlists. Only signed lab code runs, in an isolated opaque origin."""
import base64
from io import BytesIO
import re
import secrets
from zipfile import ZipFile

from django.http import Http404, HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.clickjacking import xframe_options_sameorigin

from .access import active_work, learner_chapter, needs_mastery_start, require_entry, sitting, teacher_chapter
from .work import expire


LAB_NAMES = ("CPU data flow", "Fetch–decode–execute", "Interrupt handling", "Two-pass assembler",
             "Assembly execution lab", "Addressing visualiser", "Fixed-width shifts", "Device control lab")


def links(chapter, unit, preview):
    def url(path):
        return reverse("processor_asset", args=[chapter.pk, "preview" if preview else "work",
                                               unit["position"], unit["form"] or "main", path])

    labs = []
    if unit["meta"]["type"] in ("learn", "practice"):
        for lab in unit["meta"]["simulation_ids"]:
            labs.append(dict(code=lab, title=LAB_NAMES[int(lab[-2:]) - 1],
                             url=url(f"simulations/{lab}/index.html"),
                             fallback_url=url(f"simulations/{lab}/fallback.html")))
    return url, labs


def _uri(raw, media_type):
    return f"data:{media_type};base64," + base64.b64encode(raw).decode("ascii")


def _lab_layout(page):
    """Adapt revision 10's signed, flat tables without touching the lab scripts.

    The simulations replace their tbody on every step. Derive CSS column labels
    from the original heading row so they also work for new rows and offline sheets.
    """
    tables = []

    def annotate(match):
        header = match["header"]
        labels = re.findall(r"<th\b[^>]*>([^<]*)</th>", header)
        if len(labels) < 3:
            return match.group()
        # These are plain headings in the pinned package. Never interpolate arbitrary CSS.
        if not all(re.fullmatch(r"[\w /?()\[\]-]+", label) for label in labels):
            return match.group()
        name = f"lab-table-{len(tables)}"
        # Bus snapshots and execution traces can exceed a landscape phone too.
        width = 300 if len(labels) == 3 else 720
        if len(labels) >= 8:
            width = 900
        tables.append({"name": name, "labels": labels, "width": width})
        if "<thead>" not in header:  # SIM06's static worksheet has a bare heading row.
            header = header.replace("<tr>", "<thead><tr>") + "</thead>"
        return f'<table class="{name}">' + header

    page = re.sub(r"<table>(?P<header>\s*(?:<caption>[^<]*</caption>)?\s*(?:<thead>)?\s*<tr>.*?</tr>)",
                  annotate, page, flags=re.DOTALL)
    before, end, after = page.rpartition("</style>")
    if not end:
        raise Http404
    return before + render_to_string("courses/processor/lab_layout.css", {"tables": tables}) + end + after


def _lab(archive, path):
    folder = path.rsplit("/", 1)[0] + "/"

    def get(name):
        return archive.read(folder + name)

    # No module fetches with the user's cookies. The sandbox has no same-origin capability.
    page = archive.read(path).decode("utf-8")
    if path == "simulations/SIM06/index.html":
        # An owned button with id="reset" masks the native form.reset() used by the module.
        page = re.sub(r'(<button id="reset"[^>]*>Reset</button>)\s*</form>', r'</form>\1', page)
    if folder + "style.css" in archive.namelist():
        css = get("style.css").decode("utf-8")
        page = re.sub(r'<link [^>]*href="style.css"[^>]*>', lambda _: "<style>" + css + "</style>", page)
    page = _lab_layout(page)
    for image in ("pointer-path.svg", "target-line.svg"):
        if image in page:
            page = page.replace(image, _uri(get(image), "image/svg+xml"))
    nonce = secrets.token_hex(20)
    if path.endswith("/index.html"):
        app = get("app.mjs").decode("utf-8").replace("./model.mjs", _uri(get("model.mjs"), "text/javascript"))
        page, n = re.subn(r'<script[^>]*src="app.mjs"[^>]*></script>',
                          lambda _: f'<script type="module" nonce="{nonce}">{app}</script>', page)
        if n != 1:
            raise Http404
    response = HttpResponse(page)
    response["Content-Security-Policy"] = (
        f"default-src 'none'; sandbox allow-scripts allow-forms; script-src 'nonce-{nonce}' data:; "
        "style-src 'unsafe-inline'; img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'self'"
    )
    response["Referrer-Policy"] = "no-referrer"
    return response


@xframe_options_sameorigin
def asset(request, chapter_id, mode, position, form, path):
    form = "" if form == "main" else form
    if not 1 <= position <= 39 or (form not in ("A", "B") if position == 39 else form != ""):
        raise Http404
    if mode == "preview":
        chapter = teacher_chapter(request.user, chapter_id)
    elif mode == "work":
        chapter, student = learner_chapter(request.user, chapter_id)
        require_entry(chapter, student, position)
        if position == 39:
            expire(chapter, student)
            if sitting(chapter, student, form) not in ("running", "released"):
                raise Http404
        else:
            current = active_work(chapter, student)
            if current not in (None, position) or needs_mastery_start(chapter, student, position, current):
                raise Http404
    else:
        raise Http404
    unit = chapter.unit(position, form)
    images = {img["file"] for img in unit["meta"]["images"]}
    lab_files = {f"simulations/{lab}/{file}" for lab in unit["meta"]["simulation_ids"]
                 for file in ("index.html", "fallback.html")} if unit["meta"]["type"] in ("learn", "practice") else set()
    with ZipFile(BytesIO(chapter.archive.content)) as archive:
        if path in lab_files:
            return _lab(archive, path)
        folder = unit["path"] + "/"
        if path in images:
            response = HttpResponse(archive.read(folder + path), content_type="image/svg+xml")
            response["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
            return response
        if path == "paper.pdf" and position in (38, 39):
            file = ("units/38/Unit-38-Student-Paper.pdf" if position == 38
                    else chapter.payload["assessment"]["forms"][form]["paper"])
            return HttpResponse(archive.read(file), content_type="application/pdf")
        if path == "paper.md" and position in (13, 28, 37):
            return HttpResponse(archive.read(folder + "student-paper.md"), content_type="text/plain; charset=utf-8")
        if path == "trace-sheet.csv" and position in (38, 39):
            response = HttpResponse(archive.read(folder + path), content_type="text/csv; charset=utf-8")
            response["Content-Disposition"] = 'attachment; filename="trace-sheet.csv"'
            return response
    raise Http404
