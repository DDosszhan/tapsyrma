"""Reading layout, in-lesson landmarks and navigation for portable chapters."""

import re

from django.urls import reverse

from .chapter_media import COMPONENT_DIGESTS
from .igcse_labs import UNITS as IGCSE_LABS
from .models import PortableChapterSource


CODED_UNITS = frozenset(
    f"{kind}{number:02}" for kind, count in (("L", 7), ("P", 7), ("M", 3)) for number in range(1, count + 1)
)
CHAPTER_UNITS = CODED_UNITS | frozenset(f"9618-5-u{position:02}" for position in range(1, 20))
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
NUMBERED_NOTES = {
    **NOTE_HEADINGS,
    "common misconceptions and exam focus": "mistakes",
    "worked exam examples": "example",
    "worked exam-style example (original)": "example",
    "worked exam-style examples": "example",
    "cambridge exam focus": "focus",
    "cambridge examination focus": "focus",
    "summary and key terminology": "summary",
}


def _reading_blocks(blocks, title, *, coded=False, lab=None):
    """Recognize the handoff's headings without changing the imported Markdown."""
    result = []
    note = None
    diagrams = {}
    for block in blocks:
        kind = block["type"]
        # A lab is a rendering decision, never an importable script or asset path.
        if kind == "igcse_lab":
            continue
        text = block.get("text", "")
        if coded and kind == "diagram" and block.get("asset") and block.get("diagram_url"):
            diagrams[block["asset"]] = block
        if coded and kind == "paragraph" and block.get("simulation_id"):
            # The static diagrams are also the fallback if the interactive module cannot load.
            targets = []
            for asset in block.get("fallback_assets", []):
                if isinstance(asset, str) and asset in diagrams:
                    diagram = diagrams[asset]
                    diagram["anchor"] = f"diagram-{asset}"
                    targets.append({"anchor": diagram["anchor"], "label": diagram["diagram_alt"]})
            block["diagram_links"] = targets
            if lab and block["simulation_id"] == lab.code and targets:
                block["lab"] = lab
                block["type"] = kind = "igcse_lab"
                # A dedicated simulation heading belongs on the card and in the outline once.
                if result and result[-1]["type"] == "heading" and lab.code in result[-1]["text"]:
                    heading = result.pop()["text"]
                    block["lab_heading"] = heading.replace(lab.code, "").strip(" —")
        if kind == "heading":
            # The versioned H1 is already shown in the unit header.
            if block.get("level") == 1 and text == f"{title} — V2":
                continue
            label = text.partition(":")[0].strip().casefold()
            variant = NUMBERED_NOTES.get(re.sub(r"^\d+\.\s+", "", label)) if coded else NOTE_HEADINGS.get(label)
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
        if block["type"] == "igcse_lab":
            outline.append({"title": block.get("lab_heading") or block["lab"].title,
                            "anchor": f"lab-{block['lab'].code}"})
        elif block["type"] == "heading" and block.get("level") == 2:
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
        return {"count": len(questions), "points": sum(question.points for question in questions),
                "coded": lesson.unit_id in CODED_UNITS, "heading": lesson.title}
    return None


def lesson_layout(lesson, questions, blocks, remaining):
    design = unit_design(lesson, questions)
    context = {"unit_design": design, "display_blocks": blocks, "remaining_questions": remaining}
    lab = IGCSE_LABS.get(lesson.unit_id)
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
        # Some handoffs add a useful subtitle or acronym only in the Markdown H1.
        if (design["coded"] and blocks and blocks[0].get("type") == "heading"
                and blocks[0].get("level") == 1 and blocks[0].get("text")):
            design["heading"] = blocks[0]["text"]
            blocks = blocks[1:]
        reading = _reading_blocks(blocks, lesson.title, coded=design["coded"], lab=lab)
        if any(block["type"] == "igcse_lab" for block in reading):
            context["igcse_lab_modules"] = [lab.module]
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
    context = {"chapter_design": True, "coded_units": any(lesson.unit_id in CODED_UNITS for lesson in lessons)}
    if current:
        index = lessons.index(current)
        if index:
            context["previous_unit"] = lessons[index - 1]
        if index + 1 < len(lessons):
            context["next_unit"] = lessons[index + 1]
    return context
