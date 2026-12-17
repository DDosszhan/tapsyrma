"""Read-only evidence for one revision of Processor Fundamentals.

Learning, practice and independent evidence have different meanings. Never add
them into one grade or turn unsubmitted, unreviewed or unsampled work into zero.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby

from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from courses.models import Lesson, LessonProgress, ProcessorAttempt, ProcessorExtra
from .access import released


ACTIVITIES = {
    "learn": ("Learn", "learn_checks"),
    "practice": ("Practice", "practice_marks"),
    "mastery": ("Mastery", "independent_mastery_marks"),
    "A": ("Assessment A", "form_A"),
    "B": ("Retake B", "retake_B"),
}
DOMAINS = {"CPU": "Processor architecture", "ASM": "Assembly language", "BIT": "Bit manipulation"}


@dataclass(frozen=True)
class PracticeResult:
    score: int | None
    full_credit_date: date | None


def practice_results(units, attempts):
    """Best reviewed score per task, using current decisions, never provisional marks."""
    needed = {unit["position"]: {task["id"] for task in unit["questions"]}
              for unit in units if unit["meta"]["type"] == "practice"}
    best, passed = defaultdict(dict), defaultdict(dict)
    for attempt in attempts:
        pos, task = attempt.position, attempt.task
        if task not in needed.get(pos, ()):
            continue
        score = attempt.score
        if score is None:
            continue
        best[pos][task] = max(best[pos].get(task, 0), score)
        if score == attempt.points:
            dates = passed[pos]
            dates[task] = min(dates.get(task, attempt.submitted_at), attempt.submitted_at)
    return {
        pos: PracticeResult(
            score=sum(best[pos].values()) if best[pos].keys() == tasks else None,
            full_credit_date=timezone.localdate(max(passed[pos].values())) if passed[pos].keys() == tasks else None,
        ) for pos, tasks in needed.items() if tasks
    }


def practice_attempts(chapter, student):
    positions = [unit["position"] for unit in chapter.payload["units"] if unit["meta"]["type"] == "practice"]
    return ProcessorAttempt.objects.filter(
        chapter=chapter, student=student, position__in=positions,
    ).only("position", "task", "marks", "points", "submitted_at")


def practice_needing_revision(student):
    """Historical grants that should be omitted from the shared course counters."""
    if student.grade != 10:
        return set()
    # Only a correction can invalidate an earlier full-credit task. Check all
    # retries of those tasks without loading any chapter payloads or answers.
    reviewed = ProcessorAttempt.objects.filter(
        student=student, chapter_id=OuterRef("chapter_id"), position=OuterRef("position"),
        task=OuterRef("task"), decisions__isnull=False,
    )
    attempts = ProcessorAttempt.objects.filter(
        Exists(reviewed), student=student, chapter__active=True, chapter__section__published=True,
        chapter__section__lessons__position=F("position"),
        chapter__section__lessons__lesson_type=Lesson.Type.PRACTICE,
        chapter__section__lessons__progress__student=student,
        chapter__section__lessons__progress__completed_at__isnull=False,
    ).annotate(progress_id=F("chapter__section__lessons__progress__pk")).only("task", "marks", "points")
    seen, passed = set(), set()
    for attempt in attempts:
        key = (attempt.progress_id, attempt.task)
        seen.add(key)
        if attempt.score == attempt.points:
            passed.add(key)
    return {pk for pk, task in seen - passed}


def _schedule(chapter, student, attempts=None):
    units = chapter.payload["units"]
    results = practice_results(units, practice_attempts(chapter, student) if attempts is None else attempts)
    # Use first full-credit submissions only for records without a historical
    # confirmation. A later correction or retry must not cancel or shift recall.
    completed = {pos: row.full_credit_date for pos, row in results.items() if row.full_credit_date}
    confirmations = LessonProgress.objects.filter(
        student=student, lesson__section_id=chapter.section_id,
        lesson__position__in=results, completed_at__isnull=False,
    ).values_list("lesson__position", "completed_at")
    for position, confirmed_at in confirmations:
        completed[position] = timezone.localdate(confirmed_at)
    for unit in units:
        if unit["position"] not in completed:
            continue
        for item in unit["extras"]:
            offset = item["suggested_day_offset"]
            yield unit, item, completed[unit["position"]] + timedelta(days=offset or 0)


def extra_available(chapter, student, extra_id):
    """Check eligibility on POST, even when the learner bypasses the revision page."""
    today = timezone.localdate()
    if not any(item["id"] == extra_id and date <= today for _, item, date in _schedule(chapter, student)):
        return False
    return not ProcessorExtra.objects.filter(chapter=chapter, student=student, extra_id=extra_id).exists()


def due_count(chapter, student, attempts=None):
    done = set(ProcessorExtra.objects.filter(chapter=chapter, student=student).values_list("extra_id", flat=True))
    today = timezone.localdate()
    return sum(item["tier"] == "retrieval" and date <= today and item["id"] not in done
               for _, item, date in _schedule(chapter, student, attempts))


def revision(chapter, student):
    """Materialise a queue at request time, without cron, enrolment or notifications."""
    saved = {row.extra_id: row for row in ProcessorExtra.objects.filter(chapter=chapter, student=student)}
    skills = {row["objective"]: row["skill"] for row in chapter.payload["objectives"]}
    queues = {"due": [], "future": [], "challenges": [], "done": []}
    today = timezone.localdate()
    for unit, item, date in _schedule(chapter, student):
        code = item["id"]
        entry = {
            "id": code, "title": unit["meta"]["title"], "position": unit["position"],
            "topics": [skills[oid] for oid in item["objective_ids"]], "due_date": date,
            "offset": item["suggested_day_offset"],
        }
        if date > today:
            queues["future"].append(entry)
            continue
        entry["prompt"] = item["prompt"]
        if code in saved:
            # Only this learner's completed, unscored activity has a worked example.
            key = next(key for key in unit["extra_keys"] if key["id"] == code)
            entry.update(response=saved[code].response, submitted_at=saved[code].submitted_at,
                         worked=key["model_answer"], check=key["success_criteria"])
            queues["done"].append(entry)
        elif item["tier"] == "retrieval":
            queues["due"].append(entry)
        else:
            queues["challenges"].append(entry)
    for name in ("future", "due"):
        queues[name].sort(key=lambda item: (item["due_date"], item["position"]))
    queues["done"].sort(key=lambda item: item["submitted_at"], reverse=True)
    return {**queues, "due_count": len(queues["due"])}


@dataclass
class _Evidence:
    first: int = 0
    latest: int = 0
    possible: int = 0
    hints: int = 0
    carried: int = 0

    def record(self, first, latest, part_id):
        self.first += first.marks[part_id]["score"]
        self.latest += latest.marks[part_id]["score"]
        self.possible += 1
        self.hints += part_id in first.hints
        self.carried += bool(latest.marks[part_id].get("carried"))

    @property
    def missed(self):
        return self.possible - self.latest

    @property
    def comparison(self):
        if not self.possible:
            return "—"
        return f"{self.first}/{self.possible} → {self.latest}/{self.possible}"


def _index(units):
    return {part["id"]: part for unit in units for task in unit["questions"] for part in task["parts"]}


def _graded_pairs(attempts):
    """Compare like with like. Pending retries leave the last graded result visible."""
    by_task = defaultdict(list)
    for attempt in attempts:
        if attempt.completed:
            by_task[attempt.position, attempt.form, attempt.task].append(attempt)
    for group in by_task.values():
        if group[0].number == 1:
            yield group[0], group[-1]


def _activity(unit):
    return unit["form"] if unit["position"] == 39 else unit["meta"]["type"]


def _objectives(chapter, evidence, activities):
    groups = defaultdict(list)
    for definition in chapter.payload["objectives"]:
        code = definition["objective"]
        cells = []
        for key in activities:
            label, field = ACTIVITIES[key]
            cells.append({"label": label, "planned": int(definition[field]), "marks": evidence[code, key]})
        groups[DOMAINS[code[:3]]].append({"name": definition["skill"], "cells": cells})
    return [{"title": name, "rows": rows} for name, rows in groups.items()]


def _focus(code, evidence):
    """A stronger, fully correct result supersedes an earlier gap for revision only."""
    for activity in reversed(ACTIVITIES):
        marks = evidence.get((code, activity))
        if marks and marks.possible:
            return activity if marks.missed else None


def _recommendations(chapter, evidence, seen, missed):
    """Prefer independent evidence, then link directly to the relevant unlocked exercise."""
    questions = {}
    for unit in chapter.payload["units"]:
        if unit["position"] in seen and unit["meta"]["type"] in ("learn", "practice"):
            for task in unit["questions"]:
                for part in task["parts"]:
                    key = (unit["position"], part["objective_id"])
                    if key not in questions or part["id"] in missed:
                        questions[key] = task["position"]
    topics = []
    for definition in chapter.payload["objectives"]:
        code = definition["objective"]
        activity = _focus(code, evidence)
        if not activity:
            continue
        practice = int(definition["practice_unit"])
        # A learner who has only reached the Learn unit may still have locked Practice.
        target = practice if practice in seen else int(definition["learn_unit"])
        if target not in seen:
            continue
        topics.append({
            "name": definition["skill"], "target": target, "source": ACTIVITIES[activity][0],
            "question": questions.get((target, code)),
            "label": "Practise" if target == practice else "Revisit",
            "priority": list(ACTIVITIES).index(activity), "missed": evidence[code, activity].missed,
        })
    return sorted(topics, key=lambda row: (-row["priority"], -row["missed"], row["name"]))[:4]


def analytics(chapter, student):
    submissions = ProcessorAttempt.objects.filter(chapter=chapter, student=student)
    if not released(chapter, student):
        submissions = submissions.exclude(position=39)
    attempts = list(submissions.defer("responses", "scratch", "automatic_marks").order_by("number", "pk"))
    forms = {a.form for a in attempts if a.position == 39 and a.completed}
    units = [u for u in chapter.payload["units"] if u["position"] != 39 or "A" in forms]
    if "B" in forms:
        units.append(chapter.payload["retake"])
    by_unit = {(u["position"], u["form"]): u for u in units}
    parts = _index(units)
    totals = defaultdict(_Evidence)
    evidence = defaultdict(_Evidence)
    coverage = Counter()
    retries = Counter()
    missed = set()
    for unit in units:
        coverage[_activity(unit)] += unit["meta"]["marks"]
    for first, latest in _graded_pairs(attempts):
        activity = _activity(by_unit[first.position, first.form])
        retries[activity] += latest.number - 1
        for part_id in first.marks:
            code = parts[part_id]["objective_id"]
            evidence[code, activity].record(first, latest, part_id)
            totals[activity].record(first, latest, part_id)
            if latest.marks[part_id]["score"] == 0:
                missed.add(part_id)
    return {
        "activities": [{"name": ACTIVITIES[key][0], "marks": totals[key], "planned": coverage[key],
                        "retries": retries[key]} for key in coverage],
        "domains": _objectives(chapter, evidence, coverage),
        "pending": sum(not a.completed for a in attempts if a.position != 39),
        "recommendations": _recommendations(chapter, evidence, {a.position for a in attempts}, missed),
        "due_count": due_count(chapter, student, attempts),
    }


def _misconceptions(units, skills, counts, choices):
    """Use authored prompts and option labels, never a learner's text as a class example."""
    rows = []
    for unit in units:
        keys = {part["id"]: part for task in unit["keys"] for part in task["parts"]}
        for task in unit["questions"]:
            for part in task["parts"]:
                pid = part["id"]
                stats = counts[pid]
                if not stats["missed"]:
                    continue
                key = keys[pid]
                # The private teaching cue is a hypothesis. Only recorded distractor
                # choices justify reporting which specific answer was common.
                common = choices[pid].most_common(1)
                options = {option["id"]: option["text"] for option in part.get("options", [])}
                rows.append({
                    "position": unit["position"], "number": task["position"], "part": part["position"],
                    "title": skills[part["objective_id"]], "prompt": part["prompt"],
                    "check": key.get("do_not_credit") or key.get("feedback"),
                    "option": options.get(common[0][0]) if common else None,
                    "frequency": common[0][1] if common else 0,
                    "missed": stats["missed"], "seen": stats["seen"], "blank": stats["blank"],
                    "recovered": stats["recovered"],
                })
    return sorted(rows, key=lambda row: (-row["missed"], row["seen"], row["position"]))


