"""Read and check the reviewed System Software handoff without extracting the ZIP."""

import hashlib
import json
import re
import stat
from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from itertools import groupby
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from django.core.exceptions import ValidationError
from django.core.management.base import CommandError

from .chapter_media import parse_unit_content, simulation_blocks
from .models import Lesson, LessonQuestion


ARCHIVE_LIMIT = 10 * 1024 * 1024
MEMBER_LIMIT = 2 * 1024 * 1024
FILE_LIMIT = 250
COUNTS = {"learn": 8, "practice": 8, "mastery": 3, "assessment": 1}
TOTALS = {
    "learn": (23, 23), "practice": (85, 204), "mastery": (31, 90),
    "assessment": (13, 30), "all": (152, 347),
}
KINDS = {"mcq", "short", "open", "matching", "ordering"}


@dataclass
class PortableUnit:
    metadata: dict
    content: str
    questions: list
    keys: list
    references: list
    blocks: list


@dataclass
class PortableChapter:
    chapter: dict
    objectives: list
    sources: list
    source_register: list
    units: list[PortableUnit]
    simulation_specs: dict
    report: dict
    acceptance_tests: dict
    sha256: str


def _require(condition, context, message):
    if not condition:
        raise CommandError(f"{context}: {message}")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _whole(value, minimum=0):
    return type(value) is int and minimum <= value <= 32767


