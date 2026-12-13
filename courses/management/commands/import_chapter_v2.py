"""Validate and import a reviewed V2 chapter folder into an existing course.

Preview is read-only. Apply only adds records and never rewrites student history.
"""

import json
import re
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from courses.models import Course, Lesson, LessonQuestion, Section
from courses.simulations import validate_simulation
from courses.templatetags.course_content import DIAGRAMS
from question_engine import STRUCTURED_KINDS

from .import_hardware_lessons import QUESTION_FIELDS


CONTENT_ROOT = Path(__file__).resolve().parents[2] / "content"
PACKAGE_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
FILE_NAME = re.compile(r"(?:content|questions)\.json\Z")
QUESTION_TYPES = {"mcq", "short", "open"} | STRUCTURED_KINDS
STRUCTURED_FIELDS = {"structured_options", "interaction"}
METADATA_FIELDS = {"difficulty", "command_word", "source_type", "source_refs", "grading_method"}
BLOCK_FIELDS = {
    "heading": ({"text"}, {"level"}),
    "paragraph": ({"text"}, set()),
    "definition": ({"term", "text"}, set()),
    "image": ({"slug"}, set()),
    "diagram": ({"slug"}, set()),
    "table": ({"headers", "rows"}, set()),
    "code": ({"code", "language"}, set()),
    "worked_example": ({"title", "steps"}, set()),
    "callout": ({"variant", "text"}, set()),
    "summary": ({"items"}, set()),
    "quick_check": ({"question_id"}, set()),
    "question_group": ({"question_ids"}, set()),
    "simulation": ({"name", "params"}, set()),
}
MAX_SMALL_INTEGER = 32767


def _fail(source, message):
    raise CommandError(f"{source}: {message}")


def _keys(value, required, optional, source):
    if not isinstance(value, dict):
        _fail(source, "expected an object")
    missing = set(required) - set(value)
    extra = set(value) - set(required) - set(optional)
    if missing or extra:
        _fail(source, f"invalid fields (missing: {sorted(missing)}, unknown: {sorted(extra)})")


def _text(value, source, *, allow_blank=False):
    if not isinstance(value, str) or (not allow_blank and not value.strip()):
        _fail(source, "expected nonempty text" if not allow_blank else "expected text")
    return value


def _identifier(value, source):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        _fail(source, "expected a safe identifier")
    return value


def _integer(value, source, *, minimum=1):
    if type(value) is not int or not minimum <= value <= MAX_SMALL_INTEGER:
        _fail(source, f"expected an integer from {minimum} to {MAX_SMALL_INTEGER}")
    return value


def _ids(value, source, *, nonempty=False):
    if not isinstance(value, list) or (nonempty and not value):
        _fail(source, "expected a list of identifiers")
    result = [_identifier(item, source) for item in value]
    if len(result) != len(set(result)):
        _fail(source, "duplicate identifiers")
    return result


def _read_json(package, relative):
    path = (package / relative).resolve()
    if not path.is_relative_to(package) or not path.is_file():
        _fail(relative, "missing file or path escapes the package")
    if path.stat().st_size > 2_000_000:
        _fail(relative, "JSON file exceeds 2 MB")

    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"duplicate JSON key {key!r}")
            value[key] = item
        return value

    def invalid_constant(value):
        raise ValueError(f"non-JSON numeric constant {value!r}")

    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object,
                          parse_constant=invalid_constant)
    except (OSError, UnicodeError, ValueError) as exc:
        _fail(relative, f"invalid JSON: {exc}")


def _section(value, source, *, topic=False):
    _keys(value, {"title", "position"} | ({"id"} if topic else set()), {"description"}, source)
    result = {
        "title": _text(value["title"], f"{source}.title").strip(),
        "position": _integer(value["position"], f"{source}.position"),
        "description": _text(value.get("description", ""), f"{source}.description", allow_blank=True),
    }
    if topic:
        result["id"] = _identifier(value["id"], f"{source}.id")
    candidate = Section(**{key: result[key] for key in ("title", "position", "description")})
    try:
        candidate.full_clean(exclude={"course", "parent"}, validate_unique=False, validate_constraints=False)
    except ValidationError as exc:
        _fail(source, str(exc))
    return result


