"""Import a reviewed chapter package into an existing course.

The default invocation is a read-only preview. Existing teaching and student
records are never rewritten by this command.
"""

import json
import re
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import PositiveSmallIntegerField

from courses.models import Course, Lesson, LessonQuestion, Section
from courses.templatetags.course_content import DIAGRAMS, diagram_slug, lesson_blocks

from .import_hardware_lessons import QUESTION_FIELDS, matches


CONTENT_ROOT = Path(__file__).resolve().parents[2] / "content"
PACKAGE_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")
DIAGRAM_MARKER = re.compile(r"\[diagram:[^\]\r\n]*\]")
QUESTION_TEXT_FIELDS = set(QUESTION_FIELDS) - {"position", "active", "points", "correct_option"}
MAX_SMALL_INTEGER = 32767


def validate_fields(instance, *, exclude, source):
    try:
        # PostgreSQL smallint has a narrower range than the local SQLite test database.
        for field in instance._meta.fields:
            if isinstance(field, PositiveSmallIntegerField):
                value = getattr(instance, field.name)
                if value is not None and value > MAX_SMALL_INTEGER:
                    raise ValidationError({field.name: f"Ensure this value is at most {MAX_SMALL_INTEGER}."})
        instance.full_clean(exclude=exclude, validate_unique=False, validate_constraints=False)
    except ValidationError as exc:
        raise ValueError(f"{source}: {exc}") from exc


def section_meta(value, label):
    if not isinstance(value, dict) or not isinstance(value.get("title"), str) or not value["title"].strip():
        raise CommandError(f"{label} needs a title.")
    if type(value.get("position")) is not int or value["position"] < 1:
        raise CommandError(f"{label} needs a positive integer position.")
    description = value.get("description", "")
    if not isinstance(description, str):
        raise CommandError(f"{label} description must be text.")
    fields = {"title": value["title"].strip(), "position": value["position"], "description": description}
    validate_fields(Section(**fields), exclude={"course", "parent"}, source=label)
    return fields


