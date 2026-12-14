"""Server-side projection of the 0478 Chapter 4 question and teacher-key files."""

import json

from django.core.management.base import CommandError
from django.http import QueryDict

from question_engine.grading import grade_single_choice, grade_structured
from question_engine.interactions import normalize_text_entry, read_structured_answer
from question_engine.marking import score_marking_model, validate_marking_model

from .portable_chapter import _index, _require, _text, _whole, lesson_question


# Short answers in this package include linked explanations, distinct examples
# and partial marks. Tapsyrma's exact-string short-answer mode cannot grade them.
KINDS = {"single_choice": "mcq", "matching": "matching", "fill_in_blanks": "cloze",
         "short_answer": "open", "open_ended": "open"}
OPEN_RULES = {"independent", "paired", "category_limited", "any_n", "position_matching",
              "any_distinct_up_to_max", "alternative_route", "paired_mechanism_and_effect"}


def _texts(values):
    return isinstance(values, list) and all(_text(value) for value in values)


def _bank_model(partial, ids, points):
    """Convert stable criterion IDs to indexes only at the engine boundary."""
    groups = []
    dependencies = []
    for name, group in partial["groups"].items():
        indexes = [ids.index(item) for item in group["criteria"]]
        groups.append({"id": name, "criterion_indexes": indexes, "cap": group["cap"]})
        for item, required in group.get("requires", {}).items():
            if item not in group["criteria"] or not _texts(required):
                raise ValueError("Invalid prerequisite.")
            dependencies.append({"criterion_index": ids.index(item),
                                 "requires": [ids.index(other) for other in required]})
    model = {"type": "category_caps", "overall_cap": points, "groups": groups}
    if dependencies:
        model.update(dependencies=dependencies, dependency_basis="evidence")
    return model


def _prose_marking(partial, ids, rubric, points):
    rule = partial["rule"]
    if rule not in OPEN_RULES:
        raise ValueError("Unsupported marking rule.")
    if rule in {"paired", "paired_mechanism_and_effect"} and len(ids) > 1:
        # Use the existing paired grader, including its duplicate-claim guard,
        # only when the ordered dependencies really are one-to-one pairs.
        pairs = list(partial["groups"].values())
        if len(ids) != 2 * len(pairs):
            raise ValueError("Invalid paired criterion count.")
        for index, pair in enumerate(pairs):
            name, explanation = ids[2 * index:2 * index + 2]
            if pair != {"criteria": [name, explanation], "cap": 2, "requires": {explanation: [name]}}:
                raise ValueError("Invalid paired criteria.")
        return rubric, {"type": "paired", "pairs": len(pairs), "marks_per_pair": 2,
                        "explanation_requires_benefit": True}
    if rule == "alternative_route":
        # Each route uses the same four reason slots. Give each route its own
        # indexes so the common grader rejects evidence drawn from both routes.
        routes = partial["routes"]
        if not (_texts(routes) and partial["choice_marks"] == 0
                and partial["all_credited_points_must_support_chosen_route"] is True):
            raise ValueError("Unsupported alternative routes.")
        model = {"type": "alternative_routes", "overall_cap": points, "routes": []}
        rows = []
        for route in routes:
            indexes = list(range(len(rows), len(rows) + len(rubric)))
            rows.extend({**row, "criterion": f"{route}: {row['criterion']}"} for row in rubric)
            model["routes"].append({"id": route, "criterion_indexes": indexes, "cap": points})
        return rows, model
    if "category_maximum" in partial:
        # P05-Q02 has two interchangeable slots, with only one example eligible.
        # Use the authored category bank to make the example cap enforceable.
        categories = partial["accepted_point_categories"]
        if not (_texts(categories) and partial["category_maximum"] == {"valid_example": 1}
                and "valid_example" in categories and len(set(categories)) == len(categories)):
            raise ValueError("Unsupported point categories.")
        rubric = [{"criterion": item.replace("_", " "), "points": 1} for item in categories]
        return rubric, {"type": "category_caps", "overall_cap": points, "groups": [
            {"id": item, "criterion_indexes": [i], "cap": 1} for i, item in enumerate(categories)
        ]}
    if "comparison_sides" in partial:
        sides = partial["comparison_sides"]
        if set(sides) != set(ids):
            raise ValueError("Invalid comparison sides.")
        return rubric, {
            "type": "category_caps", "overall_cap": points,
            "groups": [{"id": "comparison", "criterion_indexes": list(range(len(ids))), "cap": points}],
            "single_side_cap": {"sides": [sides[item] for item in ids],
                                "cap": partial["cap_if_only_one_translator"]},
        }
    if "groups" in partial:
        return rubric, _bank_model(partial, ids, points)
    if "dependencies" in partial or "pairs" in partial or "category_caps" in partial:
        raise ValueError("Missing groups for dependent marks.")
    return rubric, None


