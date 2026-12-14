"""Adapter for the reviewed IGCSE 0478 Software handoff. Nothing is extracted or executed."""
import hashlib
import re

from .chapter_media import parse_unit_content
from .igcse_questions import adapt_questions, verify_grading_cases
from .portable_chapter import PortableChapter, PortableUnit, _index, _require, _safe_https, read_chapter_zip

ROOT = "igcse-ch04-final/"
CHAPTER = "IG0478-C04"
VERSION = "2026-12-14-final08"
MANIFEST_SHA256 = "ea3ebe32fcd911ee9b0a11cf1e188efb8b7dd9867f0f2a7a29e7f879c077c486"
ORDER = "L01 P01 L02 P02 L03 P03 L04 P04 M01 L05 P05 L06 P06 L07 P07 M02 M03 A01".split()
MARKER = re.compile(r"(?m)^\{\{(check|simulation):([A-Za-z0-9-]+)\}\}[ \t]*$")


def read_igcse_software(path):
    return read_chapter_zip(path, _read, root=ROOT, file_limit=300)


def _verify_inventory(files):
    # Pin the reviewed manifest, not the container's compression or timestamps.
    manifest = files.read("manifest.sha256")
    _require(hashlib.sha256(manifest).hexdigest() == MANIFEST_SHA256, CHAPTER, "unrecognised release manifest")
    entries = {name: digest for digest, name in (line.split("  ", 1) for line in manifest.decode().splitlines())}
    _require(set(entries) == files.names - {"manifest.sha256"}, CHAPTER, "archive inventory mismatch")
    for name, expected in entries.items():
        _require(hashlib.sha256(files.read(name)).hexdigest() == expected, name, "checksum mismatch")


def _content(files, unit, markdown, questions, specs):
    """Keep quick checks in their authored positions and use the supplied static diagrams."""
    uid = unit["id"]
    directory = f"units/{uid}"
    blocks, checks, simulations = [], [], []

    def append_text(text):
        try:
            blocks.extend(parse_unit_content(directory, text, files.read, {}, title=unit["title"]))
        except ValueError as exc:
            _require(False, uid, str(exc))

    offset = 0
    for match in MARKER.finditer(markdown):
        append_text(markdown[offset:match.start()])
        offset = match.end()
        kind, identifier = match.groups()
        if kind == "check":
            checks.append(identifier)
            if not blocks or blocks[-1]["type"] != "question_group":
                blocks.append({"type": "question_group", "question_ids": [], "hide_title": True})
            blocks[-1]["question_ids"].append(identifier)
        else:
            simulations.append(identifier)
            spec = specs[identifier]
            fallback = spec["static_svg_fallback"]
            paths = fallback if isinstance(fallback, list) else [fallback]
            # Each fallback already appears in the theory. Do not duplicate an SVG or its DOM id.
            diagrams = {f"{directory}/assets/{b['asset']}.svg": b for b in blocks if b["type"] == "diagram"}
            _require(spec["unit"] == uid and set(paths) <= diagrams.keys(), uid, "missing simulation diagram")
            blocks.append({
                "type": "paragraph", "portable": True,
                "text": f"**{identifier} · {spec['title']}** — Static version. Use the diagrams above to trace the steps below.",
                "simulation_id": identifier,
                "fallback_assets": [diagrams[path]["asset"] for path in paths],
            })
    append_text(markdown[offset:])
    if checks or uid.startswith("L"):
        _require(checks == [q["id"] for q in questions], uid, "question markers differ from the question order")
    _require(simulations == unit.get("simulation_ids", []), uid, "simulation markers differ from the unit")
    assets = [f"assets/{b['asset']}.svg" for b in blocks if b["type"] == "diagram"]
    _require(sorted(assets) == sorted(unit["assets"]), uid, "unit diagram inventory mismatch")
    return blocks


