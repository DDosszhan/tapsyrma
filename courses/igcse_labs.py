"""Resolve only the four reviewed, locally implemented IGCSE simulations."""

from dataclasses import dataclass

from django.urls import reverse

from .models import Lesson


@dataclass(frozen=True)
class Lab:
    code: str
    title: str
    module: str


UNITS = {
    "L03": Lab("SIM01", "Boot sequence", "system-labs"),
    "L04": Lab("SIM02", "Interrupt priority and ISR", "system-labs"),
    "L06": Lab("SIM03", "Compiler vs interpreter", "translator"),
    "L07": Lab("SIM04", "IDE features playground", "ide"),
}


def published_labs(student):
    """Use the same visibility as the source unit, including its course and grade."""
    if student.grade != 9:
        return []
    lessons = Lesson.objects.filter(
        section__course__grade=student.grade, section__course__published=True,
        section__published=True, section__parent__isnull=True,
        section__portable_source__metadata__manifest__id="IG0478-C04",
        lesson_type=Lesson.Type.THEORY, unit_id__in=UNITS,
    ).values("id", "section_id", "section__course_id", "unit_id", "content_blocks")
    items = {}
    for lesson in lessons:
        unit = lesson["unit_id"]
        lab = UNITS[unit]
        if any(isinstance(block, dict) and block.get("simulation_id") == lab.code
               for block in lesson["content_blocks"]):
            url = reverse("lesson_detail", args=(lesson["section__course_id"], lesson["section_id"], lesson["id"]))
            items[unit] = {"lab": lab, "lesson_url": f"{url}#lab-{lab.code}", "unit": unit}
    return [items[unit] for unit in UNITS if unit in items]