def _blanks(question, teacher, data, key):
    identifier = question["id"]
    blanks = _index(question["blanks"], identifier)
    bank = question["word_bank"]
    correct = teacher["correct_answer"]
    partial = teacher["partial_marking"]
    alternatives = partial["blank_alternatives"]
    _require(partial["rule"] == "per_blank" and partial["case_insensitive"] is True
             and partial["word_bank_reuse_allowed"] is False and _texts(bank)
             and len(blanks) == question["max_marks"] and blanks.keys() == correct.keys()
             and alternatives.keys() <= blanks.keys() and all(value in bank for value in correct.values())
             and len(set(correct.values())) == len(blanks), identifier, "invalid word bank or blank IDs")
    parts = [question["prompt"], "Word bank: " + " · ".join(bank)]
    answers = []
    used = set()
    for number, (item, blank) in enumerate(blanks.items(), 1):
        extra = alternatives.get(item, [])
        _require(_text(blank["label"]) and _texts(extra), identifier, "invalid blank or alternatives")
        parts.append(f"{item}. {blank['label']} [[{number}]]")
        # The key repeats one canonical term as an alternative. Disallow the
        # same normalized term in different slots but credit it once in its own.
        accepted = {}
        for value in [correct[item], *extra]:
            accepted.setdefault(normalize_text_entry(value, "cloze"), value)
        _require(not used.intersection(accepted), identifier, "a word can score in more than one blank")
        used.update(accepted)
        answers.append(list(accepted.values()))
    data["prompt"] = "\n\n".join(parts)
    key["answer"] = answers


def _adapt(question, teacher):
    identifier = question["id"]
    kind = KINDS[question["type"]]
    points = question["max_marks"]
    partial = teacher["partial_marking"]
    criteria = _index(teacher["marking_criteria"], identifier)
    alternatives = teacher["accepted_alternatives"]
    refs = teacher["verified_source_references"]
    _require(_whole(points, 1) and _whole(partial["max_marks"], 1) and partial["max_marks"] == points
             and partial["whole_marks_only"] is True and partial["deduplicate_equivalent_points"] is True
             and _text(question["prompt"]) and _text(question["unit_id"])
             and _texts(question["objective_ids"]) and question["objective_ids"]
             and _text(teacher["explanatory_feedback"]) and _texts(alternatives)
             and isinstance(refs, list) and all(_text(ref["source_id"]) for ref in refs)
             and teacher["source_type"] == question["source_type"]
             and criteria and all(_whole(c["marks"], 1) and _text(c["description"]) for c in criteria.values()),
             identifier, "invalid marks, criteria, references or question fields")
    rubric = [{"criterion": row["description"], "points": row["marks"]} for row in criteria.values()]
    data = {
        "id": identifier, "unit_id": question["unit_id"], "kind": kind, "points": points,
        "prompt": question["prompt"], "options": [], "objective_ids": question["objective_ids"],
        "difficulty": question["difficulty"], "command_word": question["command_word"],
        "source_refs": [ref["source_id"] for ref in refs], "original": question,
        "hint": teacher["hint"] if question["unit_id"].startswith(("L", "P")) else "",
    }
    _require(isinstance(data["hint"], str), identifier, "invalid hint")
    if question["unit_id"] == "A01":
        data["group"] = "Assessment"
    key = {
        "id": identifier, "original": teacher, "answer": teacher["correct_answer"], "rubric": rubric,
        "feedback": teacher["explanatory_feedback"],
    }
    if kind == "mcq":
        options = _index(question["options"], identifier)
        data["option_ids"] = list(options)
        data["options"] = [option["text"] for option in options.values()]
        _require(len(options) == 4 and _texts(data["options"]) and key["answer"] in options
                 and len(set(data["options"])) == 4 and points == len(criteria) == 1
                 and partial["rule"] == "independent"
                 and options[key["answer"]]["text"] == teacher["answer_option_text"] == teacher["model_answer"],
                 identifier, "inconsistent choice or option ID")
        key["answer"] = list(options).index(key["answer"]) + 1
    elif kind == "matching":
        left, right = question["left_items"], question["right_items"]
        _require(_texts(left) and _texts(right) and points == len(left) == len(criteria)
                 and partial["rule"] in ("independent", "one_mark_per_correct_pair")
                 and partial.get("wrong_pair_penalty", 0) == 0 and isinstance(key["answer"], dict)
                 and set(left) == key["answer"].keys() and all(value in right for value in key["answer"].values()),
                 identifier, "invalid matching question")
        # P03-Q03 explicitly accepts a repeated choice without losing other marks.
        data.update(items=left, options=right, repeatable_matching=True)
    elif kind == "cloze":
        _blanks(question, teacher, data, key)
    else:
        _require(_text(teacher["model_answer"]) and key["answer"] == teacher["model_answer"],
                 identifier, "inconsistent model answer")
        key["rubric"], model = _prose_marking(partial, list(criteria), rubric, points)
        validate_marking_model(model, key["rubric"], points)
        if model is not None:
            key["marking_model"] = model
    # Keep provenance and the untouched teacher contract in private metadata.
    # Send the original slot definitions when the scoring bank expands them.
    guidance = {"partial_marking": partial, "accepted_alternatives": alternatives}
    if len(key["rubric"]) == len(criteria):
        guidance["criterion_ids"] = list(criteria)
    else:
        guidance["original_criteria"] = teacher["marking_criteria"]
    key["grading_rule"] = json.dumps(guidance, ensure_ascii=False)
    return data, key