def _objective(value, topic_ids, source):
    _keys(value, {"id", "text", "topic_id"}, set(), source)
    objective_id = _identifier(value["id"], f"{source}.id")
    _text(value["text"], f"{source}.text")
    if value["topic_id"] is not None and (not isinstance(value["topic_id"], str)
                                           or value["topic_id"] not in topic_ids):
        _fail(source, "unknown topic_id")
    return objective_id, value["topic_id"]


def _source(value, label):
    _keys(value, {"id", "title", "reference"}, set(), label)
    source_id = _identifier(value["id"], f"{label}.id")
    _text(value["title"], f"{label}.title")
    _text(value["reference"], f"{label}.reference")
    return source_id


def _question(value, number, objective_ids, source_ids, label):
    kind = value.get("kind") if isinstance(value, dict) else None
    common = {"question_id", "objective_ids", "metadata"}
    if isinstance(kind, str) and kind in STRUCTURED_KINDS:
        _keys(value, common | {"position", "active", "kind", "points", "prompt", "interaction"},
              {"student_guidance", "structured_options"}, label)
    else:
        _keys(value, common | set(QUESTION_FIELDS), set(), label)
    question_id = _identifier(value["question_id"], f"{label}.question_id")
    if _integer(value["position"], f"{label}.position") != number:
        _fail(label, "question positions must start at 1 and be contiguous")
    if type(value["active"]) is not bool:
        _fail(label, "active must be a boolean")
    if not isinstance(value["kind"], str) or value["kind"] not in QUESTION_TYPES:
        _fail(label, f"unsupported question type {value['kind']!r}; supported: {', '.join(sorted(QUESTION_TYPES))}")
    _integer(value["points"], f"{label}.points")
    if value.get("correct_option") is not None:
        _integer(value["correct_option"], f"{label}.correct_option")
    for field in set(QUESTION_FIELDS) - {"position", "active", "points", "correct_option"}:
        if field in value:
            _text(value[field], f"{label}.{field}", allow_blank=True)
    mapped = set(_ids(value["objective_ids"], f"{label}.objective_ids", nonempty=True))
    if not mapped <= objective_ids:
        _fail(label, "question objective_ids must belong to its unit")
    metadata = value["metadata"]
    _keys(metadata, set(), METADATA_FIELDS, f"{label}.metadata")
    if "difficulty" in metadata and metadata["difficulty"] not in ("easy", "medium", "hard"):
        _fail(label, "difficulty must be easy, medium or hard")
    for field in ("command_word", "source_type", "grading_method"):
        if field in metadata:
            _text(metadata[field], f"{label}.metadata.{field}")
    if "source_refs" in metadata and not set(_ids(metadata["source_refs"], f"{label}.metadata.source_refs")) <= source_ids:
        _fail(label, "unknown source reference")
    model_fields = {field: value[field] for field in (*QUESTION_FIELDS, *STRUCTURED_FIELDS) if field in value}
    question = LessonQuestion(
        **model_fields, question_id=question_id, objective_ids=value["objective_ids"], metadata=metadata,
    )
    try:
        question.full_clean(exclude={"lesson"}, validate_unique=False, validate_constraints=False)
    except ValidationError as exc:
        _fail(label, str(exc))
    return question_id, question


def _string_list(value, label, *, nonempty=True):
    if not isinstance(value, list) or (nonempty and not value):
        _fail(label, "expected a nonempty list" if nonempty else "expected a list")
    for index, item in enumerate(value, 1):
        _text(item, f"{label}[{index}]")
    return value