def _read(files, digest):
    _verify_inventory(files)
    manifest = files.json("chapter.json")
    _require(manifest["id"] == CHAPTER and manifest["version"] == VERSION and
             [unit["id"] for unit in manifest["units"]] == ORDER, CHAPTER, "unexpected chapter or unit order")
    objectives = [{**row, "title": row["objective"]} for row in files.json("objectives.json")]
    objective_ids = set(_index(objectives, "objectives"))
    policy = files.json("private-policy/attempt-policy.json")
    specs = {entry["id"]: files.json(entry["specification"]) for entry in files.json("simulations/index.json")}
    projections = {row["unit_id"]: row for row in files.json("private-policy/import-manifest.json")}
    units, marks, diagrams = [], {}, 0
    practice_ids = set()
    for position, raw in enumerate(manifest["units"], 1):
        uid = raw["id"]
        directory = f"units/{uid}"
        _require(files.json(f"{directory}/unit.json") == raw and raw["sequence"] == position,
                 uid, "unit manifest mismatch")
        markdown = files.text(f"{directory}/content.md")
        original = files.json(f"{directory}/questions.json")
        keys = files.json(f"{directory}/teacher-keys.json")
        _require(len(original) == len(keys) == raw["question_count"] and
                 sum(q["max_marks"] for q in original) == raw["max_marks"], uid, "question totals differ")
        _require({f"{directory}/{asset}" for asset in raw["assets"]} == set(projections[uid]["public_assets"]),
                 uid, "asset projection mismatch")
        for q, key in zip(original, keys):
            qid = q["id"]
            _require(q["unit_id"] == uid and qid == key["question_id"] and qid.startswith(f"{CHAPTER}-{uid}-")
                     and qid not in marks and q["objective_ids"] and set(q["objective_ids"]) <= objective_ids,
                     uid, "invalid question identity or objective")
            marks[qid] = q["max_marks"]
            if raw["type"] == "PRACTICE":
                practice_ids.update(q["objective_ids"])
        questions, teacher_keys = adapt_questions(original, keys)
        blocks = _content(files, raw, markdown, questions, specs)
        diagrams += len(raw["assets"])
        metadata = {
            "id": uid, "chapter_id": CHAPTER, "position": position, "type": raw["type"].lower(),
            "title": raw["title"], "revision": 8, "content_version": VERSION, "topic": raw["topic"],
            "objective_ids": raw["objective_ids"], "marks": raw["max_marks"], "question_count": len(questions),
            "required_units": policy["mastery"]["required_units"].get(uid, []),
            "study_minutes": raw.get("estimated_minutes", policy["mastery"]["recommended_minutes_by_unit"].get(uid, 0)),
            "untimed": raw["time_limit_minutes"] is None,
        }
        if uid == "A01":
            _require(raw["time_limit_minutes"] == 50 and policy["assessment"]["duration_seconds"] == 3000,
                     uid, "assessment duration mismatch")
            metadata.update(separate_exam=True, suggested_minutes=50, feedback_policy="after_teacher_release",
                            attempt_policy="one_attempt")
        else:
            _require(metadata["untimed"], uid, "unexpected lesson timer")
        units.append(PortableUnit(metadata, markdown, questions, teacher_keys, [], blocks))

    _require(len(marks) == 178 and sum(marks.values()) == 354 and "IG0478-C04-M01-Q09" not in marks
             and practice_ids == objective_ids and len(objective_ids) == 41 and diagrams == 29
             and len(specs) == 4, CHAPTER, "unexpected release counts or retired ID")
    sources = files.json("research/allocated-catalogue.json")
    register = files.json("research/reverified-sources.json")
    used = [row["final_used_by"] for row in register if row["final_used_by"]]
    _require(len(used) == 87 and set(used) <= marks.keys()
             and all(_safe_https(row[field]) for row in register for field in ("qp_url", "ms_url")),
             CHAPTER, "source mapping mismatch")
    cases = files.json("reports/grading-acceptance-tests.json")
    report = files.json("reports/validation-report.json")
    report["local_checks"] = verify_grading_cases(units, cases)
    # Stored only on the teacher-side PortableChapterSource. No source is approved for learners.
    chapter = {**manifest, "chapter": 4, "grade": 9, "subject": "Computer Science",
               "chapter_title": "4. Software", "attempt_policy": policy,
               "mastery_policy": files.json("private-policy/mastery-policy.json"),
               "assessment_blueprint": files.json("assessment-blueprint.json")}
    return PortableChapter(chapter, objectives, sources, register, units, specs, report, cases, digest)