def load_package(slug):
    if not PACKAGE_SLUG.fullmatch(slug):
        raise CommandError("--package must be one safe folder name under courses/content.")
    root = CONTENT_ROOT.resolve()
    package = (root / slug).resolve()
    if not package.is_relative_to(root) or not package.is_dir():
        raise CommandError(f"Chapter package {slug!r} was not found under courses/content.")
    try:
        manifest_path = package / "chapter.json"
        if not manifest_path.resolve().is_relative_to(package):
            raise ValueError("chapter.json escapes the package.")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        course_meta = manifest["course"]
        if (not isinstance(course_meta, dict) or type(course_meta.get("grade")) is not int
                or not isinstance(course_meta.get("subject"), str) or not course_meta["subject"].strip()):
            raise ValueError("course needs an integer grade and subject.")
        chapter = section_meta(manifest["chapter"], "chapter.json chapter")
        raw_topics = manifest["topics"]
        if not isinstance(raw_topics, list):
            raise ValueError("topics must be a list.")
        topics = [section_meta(topic, f"chapter.json topic {index}") for index, topic in enumerate(raw_topics, 1)]
        if ([topic["position"] for topic in topics] != list(range(1, len(topics) + 1))
                or len({topic["title"] for topic in topics}) != len(topics)
                or chapter["title"] in {topic["title"] for topic in topics}):
            raise ValueError("Topic titles must be unique and positions must start at 1 in order.")
        sections = {item["title"]: item for item in [chapter, *topics]}
        files = sorted(package.glob("*/lesson.json"))
        if not files:
            raise ValueError("Add at least one lesson.json in a lesson folder.")
        lessons = []
        for path in files:
            content_path = path.with_name("content.txt")
            if not path.resolve().is_relative_to(package) or not content_path.resolve().is_relative_to(package):
                raise ValueError(f"Lesson path escapes the package: {path}.")
            data = json.loads(path.read_text(encoding="utf-8"))
            content = content_path.read_text(encoding="utf-8").strip()
            source_course, source_section, source_lesson = data["course"], data["section"], data["lesson"]
            if (not isinstance(source_course, dict)
                    or source_course.get("grade") != course_meta["grade"]
                    or source_course.get("subject") != course_meta["subject"]):
                raise ValueError(f"Course metadata differs in {path}.")
            title = source_section.get("title")
            if title not in sections or source_section.get("position") != sections[title]["position"]:
                raise ValueError(f"Section title or position differs in {path}.")
            if (not isinstance(source_lesson.get("title"), str) or not source_lesson["title"].strip()
                    or type(source_lesson.get("position")) is not int or not content):
                raise ValueError(f"Lesson title, global position and content are required in {path}.")
            images = data["images"]
            if not isinstance(images, list):
                raise ValueError(f"images must be a list in {path}.")
            slugs = [image.get("slug") for image in images]
            markers = [slug for block in lesson_blocks(content) if (slug := diagram_slug(block)) is not None]
            if len(markers) != len(DIAGRAM_MARKER.findall(content)):
                raise ValueError(f"Each diagram marker must be in its own block separated by blank lines in {content_path}.")
            if len(slugs) != len(set(slugs)) or sorted(markers) != sorted(slugs):
                raise ValueError(f"Diagram markers must match image entries once in {path}.")
            for image in images:
                image_slug = image["slug"]
                if (not isinstance(image_slug, str) or not re.fullmatch(r"[a-z-]+", image_slug)
                        or image.get("file") != f"images/{image_slug}.svg"
                        or not isinstance(image.get("alt"), str)
                        or not image["alt"].strip()
                        or image_slug not in DIAGRAMS):
                    raise ValueError(f"Invalid or unregistered diagram in {path}.")
                alt, static_path = DIAGRAMS[image_slug]
                static_file = (Path(settings.BASE_DIR) / "courses" / "static" / static_path).resolve()
                if image["alt"] != alt or not static_file.is_file():
                    raise ValueError(f"Missing SVG or mismatched alt text for {image_slug} in {path}.")
            questions = data["questions"]
            if not isinstance(questions, list) or not questions:
                raise ValueError(f"Add at least one question in {path}.")
            for index, item in enumerate(questions, 1):
                if not isinstance(item, dict) or set(item) != set(QUESTION_FIELDS):
                    raise ValueError(f"Question fields differ from the lesson model in {path}.")
                if type(item["position"]) is not int or item["position"] != index:
                    raise ValueError(f"Question positions must start at 1 and be contiguous in {path}.")
                if type(item["active"]) is not bool or type(item["points"]) is not int:
                    raise ValueError(f"Question {index} needs boolean active and integer points in {path}.")
                if item["correct_option"] is not None and type(item["correct_option"]) is not int:
                    raise ValueError(f"Question {index} needs an integer or null correct_option in {path}.")
                if any(not isinstance(item[field], str) for field in QUESTION_TEXT_FIELDS):
                    raise ValueError(f"Question {index} needs strings for all text fields in {path}.")
                validate_fields(LessonQuestion(**item), exclude={"lesson"}, source=f"{path} question {index}")
            lessons.append((data, content, path))
        lessons.sort(key=lambda item: item[0]["lesson"]["position"])
        if [data["lesson"]["position"] for data, _, _ in lessons] != list(range(1, len(lessons) + 1)):
            raise ValueError("Lesson positions must be globally contiguous from 1.")
        per_section = defaultdict(int)
        seen = set()
        result = []
        for data, content, path in lessons:
            section_title = data["section"]["title"]
            lesson_title = data["lesson"]["title"].strip()
            if (section_title, lesson_title) in seen:
                raise ValueError(f"Duplicate lesson title {lesson_title!r} in {section_title!r}.")
            seen.add((section_title, lesson_title))
            per_section[section_title] += 1
            position = per_section[section_title]
            validate_fields(Lesson(title=lesson_title, position=position, content=content),
                            exclude={"section"}, source=path)
            result.append((section_title, position, lesson_title, content, data["questions"]))
        return course_meta, chapter, topics, result
    except (OSError, ValueError, TypeError, KeyError, ValidationError, AttributeError) as exc:
        raise CommandError(f"Invalid chapter package {slug!r}: {exc}") from exc