def adapt_questions(questions, keys):
    """Join by ID without trusting key order or changing the student-facing order."""
    indexed = _index(questions, "questions.json")
    _require(indexed and isinstance(keys, list) and len(keys) == len(indexed)
             and all(isinstance(key, dict) and _text(key.get("question_id")) for key in keys),
             "teacher-keys.json", "expected one key per question")
    teachers = {key["question_id"]: key for key in keys}
    _require(indexed.keys() == teachers.keys(), "teacher-keys.json", "missing, extra or duplicate question ID")
    adapted, marking = [], []
    for identifier, question in indexed.items():
        try:
            data, key = _adapt(question, teachers[identifier])
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise CommandError(f"{identifier}: invalid or unsupported question/marking data") from exc
        adapted.append(data)
        marking.append(key)
    return adapted, marking


def _objective_score(data, key, response):
    question = lesson_question(data, key, 1, 1)
    if question.kind == "mcq":
        answer = str(question.options.index(response) + 1)
        return grade_single_choice(question, answer)["score"]
    if question.kind == "matching":
        labels = data["items"]
        answers = [str(question.options.index(response[item])) for item in labels]
    else:
        labels = [blank["id"] for blank in data["original"]["blanks"]]
        answers = [response[item] for item in labels]
    if set(labels) != set(response) or not _texts(answers):
        raise ValueError("Invalid answer fields.")
    post = QueryDict(mutable=True)
    for index, answer in enumerate(answers):
        post[f"q_{index}"] = answer
    parsed = read_structured_answer(post, question, prefix="q", final=True)
    return grade_structured(question, parsed)["score"]


def verify_grading_cases(units, cases):
    """Check arithmetic from supplied evidence and objective responses, never call an LLM."""
    questions = {q["id"]: (q, k) for unit in units for q, k in zip(unit.questions, unit.keys)}
    evidence_count = objective_count = verified = 0
    for identifier, case in _index(cases, "grading-acceptance-tests.json").items():
        try:
            data, key = questions[case["question_id"]]
            expected, response = case["expected_marks"], case["student_response"]
            _require(_whole(expected) and expected <= data["points"], identifier, "invalid expected marks")
            scores = []
            if "reference_evidence" in case:
                evidence = case["reference_evidence"]
                rows = key["original"]["marking_criteria"]
                _require(_texts(evidence) and set(evidence) <= {row["id"] for row in rows},
                         identifier, "unknown reference criterion")
                marks = [row["marks"] if row["id"] in evidence else 0 for row in rows]
                awarded = score_marking_model(key.get("marking_model"), key["rubric"], data["points"], marks)
                scores.append(sum(awarded))
                evidence_count += 1
            if data["kind"] == "open":
                _require(_text(response), identifier, "expected a written response")
            else:
                scores.append(_objective_score(data, key, response))
                objective_count += 1
            _require(all(score == expected for score in scores), identifier,
                     f"expected {expected} marks, computed {scores}")
            verified += bool(scores)
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise CommandError(f"{identifier}: invalid grading case") from exc
    return {"evidence": evidence_count, "objective": objective_count, "verified": verified,
            "semantic_pending": len(cases) - verified}
