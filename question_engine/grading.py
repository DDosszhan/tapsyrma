"""Deterministic scoring for stored question keys and normalized answers."""

from .interactions import TEXT_ENTRY_KINDS, normalize_text_entry, valid_option_index, validate_structured_question
from .marking import validate_matching_scale


def grade_single_choice(question, answer):
    earned = question.points if answer == str(question.correct_option) else 0
    return {"score": earned, "criteria": [earned],
            "explanation": "Correct option." if earned else "The selected option is incorrect."}


def _text_scores(question, answer):
    expected = question.interaction["answers"]
    if len(expected) != len(answer) or any(not isinstance(value, str) for value in answer):
        raise ValueError("The answer key does not match the question parts.")
    rule = question.interaction.get("scoring_rule", "")
    scores = []
    for value, alternatives in zip(answer, expected):
        accepted = {normalize_text_entry(item, question.kind, rule) for item in alternatives}
        scores.append(int(bool(value.strip()) and normalize_text_entry(value, question.kind, rule) in accepted))
    return scores


def _part_grades(scores):
    explanation = " ".join(f"Part {index}: {'correct' if score else 'incorrect'}."
                           for index, score in enumerate(scores, 1))
    return {"score": sum(scores), "criteria": scores, "explanation": explanation}


def grade_structured(question, answer):
    """Check objective multi-part answers against the stored question key."""
    if answer == "" or answer == []:
        return {"score": 0, "criteria": [0] * len(question.rubric),
                "explanation": "No answer was given."}
    if not isinstance(answer, list):
        raise ValueError("The saved answer does not match the question parts.")
    if question.kind == "multiselect":
        expected = question.interaction["answers"]
        if (len(question.rubric) != 1 or len(expected) != question.points
                or any(not valid_option_index(value, len(question.options)) for value in answer)
                or len(answer) != len(set(answer))):
            raise ValueError("The multiple-selection key or answer is invalid.")
        selected = {int(value) for value in answer}
        rule = question.interaction.get("selection_rule", "")
        if rule == "exact_correct_only":
            if len(selected) > question.points:
                raise ValueError("The multiple-selection answer has too many options.")
            if len(selected) < question.points:
                return {"score": 0, "criteria": [0],
                        "explanation": f"Select exactly {question.points} options. An incomplete answer earns 0 points."}
            score = len(selected & set(expected))
        elif not rule:
            score = max(0, len(selected & set(expected)) - len(selected - set(expected)))
        else:
            raise ValueError("The multiple-selection rule is invalid.")
        return {"score": score, "criteria": [score],
                "explanation": f"{score} of {question.points} points for the selected options."}
    if question.kind == "ordering":
        rule = question.interaction.get("scoring_rule", "")
        if rule not in ("", "exact_only", "paired_2_of_4"):
            raise ValueError("The ordering scoring rule is invalid.")
        if rule == "paired_2_of_4":
            expected = question.interaction["answers"]
            if question.points != 2 or len(expected) != 4 or len(answer) != 4 or len(question.rubric) != 1:
                raise ValueError("The ordering key or answer is invalid.")
            correct = [value == str(index) for value, index in zip(answer, expected)]
            score = 2 if all(correct) else int(all(correct[:2]) or all(correct[2:]))
            return {"score": score, "criteria": [score],
                    "explanation": f"{score} of 2 points for the order."}
        if rule == "exact_only":
            expected = question.interaction["answers"]
            if len(answer) != len(expected) or len(question.rubric) != 1:
                raise ValueError("The ordering key or answer is invalid.")
            score = question.points if answer == [str(index) for index in expected] else 0
            return {"score": score, "criteria": [score],
                    "explanation": "Correct complete order." if score else "The complete order is incorrect."}
    if question.kind == "cloze" and question.interaction.get("scoring_rule") == "exact_only":
        expected = question.interaction["answers"]
        if question.points != 1 or len(question.rubric) != 1 or len(expected) < 2 or len(answer) != len(expected):
            raise ValueError("The exact-only cloze key or answer is invalid.")
        score = int(all(_text_scores(question, answer)))
        return {"score": score, "criteria": [score],
                "explanation": "All blanks correct." if score else "At least one blank is incorrect."}
    if question.kind == "cloze" and question.interaction.get("scoring_rule") == "grouped_cloze_v1":
        expected = question.interaction.get("answers")
        sizes = question.interaction.get("group_sizes")
        if (not isinstance(expected, list) or not isinstance(sizes, list)
                or len(answer) != len(expected) or len(sizes) != question.points
                or len(question.rubric) != question.points
                or any(type(size) is not int or size < 1 for size in sizes)
                or sum(sizes) != len(expected)
                or any(row.get("points") != 1 for row in question.rubric)
                or any(not isinstance(value, str) for value in answer)):
            raise ValueError("The grouped cloze key or answer is invalid.")
        correct = _text_scores(question, answer)
        scores = []
        offset = 0
        for size in sizes:
            scores.append(int(all(correct[offset:offset + size])))
            offset += size
        return _part_grades(scores)
    if question.kind == "matching" and question.interaction.get("scoring_rule") == "classification_2_of_4":
        expected = question.interaction["answers"]
        if question.points != 2 or len(expected) != 4 or len(answer) != 4 or len(question.rubric) != 1:
            raise ValueError("The classification key or answer is invalid.")
        correct = sum(value == str(index) for value, index in zip(answer, expected))
        score = 2 if correct == 4 else int(correct >= 2)
        return {"score": score, "criteria": [score],
                "explanation": f"{correct} of 4 classifications correct; {score} of 2 points."}
    if question.kind == "matching" and question.interaction.get("scoring_rule") == "score_lookup":
        validate_structured_question(question)
        expected = question.interaction["answers"]
        if len(answer) != len(expected) or len(question.rubric) != 1:
            raise ValueError("The matching scale does not match the question parts.")
        selected = [value for value in answer if value != ""]
        if (any(not valid_option_index(value, len(question.options)) for value in selected)
                or len(set(selected)) != len(selected)):
            raise ValueError("The scaled matching answer contains repeated or invalid options.")
        scale = question.interaction.get("correct_count_to_marks")
        validate_matching_scale(scale, len(expected), question.points)
        correct = sum(value == str(index) for value, index in zip(answer, expected))
        score = scale[correct]
        return {"score": score, "criteria": [score],
                "explanation": f"{correct} of {len(expected)} matches correct; {score} of {question.points} points."}
    if len(answer) != len(question.rubric):
        raise ValueError("The saved answer does not match the question parts.")
    if question.kind in TEXT_ENTRY_KINDS:
        scores = _text_scores(question, answer)
    elif question.kind in ("matching", "ordering"):
        expected = question.interaction["answers"]
        if len(expected) != len(answer):
            raise ValueError("The matching key does not match the question parts.")
        scores = [int(value == str(index)) for value, index in zip(answer, expected)]
    else:
        raise ValueError("Unsupported structured question type.")
    return _part_grades(scores)