def _block(value, question_ids, active_ids, label):
    if not isinstance(value, dict) or not isinstance(value.get("type"), str) or value["type"] not in BLOCK_FIELDS:
        _fail(label, "unsupported content block type")
    kind = value["type"]
    required, optional = BLOCK_FIELDS[kind]
    _keys(value, {"type"} | required, optional, label)
    if kind in ("heading", "paragraph", "callout"):
        _text(value["text"], f"{label}.text")
    if kind == "heading" and "level" in value and (type(value["level"]) is not int or value["level"] not in (2, 3)):
        _fail(label, "heading level must be 2 or 3")
    if kind == "definition":
        _text(value["term"], f"{label}.term")
        _text(value["text"], f"{label}.text")
    if kind in ("image", "diagram"):
        if not isinstance(value["slug"], str) or value["slug"] not in DIAGRAMS:
            _fail(label, "image/diagram slug must be registered static content")
        static_root = (Path(settings.BASE_DIR) / "courses" / "static").resolve()
        static_file = (static_root / DIAGRAMS[value["slug"]][1]).resolve()
        if not static_file.is_relative_to(static_root) or not static_file.is_file():
            _fail(label, "registered image/diagram static file is missing")
    if kind == "table":
        headers = _string_list(value["headers"], f"{label}.headers")
        rows = value["rows"]
        if not isinstance(rows, list) or not rows:
            _fail(label, "table needs rows")
        for index, row in enumerate(rows, 1):
            if not isinstance(row, list) or len(row) != len(headers):
                _fail(label, f"row {index} must have {len(headers)} cells")
            _string_list(row, f"{label}.rows[{index}]")
    if kind == "code":
        _text(value["code"], f"{label}.code")
        _text(value["language"], f"{label}.language")
    if kind == "worked_example":
        _text(value["title"], f"{label}.title")
        _string_list(value["steps"], f"{label}.steps")
    if kind == "callout" and value["variant"] not in ("tip", "warning", "common_mistake"):
        _fail(label, "unsupported callout variant")
    if kind == "summary":
        _string_list(value["items"], f"{label}.items")
    if kind == "quick_check":
        refs = [_identifier(value["question_id"], f"{label}.question_id")]
    elif kind == "question_group":
        refs = _ids(value["question_ids"], f"{label}.question_ids", nonempty=True)
    else:
        refs = []
    if any(ref not in question_ids or ref not in active_ids for ref in refs):
        _fail(label, "question block must reference an active question in the same unit")
    if kind == "simulation":
        try:
            validate_simulation(value["name"], value["params"])
        except ValueError as exc:
            _fail(label, str(exc))
    return refs


