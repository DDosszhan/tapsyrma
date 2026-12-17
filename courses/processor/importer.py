"""Import a reviewed package. No paths or executable modules are loaded from user input."""
import csv
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import json
from django.core.management.base import CommandError
from django.db import transaction

from courses.models import Course, Lesson, ProcessorArchive, ProcessorChapter, Section


# Bundles include executable, sandboxed labs. A self-signed manifest alone is not a trust root.
MANIFESTS = {10: "e8fcda96e9a01c9adac017e6595d6b03b5155614eb8579f3c00b3eca4bc4bfd3"}
TYPES = {"learn": "theory", "practice": "practice", "mastery": "mastery", "assessment": "mixed"}


def require(condition, label):
    if not condition:
        raise CommandError(label)


def read_package(path):
    path = Path(path)
    require(path.stat().st_size <= 16_000_000, "Oversize package.")
    data = path.read_bytes()
    with ZipFile(BytesIO(data)) as archive:
        files = archive.infolist()
        require(len(files) == len(set(archive.namelist())) == 701
                and sum(f.file_size for f in files) <= 20_000_000, "Unexpected package size or duplicate paths.")
        raw = archive.read("manifest.sha256")
        fingerprint = sha256(raw).hexdigest()
        require(fingerprint in MANIFESTS.values(), "Unreviewed package manifest. No content imported.")
        entries = {line[68:]: line[:64] for line in raw.decode().splitlines()}
        require(set(entries) == set(archive.namelist()) - {"manifest.sha256"}, "Manifest inventory mismatch.")
        for name, digest in entries.items():
            require(sha256(archive.read(name)).hexdigest() == digest, f"Hash mismatch: {name}")

        def read(name):
            return json.loads(archive.read(name).decode("utf-8-sig"))

        meta = read("chapter.json")
        require(MANIFESTS.get(meta["revision"]) == fingerprint, "Unexpected package revision.")
        objectives = list(csv.DictReader(archive.read("teacher/objective-summary.csv").decode("utf-8-sig").splitlines()))
        objective_ids = {row["objective"] for row in objectives}
        require(len(objective_ids) == 63, "Unexpected objective coverage.")
        config = read("teacher/assessment-39.json")
        units, ids, diagrams = [], set(), set()
        for i in range(1, 41):
            pos = min(i, 39)
            form = ("A" if i == 39 else "B") if i >= 39 else ""
            path = f"units/{pos:02d}"
            key_path = f"teacher/{path}"
            if form:
                spec = config["forms"][form]
                path = spec["metadata"].rsplit("/", 1)[0]
                key_path = spec["keys"].rsplit("/", 1)[0]
            unit = read(path + "/unit.json")
            questions = read(path + "/questions.json")
            keys = read(key_path + "/teacher-keys.json")
            blocks = read(path + "/content-blocks.json")
            index = meta["units"][pos - 1]
            require(index["id"] == unit["id"] == f"9618-4-u{pos:02d}" and pos == unit["position"]
                    and index["type"] == unit["type"] and unit["type"] in TYPES, "Unexpected unit order.")
            require(all(b["type"] in ("markdown", "diagram", "heading", "reveal") for b in blocks),
                    "Unsupported block.")
            require([q["id"] for q in questions] == [k["id"] for k in keys]
                    and sum(q["points"] for q in questions) == unit["marks"], "Invalid group inventory.")
            for q, key in zip(questions, keys):
                require(q["id"] not in ids and q["points"] == len(q["parts"])
                        and [p["id"] for p in q["parts"]] == [p["id"] for p in key["parts"]], "Invalid task.")
                ids.add(q["id"])
                for p in q["parts"]:
                    require(p["id"] not in ids and p["points"] == 1
                            and p["objective_id"] in objective_ids, "Invalid part.")
                    ids.add(p["id"])
            for image in unit["images"]:
                require(image["alt"] and path + "/" + image["file"] in entries, "Missing diagram.")
                diagrams.add(image["slug"])
            extras, extra_keys = [], []
            if unit["type"] == "practice":
                extras = read(path + "/extras.json")
                extra_keys = read(key_path + "/extras-keys.json")
                require([q["id"] for q in extras] == [k["id"] for k in extra_keys], "Invalid retrieval set.")
            units.append(dict(position=pos, form=form, path=path, meta=unit, questions=questions, keys=keys,
                              blocks=blocks, extras=extras, extra_keys=extra_keys))
        retake = units.pop()
        require(len(diagrams) == 56 and sum(len(u["questions"]) for u in units) == 177
                and sum(u["meta"]["marks"] for u in units) == 492
                and sum(len(u["extras"]) for u in units) == 68 and retake["meta"]["marks"] == 45,
                "Chapter totals mismatch.")
        return data, dict(meta=meta, units=units, retake=retake, objectives=objectives, assessment=config)


@transaction.atomic
def install(course_id, data, payload, *, apply):
    course = Course.objects.select_for_update().filter(pk=course_id, grade=10, subject__iexact="Computer Science").first()
    require(course and ("9618" in course.title or course.sections.filter(
        position=5, parent=None, lessons__unit_id="9618-5-u01").exists()), "Select an AS 9618 Grade 10 course by ID.")
    section = Section.objects.select_for_update().filter(course=course, parent=None, position=4).first()
    meta = payload["meta"]
    digest = sha256(data).hexdigest()
    if section:
        current = section.processor_versions.filter(active=True).first()
        require(current and not section.published and not section.assessment_id,
                "Position 4 is occupied by a published or unrelated chapter.")
        if current.revision == meta["revision"]:
            require(current.payload == payload and current.archive.content == data,
                    "Existing version differs. Supply a newly reviewed revision.")
            require(list(section.lessons.values_list("unit_id", flat=True)) ==
                    [unit["meta"]["id"] for unit in payload["units"]], "Lesson index drift.")
            return current, False
        require(current.revision < meta["revision"] and not current.processordraft_set.exists(),
                "Refusing downgrade or revision change with open drafts.")
        require(not section.lessons.filter(progress__isnull=False).exists(),
                "Stage a new revision separately for learners with existing progress.")
        current.active = False
        current.save(update_fields=["active"])
    else:
        section = Section.objects.create(course=course, position=4, title=meta["chapter_title"], published=False)
    # Build the lesson index before activation. Once the revision is active,
    # the legacy editor cannot change the index or attach individual questions.
    for row in payload["units"]:
        unit = row["meta"]
        Lesson.objects.update_or_create(
            section=section, unit_id=unit["id"], defaults={
                "title": unit["title"], "position": row["position"], "lesson_type": TYPES[unit["type"]],
                "objective_ids": unit["objective_ids"], "prerequisites": unit["prerequisites"],
            })
    chapter = ProcessorChapter.objects.create(section=section, revision=meta["revision"], payload=payload, sha256=digest)
    ProcessorArchive.objects.create(chapter=chapter, content=data)
    if not apply:
        transaction.set_rollback(True)
    return chapter, True