class Command(BaseCommand):
    help = "Preview or import a reviewed chapter into an existing course. New chapters are drafts."

    def add_arguments(self, parser):
        parser.add_argument("--course-id", type=int, required=True)
        parser.add_argument("--package", required=True, help="Folder name under courses/content")
        parser.add_argument("--apply", action="store_true", help="Save changes; default is preview only")
        parser.add_argument("--allow-live", action="store_true",
                            help="Allow additions to a published chapter in a published course")

    def handle(self, *args, **options):
        course_meta, chapter, topics, lessons = load_package(options["package"])
        apply = options["apply"]
        with transaction.atomic():
            queryset = Course.objects.select_for_update() if apply else Course.objects
            course = queryset.filter(pk=options["course_id"]).first()
            if course is None or (course.grade, course.subject) != (course_meta["grade"], course_meta["subject"]):
                raise CommandError("Select an existing course with the package grade and subject.")
            sections = list(course.sections.select_for_update() if apply else course.sections.all())
            roots = [section for section in sections if section.parent_id is None]

            def existing_section(title, candidates):
                found = [section for section in candidates if section.title == title]
                if len(found) > 1:
                    raise CommandError(f"Duplicate section title {title!r} at the target level.")
                return found[0] if found else None

            root = existing_section(chapter["title"], roots)
            if root:
                if root.position != chapter["position"] or root.description != chapter["description"]:
                    raise CommandError(f"Existing chapter {root.title!r} differs from the package.")
            elif any(section.position == chapter["position"] for section in roots):
                raise CommandError(f"Chapter position {chapter['position']} is occupied.")
            targets = {chapter["title"]: root}
            chapter_topics = [section for section in sections if root and section.parent_id == root.pk]
            for topic in topics:
                current = existing_section(topic["title"], chapter_topics)
                if current:
                    if current.position != topic["position"] or current.description != topic["description"]:
                        raise CommandError(f"Existing topic {current.title!r} differs from the package.")
                elif any(section.position == topic["position"] for section in chapter_topics):
                    raise CommandError(f"Topic position {topic['position']} is occupied in {root.title!r}.")
                elif any(section.title == topic["title"] for section in roots):
                    raise CommandError(f"A top-level section already has topic title {topic['title']!r}. "
                                       "Move that section under its chapter before importing.")
                targets[topic["title"]] = current

            to_add = []
            already = 0
            seen_sections = {}
            for section_title, position, title, content, questions in lessons:
                section = targets[section_title]
                if section_title not in seen_sections:
                    existing = list(section.lessons.prefetch_related("questions")) if section else []
                    if len({lesson.title for lesson in existing}) != len(existing):
                        raise CommandError(f"Duplicate lesson title in {section_title!r}.")
                    seen_sections[section_title] = existing
                existing = seen_sections[section_title]
                named = next((lesson for lesson in existing if lesson.title == title), None)
                placed = next((lesson for lesson in existing if lesson.position == position), None)
                if named and (named.position != position or not matches(named, content, questions)):
                    raise CommandError(f"Existing lesson {title!r} differs from the package.")
                if placed and placed is not named:
                    raise CommandError(f"Lesson position {position} is occupied in {section_title!r}.")
                if named:
                    already += 1
                else:
                    to_add.append((section_title, position, title, content, questions))

            new_topics = [topic for topic in topics if targets[topic["title"]] is None]
            adding_to_live = root and root.published and course.published and (new_topics or to_add)
            if not apply:
                self.stdout.write(f"Would add {int(root is None)} chapter, "
                                  f"{len(new_topics)} topic(s), "
                                  f"{len(to_add)} lesson(s); {already} already imported.")
                if root is None:
                    self.stdout.write("The new chapter would be a draft.")
                elif adding_to_live:
                    self.stdout.write("These additions would require --allow-live with --apply.")
                return
            if adding_to_live and not options["allow_live"]:
                raise CommandError("This chapter is visible to students; pass --allow-live with --apply to add to it.")
            if root is None:
                root = Section(course=course, published=False, **chapter)
                root.full_clean()
                root.save()
                targets[chapter["title"]] = root
                self.stdout.write("Created a draft chapter.")
            for topic in new_topics:
                section = Section(course=course, parent=root, **topic)
                section.full_clean()
                section.save()
                targets[topic["title"]] = section
            for section_title, position, title, content, questions in to_add:
                lesson = Lesson(section=targets[section_title], position=position, title=title, content=content)
                lesson.full_clean()
                lesson.save()
                for item in questions:
                    question = LessonQuestion(lesson=lesson, **item)
                    question.full_clean()
                    question.save()
            self.stdout.write(self.style.SUCCESS(
                f"{len(to_add)} lesson(s) imported; {already} already imported in course {course.pk}."
            ))