def _unique_json(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key {key!r}")
        value[key] = item
    return value


def _reject_constant(value):
    raise ValueError(f"unexpected numeric constant {value!r}")


def _index(rows, label):
    _require(isinstance(rows, list), label, "expected a list")
    result = {}
    for row in rows:
        identifier = row.get("id") if isinstance(row, dict) else None
        _require(_text(identifier) and len(identifier) <= 100, label, "missing or invalid ID")
        _require(identifier not in result, label, f"duplicate ID {identifier}")
        result[identifier] = row
    return result


def _safe_https(value):
    if not _text(value) or any(char.isspace() for char in value) or "\\" in value:
        return False
    try:
        url = urlsplit(value)
        return url.scheme == "https" and bool(url.hostname) and url.username is None and url.password is None
    except ValueError:
        return False


class _PackageFiles:
    def __init__(self, archive, *, root="", file_limit=FILE_LIMIT):
        self.archive = archive
        self.root = root
        self.names = set()
        folded_names = set()
        entries = archive.infolist()
        _require(len(entries) <= file_limit, "ZIP", "too many members")
        _require(sum(entry.file_size for entry in entries) <= ARCHIVE_LIMIT, "ZIP", "unpacked size exceeds limit")
        for entry in entries:
            name = entry.filename.rstrip("/")
            parts = PurePosixPath(name).parts
            mode = stat.S_IFMT(entry.external_attr >> 16)
            _require(
                entry.orig_filename == entry.filename and bool(re.fullmatch(r"[A-Za-z0-9._/-]+", name))
                and bool(parts) and parts[0] != "/" and "/".join(parts) == name
                and not any(part in {".", ".."} for part in parts)
                and mode in (0, stat.S_IFREG, stat.S_IFDIR)
                and not (entry.flag_bits & 1),
                "ZIP", "unsafe, encrypted or special member",
            )
            _require(name.casefold() not in folded_names, "ZIP", "duplicate member path")
            _require(entry.file_size <= MEMBER_LIMIT, name, "member size exceeds limit")
            folded_names.add(name.casefold())
            if not entry.is_dir():
                _require(name.startswith(root), name, "member outside the package root")
                self.names.add(name[len(root):])

    def read(self, name):
        _require(name in self.names, name, "missing member")
        try:
            with self.archive.open(self.root + name) as stream:
                data = stream.read(MEMBER_LIMIT + 1)
        except (BadZipFile, RuntimeError, OSError) as exc:
            raise CommandError(f"{name}: cannot read archive member") from exc
        _require(len(data) <= MEMBER_LIMIT, name, "member size exceeds limit")
        return data

    def text(self, name):
        try:
            return self.read(name).decode("utf-8")
        except UnicodeError as exc:
            raise CommandError(f"{name}: invalid UTF-8") from exc

    def json(self, name):
        try:
            return json.loads(self.text(name), object_pairs_hook=_unique_json, parse_constant=_reject_constant)
        except ValueError as exc:
            raise CommandError(f"{name}: invalid JSON ({exc})") from exc


def _objective_ids(value, objective_ids, label):
    _require(isinstance(value, list) and bool(value)
             and all(isinstance(item, str) and item in objective_ids for item in value)
             and len(set(value)) == len(value), label, "invalid learning objective IDs")


def _read_references(files, directory, unit_objectives, source_ids):
    path = f"{directory}/past-paper-links.json"
    private_path = f"{directory}/past-paper-teacher-links.json"
    if path not in files.names and private_path not in files.names:
        return []
    public = _index(files.json(path), path)
    private = _index(files.json(private_path), private_path)
    _require(public.keys() == private.keys(), path, "public and teacher reference IDs differ")
    result = []
    for identifier, reference in public.items():
        label = f"{path} ({identifier})"
        teacher = private[identifier]
        _require(
            reference.get("optional") is True and reference.get("source_type") == "original_reference_only"
            and _whole(reference.get("points"), 1) and _safe_https(reference.get("qp_url"))
            and all(_text(reference.get(key)) for key in ("paper", "question", "instruction"))
            and _safe_https(teacher.get("ms_url")) and _text(teacher.get("source_id"))
            and teacher["source_id"] in source_ids,
            label, "malformed optional source reference",
        )
        # Optional original papers can span adjoining units.
        _objective_ids(reference.get("objective_ids"), unit_objectives, label)
        result.append({"reference": reference, "teacher": teacher})
    return result


def _question_records(files, directory, objectives, source_ids, unit, seen):
    path = f"{directory}/questions.json"
    questions_by_id = _index(files.json(path), path)
    keys_by_id = _index(files.json(f"{directory}/teacher-keys.json"), directory)
    _require(questions_by_id.keys() == keys_by_id.keys(), path, "public and teacher question IDs differ")
    _require(not questions_by_id.keys() & seen, path, "duplicate question ID across units")
    questions = list(questions_by_id.values())
    keys = [keys_by_id[question["id"]] for question in questions]
    for question, key in zip(questions, keys):
        label = question["id"]
        _require(isinstance(question.get("kind"), str) and question["kind"] in KINDS
                 and _whole(question.get("points"), 1) and _text(question.get("prompt")), label,
                 "unknown question kind, empty prompt or invalid marks")
        _require(isinstance(question.get("options"), list) and all(_text(item) for item in question["options"]),
                 label, "invalid student options")
        _objective_ids(question.get("objective_ids"), objectives, label)
        refs = question.get("source_refs")
        _require(isinstance(refs, list) and all(isinstance(ref, str) and ref in source_ids for ref in refs),
                 label, "unknown source reference")
        _require("answer" in key and _text(key.get("grading_rule")) and isinstance(key.get("rubric"), list)
                 and isinstance(key.get("feedback"), str), label, "incomplete teacher key")
        _require(all(isinstance(row, dict) and _whole(row.get("points"), 1) and _text(row.get("criterion"))
                     for row in key["rubric"]), label, "invalid criterion")
        _require(isinstance(question.get("hint", ""), str)
                 and ("group" not in question or _text(question["group"])), label, "invalid hint or question group")
    _require(unit.get("question_count") == len(questions) and unit.get("marks") == sum(q["points"] for q in questions),
             directory, "question or mark total differs from manifest")
    seen.update(questions_by_id)
    return questions, keys


def read_portable_archive(path):
    return read_chapter_zip(path, _read_package)


def read_chapter_zip(path, reader, *, root="", file_limit=FILE_LIMIT):
    archive_path = Path(path)
    try:
        with archive_path.open("rb") as handle:
            payload = handle.read(ARCHIVE_LIMIT + 1)
            _require(len(payload) <= ARCHIVE_LIMIT, "ZIP", "archive exceeds size limit")
            with ZipFile(BytesIO(payload)) as archive:
                files = _PackageFiles(archive, root=root, file_limit=file_limit)
                return reader(files, hashlib.sha256(payload).hexdigest())
    except (OSError, BadZipFile) as exc:
        raise CommandError("Cannot open the portable chapter ZIP.") from exc


def _read_package(files, digest):
    # The README and handoff are documentation, never executable instructions.
    for name in ("README.md", "DEVELOPER_HANDOFF.md"):
        files.text(name)
    chapter = files.json("chapter.json")
    _require(isinstance(chapter, dict) and chapter.get("chapter") == 5 and chapter.get("grade") == 10
             and chapter.get("subject") == "Computer Science" and chapter.get("chapter_title") == "System Software"
             and chapter.get("status") == "draft" and _whole(chapter.get("revision"), 1)
             and _text(chapter.get("course")), "chapter.json", "expected the approved draft System Software handoff")
    manifests = chapter.get("units")
    unit_index = _index(manifests, "chapter.json units")
    _require(len(unit_index) == 20, "chapter.json", "expected 20 units")
    objectives = files.json("objectives.json")
    objective_index = _index(objectives, "objectives.json")
    _require(len(objective_index) == 29 and all(_text(row.get("title")) for row in objectives),
             "objectives.json", "expected 29 titled learning objectives")
    report = files.json("reports/validation-report.json")
    _require(isinstance(report, dict) and isinstance(report.get("stats"), dict), "reports/validation-report.json",
             "missing report totals")
    sources = files.json("research/sources-used.json")
    source_ids = _index(sources, "research/sources-used.json").keys()
    source_register = files.json("research/source-register.json")
    _require(isinstance(source_register, list), "research/source-register.json", "expected a source register")
    specs = files.json("simulations/simulation-spec.json")
    try:
        components = simulation_blocks(specs, manifests)
    except (TypeError, ValueError) as exc:
        raise CommandError(f"simulations/simulation-spec.json: {exc}") from exc
    acceptance_tests = files.json("reports/grading-acceptance-tests.json")
    _require(isinstance(acceptance_tests, dict) and isinstance(acceptance_tests.get("cases"), list)
             and bool(acceptance_tests["cases"]), "reports/grading-acceptance-tests.json", "missing grading cases")

    units = []
    seen_ids = set()
    retired_ids = set()
    directions = Counter()
    total_questions = Counter()
    total_marks = Counter()
    reference_ids = set()
    for position, manifest in enumerate(manifests, 1):
        identifier = f"9618-5-u{position:02d}"
        kind = manifest.get("type")
        directory = ("assessment/20" if position == 20 else "chapter-mastery/19" if position == 19
                     else f"units/{position:02d}")
        _require(manifest.get("id") == identifier and manifest.get("position") == position
                 and manifest.get("path") == directory and _text(manifest.get("title"))
                 and manifest.get("revision") == chapter["revision"] and isinstance(kind, str) and kind in COUNTS,
                 identifier, "unit order, identity, version or path is invalid")
        _require(position == 20 if kind == "assessment" else position != 20,
                 identifier, "the final unit must be a separate assessment")
        _require(manifest.get("untimed") is (kind != "assessment"), identifier, "incorrect timing policy")
        if kind == "assessment":
            _require(manifest.get("separate_exam") is True and manifest.get("suggested_minutes") == 35
                     and manifest.get("source_visibility") == "teacher_only"
                     and manifest.get("feedback_policy") == "after_teacher_release",
                     identifier, "assessment must be separate with the reviewed timing and feedback policy")
        elif kind == "mastery":
            _require(manifest.get("feedback_policy") == "after_full_first_submission",
                     identifier, "mastery feedback must wait for the full first submission")
        _objective_ids(manifest.get("objective_ids"), objective_index, identifier)
        _require(files.json(f"{directory}/unit.json") == {k: v for k, v in manifest.items() if k != "path"},
                 directory, "unit.json differs from chapter manifest")
        questions, keys = _question_records(files, directory, set(manifest["objective_ids"]),
                                           source_ids, manifest, seen_ids)
        retired = manifest.get("retired_question_ids", [])
        _require(isinstance(retired, list) and all(_text(item) for item in retired),
                 identifier, "invalid retired question IDs")
        retired_ids.update(retired)
        references = _read_references(files, directory, objective_index, source_ids)
        for ref in references:
            ref_id = ref["reference"]["id"]
            _require(ref_id not in reference_ids, identifier, f"duplicate optional reference ID {ref_id}")
            reference_ids.add(ref_id)
        markdown = files.text(f"{directory}/content.md")
        try:
            blocks = parse_unit_content(directory, markdown, files.read, components,
                                        title=manifest["title"])
        except (TypeError, ValueError) as exc:
            raise CommandError(f"{directory}/content.md: {exc}") from exc
        units.append(PortableUnit(manifest, markdown, questions, keys, references, blocks))
        directions[kind] += 1
        total_questions[kind] += len(questions)
        total_marks[kind] += sum(question["points"] for question in questions)

    _require(directions == COUNTS, "chapter.json", "unexpected unit type counts")
    _require(not retired_ids & seen_ids, "chapter.json", "the package reuses a retired question ID")
    total_questions["all"] = sum(total_questions.values())
    total_marks["all"] = sum(total_marks.values())
    for kind, pair in TOTALS.items():
        stats = report["stats"].get(kind)
        _require((total_questions[kind], total_marks[kind]) == pair and isinstance(stats, dict)
                 and (stats.get("questions"), stats.get("marks")) == pair, "reports/validation-report.json",
                 f"unexpected {kind} question or mark totals")
    diagrams = sum(block.get("type") == "diagram" for unit in units for block in unit.blocks)
    simulations = sum(block.get("type") == "simulation" for unit in units for block in unit.blocks)
    for field, actual, target in (
        ("unit_count", len(units), 20), ("objectives", len(objective_index), 29),
        ("optional_original_links", len(reference_ids), 14), ("svg_count", diagrams, 22),
        ("simulation_count", simulations, 6),
    ):
        _require(actual == report.get(field) == target, "reports/validation-report.json",
                 f"unexpected {field}: read {actual}, expected {target}")
    _require(all(not text.endswith(".svg") or "/assets/" in text for text in files.names) and
             sum(text.endswith(".svg") for text in files.names) == diagrams, "ZIP", "SVG inventory mismatch")
    return PortableChapter(chapter, objectives, sources, source_register, units, specs, report, acceptance_tests, digest)


def _scaled_matching(question, key):
    # The handoff represents this selectable matching task as open text.
    prompt = question["prompt"]
    try:
        options, facilities = prompt.split("Use each letter once: ", 1)[1].split(" Facilities: ", 1)
        options = [part.strip() for part in options.rstrip(".").split("; ")]
        facilities = facilities.split(" Scoring: ", 1)[0].rstrip(".").split("; ")
        items = [f"{i}. {text.partition('. ')[2]}" for i, text in enumerate(facilities, 1)]
        pairs = key["answer"].split("; ")
        answers = [next(j for j, option in enumerate(options) if option.startswith(pair.split("-")[1] + ". "))
                   for pair in pairs]
    except (IndexError, ValueError, StopIteration) as exc:
        raise CommandError(f"{question['id']}: invalid scaled matching prompt or key") from exc
    _require(len(items) == len(options) == len(answers) and all(item.partition(". ")[2] for item in items),
             question["id"], "scaled matching dimensions do not match")
    return {
        "kind": "matching", "structured_options": options,
        "interaction": {
            "left": items, "answers": answers, "scoring_rule": "score_lookup",
            "correct_count_to_marks": key["marking_model"]["correct_count_to_marks"],
        },
    }


def lesson_question(question, key, position, revision):
    """Map a reviewed lesson question while retaining the matching teacher key."""
    kind = question["kind"]
    identifier = question["id"]
    options, answer = question["options"], key["answer"]
    options_and_keys = {}
    if kind == "mcq":
        _require(len(options) == 4 and _whole(answer, 1) and answer <= len(options),
                 identifier, "invalid MCQ option count or answer")
        options_and_keys = {f"option_{letter}": value for letter, value in zip("abcd", options)}
        options_and_keys["correct_option"] = answer
    elif kind == "short":
        variants = answer if isinstance(answer, list) else [answer]
        _require(bool(variants) and all(_text(item) and len(item.splitlines()) == 1 for item in variants),
                 identifier, "invalid short answer list")
        options_and_keys["accepted_answers"] = "\n".join(variants)
    elif kind == "matching":
        items = question.get("items")
        _require(isinstance(items, list) and all(_text(item) for item in items)
                 and isinstance(answer, dict) and set(items) == answer.keys()
                 and all(value in options for value in answer.values()), identifier, "invalid matching answer key")
        indexes = [options.index(answer[item]) for item in items]
        interaction = {"left": items, "answers": indexes}
        if question.get("repeatable_matching") or len(set(indexes)) != len(indexes):
            interaction["scoring_rule"] = "reusable_per_match"
        options_and_keys = {"structured_options": options, "interaction": interaction}
    elif kind == "cloze":
        options_and_keys = {"interaction": {"answers": answer}}
    elif kind == "ordering":
        _require(isinstance(answer, list) and all(value in options for value in answer),
                 identifier, "invalid ordering answer key")
        options_and_keys = {
            "structured_options": options,
            "interaction": {"answers": [options.index(value) for value in answer], "scoring_rule": "exact_only"},
        }
    else:
        model = key.get("marking_model")
        if isinstance(model, dict) and model.get("type") == "score_lookup":
            options_and_keys = _scaled_matching(question, key)
            kind = options_and_keys.pop("kind")
        else:
            _require(_text(answer), identifier, "invalid model answer")
            interaction = {"grading_rule": key["grading_rule"]}
            if model is not None:
                interaction["marking_model"] = model
            options_and_keys = {
                "model_answer": answer,
                "grading_criterion": "\n".join(f"{row['points']}: {row['criterion']}" for row in key["rubric"]),
                "interaction": interaction,
            }
    candidate = LessonQuestion(
        position=position, question_id=identifier, kind=kind, prompt=question["prompt"],
        points=question["points"], objective_ids=question["objective_ids"], revision=revision,
        metadata={"portable_question": question, "portable_key": key},
        **options_and_keys,
    )
    try:
        candidate.full_clean(exclude={"lesson"}, validate_unique=False, validate_constraints=False)
    except ValidationError as exc:
        raise CommandError(f"{identifier}: {exc}") from exc
    return candidate


def lesson_blocks(unit):
    blocks = list(unit.blocks)
    # Some packages place checks directly beside their worked examples.
    if any(block["type"] == "question_group" for block in blocks):
        return blocks
    default_title = {"learn": "Quick check", "practice": "Practice"}.get(unit.metadata["type"], "Mastery questions")
    question_blocks = [
        {"type": "question_group", "title": title, "question_ids": [question["id"] for question in questions]}
        for title, questions in groupby(unit.questions, key=lambda question: question.get("group") or default_title)
    ]
    if unit.metadata["type"] == "learn":
        for index, block in enumerate(blocks):
            if block["type"] == "heading" and block.get("text", "").casefold() == "quick check":
                next_heading = next((p for p in range(index + 1, len(blocks)) if blocks[p]["type"] == "heading"),
                                    len(blocks))
                for questions in question_blocks:
                    questions.pop("title")
                    questions["hide_title"] = True
                return blocks[:next_heading] + question_blocks + blocks[next_heading:]
    return blocks + question_blocks


def portable_lessons(package):
    for unit in package.units[:-1]:
        fields = unit.metadata
        lesson = Lesson(
            position=fields["position"], unit_id=fields["id"], title=fields["title"],
            lesson_type=Lesson.Type.THEORY if fields["type"] == "learn" else fields["type"],
            estimated_minutes=fields.get("study_minutes", 0), objective_ids=fields["objective_ids"],
            prerequisites=fields.get("required_units", []), content=unit.content,
            content_blocks=lesson_blocks(unit),
        )
        try:
            lesson.full_clean(exclude={"section"}, validate_unique=False, validate_constraints=False)
        except ValidationError as exc:
            raise CommandError(f"{fields['id']}: {exc}") from exc
        questions = [lesson_question(q, k, index, fields["revision"])
                     for index, (q, k) in enumerate(zip(unit.questions, unit.keys), 1)]
        yield lesson, questions
