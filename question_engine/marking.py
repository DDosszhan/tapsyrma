"""Apply authored marking rules to evidence marks, never to raw prose."""


PORTABLE_OPEN_FIELDS = {"grading_rule", "marking_model"}


def validate_matching_scale(scale, item_count, points):
    if (not isinstance(scale, list) or len(scale) != item_count + 1
            or any(type(mark) is not int or not 0 <= mark <= points for mark in scale)
            or scale[0] != 0 or scale[-1] != points
            or any(left > right for left, right in zip(scale, scale[1:]))):
        raise ValueError("A matching scale must give every correct-count mark, from zero to the full question mark.")


def _validate_rubric(rubric, points):
    if type(points) is not int or points < 1 or not isinstance(rubric, list) or not 1 <= len(rubric) <= 100:
        raise ValueError("Enter a question mark and between one and 100 marking criteria.")
    for row in rubric:
        if (not isinstance(row, dict) or not isinstance(row.get("criterion"), str)
                or not row["criterion"].strip() or type(row.get("points")) is not int
                or not 1 <= row["points"] <= points):
            raise ValueError("Each marking criterion needs text and a positive whole mark.")


def _valid_index(index, length):
    return type(index) is int and 0 <= index < length


def _marking_groups(groups, rubric):
    if not isinstance(groups, list) or not groups:
        raise ValueError("Marking groups must be a nonempty list.")
    used_ids = set()
    used_indexes = set()
    for group in groups:
        if not isinstance(group, dict) or set(group) != {"id", "criterion_indexes", "cap"}:
            raise ValueError("Each marking group needs an ID, criterion indexes and a cap.")
        group_id, indexes, cap = group["id"], group["criterion_indexes"], group["cap"]
        if (not isinstance(group_id, str) or not group_id.strip() or group_id in used_ids
                or not isinstance(indexes, list) or not indexes
                or any(not _valid_index(index, len(rubric)) for index in indexes)
                or len(set(indexes)) != len(indexes) or set(indexes) & used_indexes
                or type(cap) is not int or not 1 <= cap <= sum(rubric[index]["points"] for index in indexes)):
            raise ValueError("Marking groups need unique IDs, non-overlapping valid indexes and whole-mark caps.")
        used_ids.add(group_id)
        used_indexes.update(indexes)
    if used_indexes != set(range(len(rubric))):
        raise ValueError("Marking groups must cover all criteria.")
    return used_ids


def _validate_dependencies(dependencies, size):
    if not isinstance(dependencies, list):
        raise ValueError("Marking dependencies must be a list.")
    linked = {}
    for dependency in dependencies:
        if not isinstance(dependency, dict) or set(dependency) != {"criterion_index", "requires"}:
            raise ValueError("A marking dependency needs a criterion and the prerequisites for that mark.")
        index, required = dependency["criterion_index"], dependency["requires"]
        if (not _valid_index(index, size) or index in linked or not isinstance(required, list) or not required
                or any(not _valid_index(item, index) for item in required) or len(set(required)) != len(required)):
            raise ValueError("Marking dependencies must reference distinct, earlier criteria.")
        linked[index] = required


def _validate_alternatives(alternatives, group_ids):
    if not isinstance(alternatives, dict) or not alternatives.keys() <= group_ids:
        raise ValueError("Alternative pairs must refer to existing marking groups.")
    for pairs in alternatives.values():
        if not isinstance(pairs, list) or not pairs or any(
            not isinstance(pair, list) or len(pair) != 2
            or any(not isinstance(item, str) or not item.strip() for item in pair) for pair in pairs
        ):
            raise ValueError("Each accepted alternative needs two pieces of marking guidance.")


