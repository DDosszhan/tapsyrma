"""Student-safe summaries of the current revision's prepared exercise answers."""

from django import template

from courses.mastery import GRADED_STATUSES
from courses.models import LessonAnswer


register = template.Library()
STATUS_LABELS = {
    "unanswered": "Not answered",
    "submitted": "Submitted",
    "correct": "Full marks",
    "incorrect": "Needs revision",
    "pending": "Being graded",
    "review": "With your teacher",
    "error": "Grading failed",
}


@register.simple_tag
def question_overview(questions, preview=False):
    """Use the same snapshot as the answer cards, including the first-pass lock."""
    links = []
    first = {}
    earned = 0
    graded = 0
    unanswered = 0
    held = not preview and any(question.hold_feedback for question in questions)
    for question in questions:
        answer = None if preview else question.latest_answer
        if not answer:
            state = "unanswered"
            unanswered += 1
        elif held:
            state = "submitted"
        elif answer.status == LessonAnswer.Status.GRADING or (
            answer.status == LessonAnswer.Status.ERROR and not question.can_answer
        ):
            state = "pending"
        else:
            state = answer.status
            if state in GRADED_STATUSES and answer.score is not None:
                earned += answer.score
                graded += 1
        first.setdefault(state, question)
        links.append({
            "id": question.pk, "number": question.position, "state": state, "label": STATUS_LABELS[state],
        })
    return {
        "links": links,
        "first": first,
        "held": held,
        "answered": len(links) - unanswered,
        "scored": graded == len(links),
        "earned": earned,
        "possible": sum(question.points for question in questions),
    }