def load_package(slug):
    if not PACKAGE_SLUG.fullmatch(slug):
        _fail("--package", "use one safe folder name under courses/content")
    root = CONTENT_ROOT.resolve()
    package = (root / slug).resolve()
    if not package.is_relative_to(root) or not package.is_dir():
        _fail("--package", "chapter folder was not found")
    manifest = _read_json(package, "chapter.json")
    _keys(manifest, {"schema_version", "course", "chapter", "topics"}, set(), "chapter.json")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 2:
        _fail("chapter.json", "schema_version must be 2")
    course_meta = manifest["course"]
    _keys(course_meta, {"grade", "subject"}, set(), "chapter.json.course")
    _integer(course_meta["grade"], "chapter.json.course.grade")
    _text(course_meta["subject"], "chapter.json.course.subject")
    chapter = _section(manifest["chapter"], "chapter.json.chapter")
    if not isinstance(manifest["topics"], list):
        _fail("chapter.json.topics", "expected a list")
    topics = [_section(item, f"chapter.json.topics[{i}]", topic=True)
              for i, item in enumerate(manifest["topics"], 1)]
    if [item["position"] for item in topics] != list(range(1, len(topics) + 1)):
        _fail("chapter.json.topics", "positions must start at 1 and be contiguous")
    topic_ids = {item["id"] for item in topics}
    if len(topic_ids) != len(topics) or len({item["title"] for item in topics}) != len(topics):
        _fail("chapter.json.topics", "duplicate topic id or title")
    if chapter["title"] in {item["title"] for item in topics}:
        _fail("chapter.json", "chapter and topic titles must differ")

    objectives = _read_json(package, "objectives.json")
    if not isinstance(objectives, list) or not objectives:
        _fail("objectives.json", "expected a nonempty list")
    objective_rows = [_objective(item, topic_ids, f"objectives.json[{i}]")
                      for i, item in enumerate(objectives, 1)]
    objective_topics = dict(objective_rows)
    if len(objective_rows) != len(objective_topics):
        _fail("objectives.json", "duplicate objective id")
    sources = _read_json(package, "sources.json")
    if not isinstance(sources, list):
        _fail("sources.json", "expected a list")
    source_ids = [_source(item, f"sources.json[{i}]") for i, item in enumerate(sources, 1)]
    if len(source_ids) != len(set(source_ids)):
        _fail("sources.json", "duplicate source id")

    unit_paths = sorted(package.glob("units/*/unit.json"))
    if not unit_paths:
        _fail("units", "add at least one unit.json")
    units = []
    for unit_path in unit_paths:
        if not unit_path.resolve().is_relative_to(package) or not unit_path.parent.resolve().is_relative_to(package):
            _fail(str(unit_path), "unit path escapes the package")
        relative = unit_path.relative_to(package)
        unit = _read_json(package, relative)
        label = str(relative)
        _keys(unit, {"schema_version", "id", "title", "position", "type", "topic_id",
                     "estimated_minutes", "objective_ids", "prerequisites"},
              {"content_file", "questions_file", "total_marks"}, label)
        if type(unit["schema_version"]) is not int or unit["schema_version"] != 2:
            _fail(label, "schema_version must be 2")
        unit_id = _identifier(unit["id"], f"{label}.id")
        title = _text(unit["title"], f"{label}.title").strip()
        position = _integer(unit["position"], f"{label}.position")
        unit_type = unit["type"]
        if unit_type not in ("theory", "practice", "mastery"):
            _fail(label, "type must be theory, practice or mastery")
        if unit["topic_id"] is not None and (not isinstance(unit["topic_id"], str)
                                             or unit["topic_id"] not in topic_ids):
            _fail(label, "unknown topic_id")
        minutes = _integer(unit["estimated_minutes"], f"{label}.estimated_minutes")
        mapped = set(_ids(unit["objective_ids"], f"{label}.objective_ids", nonempty=True))
        if not mapped <= set(objective_topics):
            _fail(label, "unknown objective_id")
        if unit["topic_id"] is not None and any(objective_topics[objective_id] != unit["topic_id"]
                                                 for objective_id in mapped):
            _fail(label, "unit objectives must belong to its topic")
        prerequisites = _ids(unit["prerequisites"], f"{label}.prerequisites")
        content_file = unit.get("content_file")
        questions_file = unit.get("questions_file")
        for key, filename in (("content_file", content_file), ("questions_file", questions_file)):
            if filename is not None and (not isinstance(filename, str) or not FILE_NAME.fullmatch(filename)
                                         or filename != ("content.json" if key == "content_file" else "questions.json")):
                _fail(label, f"{key} must name its standard JSON file")
        if unit_type == "theory" and not content_file:
            _fail(label, "theory units need content_file")
        if unit_type in ("practice", "mastery") and not questions_file:
            _fail(label, "practice and mastery units need questions_file")
        if unit_type in ("practice", "mastery") and "total_marks" not in unit:
            _fail(label, "practice and mastery units need total_marks")

        raw_questions = _read_json(package, relative.parent / questions_file) if questions_file else []
        if not isinstance(raw_questions, list) or (questions_file and not raw_questions):
            _fail(label, "questions.json must be a nonempty list")
        questions = [_question(item, index, mapped, set(source_ids), f"{label} question {index}")
                     for index, item in enumerate(raw_questions, 1)]
        question_ids = [question_id for question_id, _ in questions]
        if len(question_ids) != len(set(question_ids)):
            _fail(label, "duplicate question_id")
        marks = sum(question.points for _, question in questions)
        if "total_marks" in unit and _integer(unit["total_marks"], f"{label}.total_marks", minimum=0) != marks:
            _fail(label, f"total_marks is {unit['total_marks']}, but questions sum to {marks}")

        blocks = _read_json(package, relative.parent / content_file) if content_file else []
        if not isinstance(blocks, list) or (content_file and not blocks):
            _fail(label, "content.json must be a nonempty list")
        active_ids = {question_id for question_id, question in questions if question.active}
        referenced = []
        for index, block in enumerate(blocks, 1):
            referenced.extend(_block(block, set(question_ids), active_ids, f"{label} block {index}"))
        if len(referenced) != len(set(referenced)):
            _fail(label, "question blocks must not reference the same question twice")
        lesson = Lesson(unit_id=unit_id, title=title, position=position, lesson_type=unit_type,
                        estimated_minutes=minutes, objective_ids=unit["objective_ids"],
                        prerequisites=prerequisites, content_blocks=blocks)
        try:
            lesson.full_clean(exclude={"section"}, validate_unique=False, validate_constraints=False)
        except ValidationError as exc:
            _fail(label, str(exc))
        units.append({"lesson": lesson, "topic_id": unit["topic_id"], "questions": questions})

    units.sort(key=lambda item: item["lesson"].position)
    if [item["lesson"].position for item in units] != list(range(1, len(units) + 1)):
        _fail("units", "positions must start at 1 and be contiguous across the chapter")
    unit_ids = [item["lesson"].unit_id for item in units]
    if len(unit_ids) != len(set(unit_ids)):
        _fail("units", "duplicate unit id")
    covered_objectives = {objective_id for item in units for objective_id in item["lesson"].objective_ids}
    missing_objectives = set(objective_topics) - covered_objectives
    if missing_objectives:
        _fail("objectives.json", f"objectives without units: {sorted(missing_objectives)}")
    all_question_ids = [question_id for item in units for question_id, _ in item["questions"]]
    if len(all_question_ids) != len(set(all_question_ids)):
        _fail("units", "duplicate question_id across units")
    unit_titles = [(item["topic_id"], item["lesson"].title) for item in units]
    if len(unit_titles) != len(set(unit_titles)):
        _fail("units", "duplicate unit title within a topic or chapter")
    seen = set()
    for item in units:
        lesson = item["lesson"]
        if not set(lesson.prerequisites) <= seen:
            _fail(lesson.unit_id, "prerequisites must reference earlier units in this chapter")
        seen.add(lesson.unit_id)
    return course_meta, chapter, topics, units


