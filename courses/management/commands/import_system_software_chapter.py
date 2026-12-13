"""Import the reviewed portable handoff without publishing lessons or exams."""

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from courses.models import Course, Lesson, LessonQuestion, PortableChapterSource, Section
from courses.portable_chapter import portable_lessons, read_portable_archive


LESSON_FIELDS = ("title", "position", "unit_id", "lesson_type", "estimated_minutes", "objective_ids",
                 "prerequisites", "content", "content_blocks")
QUESTION_FIELDS = ("position", "question_id", "kind", "points", "prompt", "objective_ids", "active",
                   "revision", "metadata", "option_a", "option_b", "option_c", "option_d", "correct_option",
                   "accepted_answers", "model_answer", "grading_criterion", "student_guidance",
                   "interaction", "structured_options")


def _same_fields(old, candidate, fields):
    return all(getattr(old, name) == getattr(candidate, name) for name in fields)


def _confirm_existing(section, lessons, package_hash):
    info = PortableChapterSource.objects.filter(section=section).first()
    if section.published or (section.assessment_id and section.assessment.published):
        raise CommandError("Chapter or Assessment is published; the draft importer will not change it.")
    if info is None or info.sha256 != package_hash or section.assessment_id is None:
        raise CommandError("Chapter 5 already exists from a different or incomplete import; it will not be overwritten.")
    if section.subsections.exists():
        raise CommandError("Chapter 5 has been edited; the draft importer will not change it.")
    existing = list(section.lessons.prefetch_related("questions"))
    if len(existing) != len(lessons):
        raise CommandError("Lesson count no longer matches the imported draft.")
    for stored, (candidate, questions) in zip(existing, lessons):
        if not _same_fields(stored, candidate, LESSON_FIELDS):
            raise CommandError(f"{candidate.unit_id}: lesson differs from the imported draft.")
        old_questions = list(stored.questions.all())
        if len(old_questions) != len(questions) or any(not _same_fields(old, question, QUESTION_FIELDS)
                                                       for old, question in zip(old_questions, questions)):
            raise CommandError(f"{candidate.unit_id}: questions differ from the imported draft.")


def _confirm_fresh(course, lessons):
    existing_units = {lesson.unit_id for lesson, _ in lessons}
    identifiers = {question.question_id for _, questions in lessons for question in questions}
    conflict = Lesson.objects.filter(section__course=course, unit_id__in=existing_units).values_list(
        "unit_id", flat=True,
    ).first()
    if conflict:
        raise CommandError(f"Unit ID {conflict} already exists in this course; existing work will not be overwritten.")
    conflict = LessonQuestion.objects.filter(lesson__section__course=course, question_id__in=identifiers).values_list(
        "question_id", flat=True,
    ).first()
    if conflict:
        raise CommandError(f"Question ID {conflict} already exists in this course; old grades will not be transferred.")


class Command(BaseCommand):
    help = "Validate or install the reviewed System Software ZIP as a new chapter and separate draft assessment."

    def add_arguments(self, parser):
        parser.add_argument("--archive", required=True, help="Path to the original handoff ZIP")
        parser.add_argument("--course-id", required=True, type=int, help="Existing Grade 10 Computer Science course")
        parser.add_argument("--apply", action="store_true", help="Save the reviewed draft; otherwise run read-only")

    @transaction.atomic
    def handle(self, *args, **options):
        from exams.portable_assessment import import_portable_assessment

        package = read_portable_archive(options["archive"])
        lessons = list(portable_lessons(package))
        apply = options["apply"]
        courses = Course.objects.select_for_update() if apply else Course.objects.all()
        course = courses.filter(pk=options["course_id"]).first()
        if course is None or (course.grade, course.subject) != (package.chapter["grade"], package.chapter["subject"]):
            raise CommandError("Choose an existing Grade 10 Computer Science course.")
        chapters = Section.objects.filter(course=course, parent__isnull=True)
        section = chapters.filter(position=package.chapter["chapter"]).first()
        existing = section is not None
        if existing:
            _confirm_existing(section, lessons, package.sha256)
        else:
            if chapters.filter(title__iexact=package.chapter["chapter_title"]).exists():
                raise CommandError("A System Software chapter already exists at another course position.")
            _confirm_fresh(course, lessons)
            section = Section(course=course, position=package.chapter["chapter"],
                              title=package.chapter["chapter_title"], published=False)
            try:
                section.full_clean()
            except ValidationError as exc:
                raise CommandError(f"Chapter: {exc}") from exc
            if apply:
                section.save()

        assessment = package.units[-1]
        try:
            exam = import_portable_assessment(
                section, assessment.metadata, assessment.questions, assessment.keys, assessment.content,
                dry_run=not apply,
            )
        except ValidationError as exc:
            raise CommandError(f"Assessment: {exc}") from exc
        lesson_questions = sum(len(items) for _, items in lessons)
        lesson_marks = sum(question.points for _, items in lessons for question in items)
        if apply and not existing:
            if exam is None or exam.published:
                raise CommandError("The separate Assessment was not created as a draft.")
            section.assessment = exam
            section.save(update_fields=["assessment"])
            PortableChapterSource.objects.create(section=section, sha256=package.sha256, metadata={
                "manifest": package.chapter,
                "objectives": package.objectives,
                "sources": package.sources,
                "source_register": package.source_register,
                "simulation_specs": package.simulation_specs,
                "validation_report": package.report,
                "grading_acceptance_tests": package.acceptance_tests,
                "optional_references": {unit.metadata["id"]: unit.references
                                        for unit in package.units if unit.references},
            })
            for lesson, items in lessons:
                lesson.section = section
                lesson.save()
                for question in items:
                    question.lesson = lesson
                    question.save()
        elif apply and (exam is None or exam.pk != section.assessment_id):
            raise CommandError("The draft Assessment no longer matches this chapter.")

        disposition = "Already imported as draft" if existing else "Imported as draft" if apply else "Dry run passed"
        self.stdout.write(self.style.SUCCESS(
            f"{disposition}: 19 learning units ({lesson_questions} questions, {lesson_marks} marks) and 1 draft "
            f"Assessment ({len(assessment.questions)} questions, {assessment.metadata['marks']} marks)."
        ))
        self.stdout.write("29 objectives; 22 SVG diagrams; 6 simulation specifications; 14 teacher-only original references.")
