"""Reading layout, in-lesson landmarks and adjacent units for System Software."""

import re

from django.urls import reverse

from .chapter_media import COMPONENT_DIGESTS
from .models import PortableChapterSource


CHAPTER_UNITS = frozenset(f"9618-5-u{position:02}" for position in range(1, 20))
NOTE_HEADINGS = {
    "learning objective": "objectives",
    "learning objectives": "objectives",
    "common misconceptions": "mistakes",
    "common mistakes": "mistakes",
    "common mistakes and exam focus": "mistakes",
    "worked example": "example",
    "choosing tools": "example",
    "exam focus": "focus",
    "summary": "summary",
    "original cambridge practice (optional)": "optional",
    "optional original cambridge practice": "optional",
}


def _reading_blocks(blocks, title):
    """Recognize the handoff's headings without changing the imported Markdown."""
    result = []
    note = None
    for block in blocks:
        kind = block["type"]
        text = block.get("text", "")
        if kind == "heading":
            # The versioned H1 is already shown in the unit header.
            if block.get("level") == 1 and text == f"{title} — V2":
                continue
            variant = NOTE_HEADINGS.get(text.partition(":")[0].strip().casefold())
            if variant:
                note = {"type": "reading_note", "variant": variant, "title": text,
                        "level": block.get("level"), "body": []}
                result.append(note)
                continue
        if note and kind in ("paragraph", "list", "code", "table"):
            note["body"].append(block)
            continue
        note = None
        if kind == "paragraph":
            label, _, description = text.partition(": ")
            if label in ("Worked example", "Example") and description:
                result.append({
                    "type": "reading_note", "variant": "example", "title": label,
                    "body": [{**block, "text": description}],
                })
                continue
            scenario = re.fullmatch(r"\*\*Scenario ([A-Z]):\*\* (.+)", text, re.DOTALL)
            if scenario:
                result.append({"type": "scenario", "letter": scenario[1], "text": scenario[2]})
                continue
        result.append(block)
    return result


def _outline(blocks):
    """Address the rendered headings, including repeated headings and question groups."""
    outline = []
    first_group = True
    for index, block in enumerate(blocks, 1):
        title = None
        if block["type"] == "heading" and block.get("level") == 2:
            title = block["text"]
        elif block["type"] == "reading_note" and block.get("level") == 2 and block["variant"] != "optional":
            title = block["title"]
        elif block["type"] in ("question_group", "quick_check") and block.get("questions"):
            block["show_progress"] = first_group
            first_group = False
            if not block.get("hide_title"):
                title = block.get("title") or ("Quick check" if block["type"] == "quick_check" else "Practice")
        if title:
            block["anchor"] = f"unit-section-{index}"
            instruction = title.lower() in {"quick check", "quick checks"} and block["type"] == "heading"
            outline.append({"title": "Check instructions" if instruction else title, "anchor": block["anchor"]})
            if instruction and index < len(blocks) and blocks[index]["type"] == "paragraph":
                blocks[index]["jump_to_checks"] = True
    return outline if len(outline) > 1 else []


def unit_design(lesson, questions):
    if lesson.unit_id in CHAPTER_UNITS:
        return {"count": len(questions), "points": sum(question.points for question in questions)}
    return None


def lesson_layout(lesson, questions, blocks, remaining):
    design = unit_design(lesson, questions)
    context = {"unit_design": design, "display_blocks": blocks, "remaining_questions": remaining}
    for index, block in enumerate(blocks):
        if (block.get("type") != "simulation" or not isinstance(block.get("name"), str)
                or block["name"] not in COMPONENT_DIGESTS):
            continue
        context["has_chapter_labs"] = True
        # Keep the authorised image in the document until the lab has mounted.
        previous = blocks[index - 1] if index else {}
        params = block.get("params")
        if (isinstance(params, dict) and previous.get("diagram_url")
                and str(params.get("fallback", "")).endswith(f"/{previous.get('asset')}.svg")):
            block["fallback"] = {"url": previous["diagram_url"], "alt": previous["diagram_alt"]}
    if design:
        reading = _reading_blocks(blocks, lesson.title)
        context["display_blocks"] = reading
        context["outline"] = _outline(reading)
        debugger = next((block for block in reading if block.get("name") == "ide_debugger"), None)
        example = next((block for block in reading if block.get("variant") == "example" and block.get("anchor")), None)
        if debugger and example:
            debugger["example_anchor"] = example["anchor"]
            example["return_to_debugger"] = True
        context["progress_in_remaining"] = not any(block.get("show_progress") for block in reading)
        if any(block.get("variant") == "optional" for block in reading):
            source = PortableChapterSource.objects.filter(section_id=lesson.section_id).first()
            if source:
                context["approved_papers"] = source.student_papers(lesson.unit_id)
    return context


def chapter_navigation(section, lessons, current=None, *, preview=False):
    """Use only units already authorized by the caller for this learner or reviewer."""
    if not any(lesson.unit_id in CHAPTER_UNITS for lesson in lessons):
        return {}
    for lesson in lessons:
        if preview:
            lesson.unit_url = reverse("admin:courses_lesson_preview", args=[lesson.pk])
        else:
            lesson.unit_url = reverse("lesson_detail", args=[section.course_id, section.pk, lesson.pk])
    context = {"chapter_design": True}
    if current:
        index = lessons.index(current)
        if index:
            context["previous_unit"] = lessons[index - 1]
        if index + 1 < len(lessons):
            context["next_unit"] = lessons[index + 1]
    return context