def validate_marking_model(model, rubric, points):
    """Validate the portable marking models supported by the prose grader."""
    _validate_rubric(rubric, points)
    if model is None:
        if sum(row["points"] for row in rubric) != points:
            raise ValueError("Criterion marks must add up to the question points.")
        return
    if not isinstance(model, dict):
        raise ValueError("A marking model must be an object.")
    kind = model.get("type")
    if kind == "paired":
        expected = {"type", "pairs", "marks_per_pair", "explanation_requires_benefit"}
        if (set(model) != expected or type(model["pairs"]) is not int or model["pairs"] < 1
                or type(model["marks_per_pair"]) is not int or model["marks_per_pair"] != 2
                or model["explanation_requires_benefit"] is not True
                or points != model["pairs"] * 2 or len(rubric) != points
                or any(row["points"] != 1 for row in rubric)):
            raise ValueError("Paired marking requires ordered one-mark benefit and explanation rows.")
        return
    if kind not in ("category_caps", "alternative_routes"):
        raise ValueError("This marking model needs teacher review.")
    if type(model.get("overall_cap")) is not int or model["overall_cap"] != points:
        raise ValueError("The overall cap must equal the question mark.")
    if kind == "category_caps":
        if set(model) - {"type", "overall_cap", "groups", "dependencies", "accepted_alternative_pairs",
                         "dependency_basis", "single_side_cap"}:
            raise ValueError("Unknown category marking options.")
        groups = model.get("groups")
        group_ids = _marking_groups(groups, rubric)
        if sum(group["cap"] for group in groups) < points:
            raise ValueError("The category caps must permit a full mark.")
        _validate_dependencies(model.get("dependencies", []), len(rubric))
        _validate_alternatives(model.get("accepted_alternative_pairs", {}), group_ids)
        if model.get("dependency_basis", "awarded") not in ("awarded", "evidence"):
            raise ValueError("Dependencies must use either awarded marks or qualifying evidence.")
        if "single_side_cap" in model:
            limit = model["single_side_cap"]
            if (not isinstance(limit, dict) or set(limit) != {"sides", "cap"}
                    or type(limit["cap"]) is not int or not 0 < limit["cap"] < points
                    or not isinstance(limit["sides"], list) or len(limit["sides"]) != len(rubric)
                    or any(not isinstance(side, str) or not side.strip() for side in limit["sides"])
                    or len(set(limit["sides"]) - {"shared"}) != 2):
                raise ValueError("A one-sided comparison cap requires two sides and one label per criterion.")
    else:
        if set(model) - {"type", "overall_cap", "routes", "route_selection"}:
            raise ValueError("Unknown route marking options.")
        routes = model.get("routes")
        _marking_groups(routes, rubric)
        if len(routes) < 2 or any(route["cap"] > points for route in routes) or max(r["cap"] for r in routes) != points:
            raise ValueError("Alternative marking needs distinct routes that permit a full mark.")
        selection = model.get("route_selection", "")
        if not isinstance(selection, str):
            raise ValueError("Route selection guidance must be text.")


def validate_open_interaction(interaction, rubric, points):
    if (not isinstance(interaction, dict) or set(interaction) - PORTABLE_OPEN_FIELDS
            or not isinstance(interaction.get("grading_rule"), str) or not interaction["grading_rule"].strip()):
        raise ValueError("A portable open question needs its original grading rule and an optional marking model.")
    if "marking_model" in interaction and interaction["marking_model"] is None:
        raise ValueError("Omit the marking model when a question uses its ordinary rubric.")
    validate_marking_model(interaction.get("marking_model"), rubric, points)


def _cap_scores(scores, indexes, cap):
    for index in indexes:
        scores[index] = min(scores[index], cap)
        cap -= scores[index]


def _apply_category_caps(model, scores, points):
    group_by_criterion = {index: group["id"] for group in model["groups"] for index in group["criterion_indexes"]}
    remaining_by_group = {group["id"]: group["cap"] for group in model["groups"]}
    dependencies = {row["criterion_index"]: row["requires"] for row in model.get("dependencies", [])}
    if model.get("dependency_basis") == "evidence":
        # A demonstrated name can support its corresponding explanation even
        # after the name category has reached its cap. Follow chains in order.
        for index in range(len(scores)):
            if any(not scores[required] for required in dependencies.get(index, [])):
                scores[index] = 0
        dependencies = {}
    if "single_side_cap" in model:
        limit = model["single_side_cap"]
        sides = {label for label, score in zip(limit["sides"], scores) if score}
        if len(sides) == 1 and "shared" not in sides:
            points = min(points, limit["cap"])
    earned = []
    for index, score in enumerate(scores):
        group = group_by_criterion[index]
        if any(not earned[prerequisite] for prerequisite in dependencies.get(index, [])):
            score = 0
        score = min(score, remaining_by_group[group], points)
        earned.append(score)
        remaining_by_group[group] -= score
        points -= score
    return earned


def score_marking_model(model, rubric, points, criterion_marks, *, route=None):
    """Return awarded marks in original rubric order after applying explicit constraints."""
    validate_marking_model(model, rubric, points)
    if (not isinstance(criterion_marks, list) or len(criterion_marks) != len(rubric)
            or any(type(mark) is not int or not 0 <= mark <= row["points"]
                   for mark, row in zip(criterion_marks, rubric))):
        raise ValueError("Evidence marks do not match the rubric.")
    scores = criterion_marks.copy()
    if model is None:
        return scores
    kind = model["type"]
    if kind == "paired":
        for index in range(0, len(scores), 2):
            if not scores[index]:
                scores[index + 1] = 0
    elif kind == "category_caps":
        return _apply_category_caps(model, scores, points)
    elif any(scores) or route:
        selected = next((row for row in model["routes"] if row["id"] == route), None)
        if selected is None or any(mark and index not in selected["criterion_indexes"]
                                   for index, mark in enumerate(scores)):
            raise ValueError("The answer needs a single consistent marking route; refer it to a teacher.")
        _cap_scores(scores, sorted(selected["criterion_indexes"]), selected["cap"])
    return scores
