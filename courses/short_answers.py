import re
import unicodedata


REQUESTED_VARIABLE = re.compile(
    r"\b(?:give|find|calculate|determine|state)\s+(?:the value of\s+)?([a-z])"
    r"(?=\s+(?:when|if|for)\b|\s*[.!?]?$)"
)
ASSIGNMENT = re.compile(r"([a-z])\s*=\s*(.+)")


def normalize_short(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def matches_short_answer(answer, accepted_answers, prompt):
    accepted = {normalize_short(row) for row in accepted_answers.splitlines() if row.strip()}
    candidate = normalize_short(answer)
    if candidate in accepted:
        return True
    if candidate.endswith(".") and candidate[-2:-1].isalnum():
        candidate = candidate[:-1]
    if candidate in accepted:
        return True

    # Only an explicitly requested variable can prefix an otherwise correct value.
    assignment = ASSIGNMENT.fullmatch(candidate)
    return bool(assignment and assignment[2] in accepted
                and set(REQUESTED_VARIABLE.findall(normalize_short(prompt))) == {assignment[1]})
