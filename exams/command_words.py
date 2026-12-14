"""Interpret the task in an open question, independently of the learner's response."""
import re


# A command can follow a scenario, a part label, or another command. Match verbs
# at clause boundaries so that e.g. "inspect program state" is not a State task.
_COMMAND = re.compile(
    r"(?:^|[.!?;:,\n]|\([a-z0-9]+\)|\b(?:and|or|then|also|please)\b)"
    r"[\s*_#>-]*(state(?![- ]+(?:of|machines?|transitions?|diagrams?|variables?|tables?)\b)"
    r"|identify|describe|explain)\b",
    re.IGNORECASE,
)

_GUIDANCE = {
    "state": (
        "STATE: A short, accurate fact, value, reason or term answering the particular request suffices. "
        "A purpose needs a purpose, not just the name of the item. No extra justification."
    ),
    "identify": (
        "IDENTIFY: A correct name, selection or unambiguous identification suffices. "
        "Respect the requested order and context. Do not require a definition or justification."
    ),
    "describe": (
        "DESCRIBE: Give credit for a concrete action, feature or characteristic. A compact phrase can "
        "describe it completely. An action noun with its object has the same value as a verb phrase "
        "(e.g. 'packet filtering' means 'filters packets'). Read joined words and technical shorthand "
        "for their meaning. A topic alone ('packets') is insufficient. For a broad request for functions, "
        "a precise function can itself be a description. Do not demand a mechanism, reason, example or "
        "impact unless specifically requested. If asked how, look for what happens."
    ),
    "explain": (
        "EXPLAIN: Look for the requested how or why, such as a mechanism or a link between a cause "
        "and its consequence. Clear implicit links count, even in a short phrase without 'because'. "
        "A label alone earns no explanation mark. Keep any separate credit for a correct point."
    ),
}


def command_words(stem):
    """Distinct command cues in question order. They never set the score or the number of marks."""
    return tuple(dict.fromkeys(m[1].lower() for m in _COMMAND.finditer(stem)))


def command_guidance(stem):
    words = command_words(stem)
    if not words:
        return ""
    return (
        " Interpret the command in EACH clause of the question separately, including after a scenario. "
        "Use these cues only where they are task verbs. Respect the specific requested content, "
        "constraints, criterion weights and dependencies. Never apply a later command to earlier parts. "
        "Judge meaning, not sentence form. Lists, concise phrases and clear spelling or spacing variants "
        "are valid. Fewer points than requested still count individually unless explicitly linked. "
        "Do not credit repetition, contradictions or missing facts. "
        + " ".join(_GUIDANCE[word] for word in words)
        + " Match any feedback to these requirements. Do not demand extra detail for an already adequate "
          "point. If only the number of distinct points is short, ask for the missing ones."
    )