def _same_lesson(saved, expected, questions):
    fields = ("unit_id", "title", "position", "content", "lesson_type", "estimated_minutes",
              "objective_ids", "prerequisites", "content_blocks")
    if any(getattr(saved, field) != getattr(expected, field) for field in fields):
        return False
    old_questions = list(saved.questions.order_by("position"))
    if len(old_questions) != len(questions):
        return False
    fields = (*QUESTION_FIELDS, "question_id", "objective_ids", "metadata", *STRUCTURED_FIELDS)
    return all(all(getattr(old, field) == getattr(new, field) for field in fields)
               for old, (_, new) in zip(old_questions, questions))


class Command(BaseCommand):
    help = "Preview or import a V2 chapter folder. New chapters are drafts."

    def add_arguments(self, parser):
        parser.add_argument("--course-id", type=int, required=True)
        parser.add_argument("--package", required=True, help="Folder name under courses/content")
        parser.add_argument("--apply", action="store_true", help="Save additions; default is preview")
        parser.add_argument("--allow-live", action="store_true", help="Allow additions to a published chapter")

    def handle(self, *args, **options):
        course_meta, chapter, topics, units = load_package(options["package"])
        apply = options["apply"]
        with transaction.atomic():
            course = (Course.objects.select_for_update() if apply else Course.objects).filter(pk=options["course_id"]).first()
            if course is None or (course.grade, course.subject) != (course_meta["grade"], course_meta["subject"]):
                _fail("--course-id", "select an existing course with the package grade and subject")
            sections = list(course.sections.select_for_update() if apply else course.sections.all())
            roots = [section for section in sections if section.parent_id is None]
            named_roots = [section for section in roots if section.title == chapter["title"]]
            if len(named_roots) > 1:
                _fail("chapter", "duplicate chapter title in the course")
            root = named_roots[0] if named_roots else None
            if root:
                if any(getattr(root, field) != chapter[field] for field in ("title", "position", "description")):
                    _fail("chapter", "existing chapter differs from the package")
            elif any(section.position == chapter["position"] for section in roots):
                _fail("chapter", "chapter position is occupied")
            targets = {None: root}
            children = [section for section in sections if root and section.parent_id == root.pk]
            new_topics = []
            for topic in topics:
                named_topics = [section for section in children if section.title == topic["title"]]
                if len(named_topics) > 1:
                    _fail(topic["id"], "duplicate topic title in the chapter")
                saved = named_topics[0] if named_topics else None
                if saved:
                    if any(getattr(saved, field) != topic[field] for field in ("title", "position", "description")):
                        _fail(topic["id"], "existing topic differs from the package")
                elif any(section.position == topic["position"] for section in children):
                    _fail(topic["id"], "topic position is occupied")
                else:
                    new_topics.append(topic)
                targets[topic["id"]] = saved
            existing_ids = list(Lesson.objects.filter(section__course=course).exclude(unit_id="")
                                .values_list("unit_id", flat=True))
            if len(existing_ids) != len(set(existing_ids)):
                _fail("course", "duplicate existing unit IDs")
            existing_question_ids = list(LessonQuestion.objects.filter(lesson__section__course=course)
                                         .exclude(question_id="").values_list("question_id", flat=True))
            if len(existing_question_ids) != len(set(existing_question_ids)):
                _fail("course", "duplicate existing question IDs")
            to_add = []
            already = 0
            for item in units:
                lesson = item["lesson"]
                target = targets[item["topic_id"]]
                existing = list(target.lessons.prefetch_related("questions")) if target else []
                named = next((old for old in existing if old.unit_id == lesson.unit_id), None)
                occupied = next((old for old in existing if old.position == lesson.position), None)
                if lesson.unit_id in existing_ids and named is None:
                    _fail(lesson.unit_id, "unit ID already exists elsewhere in the course")
                if named:
                    if not _same_lesson(named, lesson, item["questions"]):
                        _fail(lesson.unit_id, "existing unit differs from the package")
                    already += 1
                elif occupied or any(old.title == lesson.title for old in existing):
                    _fail(lesson.unit_id, "lesson title or position is occupied")
                else:
                    if set(question_id for question_id, _ in item["questions"]) & set(existing_question_ids):
                        _fail(lesson.unit_id, "question ID already exists elsewhere in the course")
                    to_add.append(item)
            adding_to_live = bool(root and root.published and course.published and (new_topics or to_add))
            if not apply:
                self.stdout.write(f"Would add {int(root is None)} chapter, {len(new_topics)} topic(s), "
                                  f"{len(to_add)} unit(s); {already} already imported.")
                if root is None:
                    self.stdout.write("The new chapter would be a draft.")
                elif adding_to_live:
                    self.stdout.write("These additions would require --allow-live with --apply.")
                return
            if adding_to_live and not options["allow_live"]:
                _fail("chapter", "this chapter is visible; pass --allow-live to add units")
            if root is None:
                root = Section(course=course, published=False, **chapter)
                root.full_clean()
                root.save()
                targets[None] = root
            for topic in new_topics:
                saved = Section(course=course, parent=root,
                                **{field: topic[field] for field in ("title", "position", "description")})
                saved.full_clean()
                saved.save()
                targets[topic["id"]] = saved
            for item in to_add:
                lesson = item["lesson"]
                lesson.section = targets[item["topic_id"]]
                lesson.full_clean()
                lesson.save()
                for _, question in item["questions"]:
                    question.lesson = lesson
                    question.full_clean()
                    question.save()
            self.stdout.write(self.style.SUCCESS(
                f"{len(to_add)} unit(s) imported; {already} already imported in course {course.pk}."
            ))