def insights(chapter):
    """Compare distinct first responses with the latest reviewed work, without exam results."""
    units = [unit for unit in chapter.payload["units"] if unit["position"] < 39]
    activities = {unit["position"]: _activity(unit) for unit in units}
    categories = list(dict.fromkeys(activities.values()))
    skills = {row["objective"]: row["skill"] for row in chapter.payload["objectives"]}
    parts = _index(units)
    cohort = ProcessorAttempt.objects.filter(
        chapter=chapter, student__grade=chapter.section.course.grade, student__user__is_active=True,
        student__anonymized_at__isnull=True, position__lt=39,
    ).select_related("student").defer("scratch", "automatic_marks").order_by("student_id", "number", "pk")
    counts, choices = defaultdict(Counter), defaultdict(Counter)
    evidence = defaultdict(_Evidence)
    students = []
    # Stream one pupil at a time rather than retaining the class's response blobs.
    for _, group in groupby(cohort.iterator(chunk_size=100), key=lambda row: row.student_id):
        attempts = list(group)
        results = defaultdict(_Evidence)
        individual = defaultdict(_Evidence)
        for first, latest in _graded_pairs(attempts):
            activity = activities[first.position]
            for pid, mark in first.marks.items():
                part = parts[pid]
                code = part["objective_id"]
                evidence[code, activity].record(first, latest, pid)
                results[activity].record(first, latest, pid)
                individual[code, activity].record(first, latest, pid)
                counts[pid]["seen"] += 1
                if mark["score"]:
                    continue
                counts[pid]["missed"] += 1
                counts[pid]["recovered"] += latest.marks[pid]["score"]
                field = pid.split(":")[0] if part["kind"] == "table" else pid
                value = first.responses.get(field)
                if not value or isinstance(value, str) and not value.strip():
                    counts[pid]["blank"] += 1
                elif part["kind"] == "mcq":
                    choices[pid][value] += 1
        focus = Counter()
        for code in skills:
            activity = _focus(code, individual)
            if activity:
                focus[code] = individual[code, activity].missed
        students.append({
            "name": attempts[0].student.name,
            "results": [{"label": ACTIVITIES[key][0], "marks": results[key]} for key in categories],
            "pending": sum(not a.completed for a in attempts),
            "focus": [skills[code] for code, _ in focus.most_common(3)],
        })
    return {
        "students": sorted(students, key=lambda row: row["name"].casefold()),
        "activities": [{"name": ACTIVITIES[key][0]} for key in categories],
        "domains": _objectives(chapter, evidence, categories),
        "patterns": _misconceptions(units, skills, counts, choices),
    }
