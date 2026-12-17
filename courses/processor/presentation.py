"""Student-facing projection of the reviewed 9618 Processor Fundamentals package.

This module never loads a marking file or interprets HTML. The templates escape
all text, including assembly and the cells of worked trace tables.
"""
import re
from string import ascii_lowercase


def _cells(line):
    return [s.strip() for s in line.strip("|").split("|")]


def _reading(source):
    """The package uses fenced/indented assembly, simple pipe tables and lists."""
    lines = source.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("```"):
            end = lines.index("```", i + 1)
            yield {"type": "code", "text": "\n".join(lines[i + 1:end])}
            i = end + 1
        elif line.startswith("    "):
            start = i
            while i < len(lines) and lines[i].startswith("    "):
                i += 1
            yield {"type": "code", "text": "\n".join(s[4:] for s in lines[start:i])}
        elif line.startswith("|"):
            headers = _cells(line)
            rows = []
            i += 2  # column heading and alignment specification
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            yield {"type": "table", "headers": headers, "rows": rows}
        elif re.match(r"(- |\d+\. )", line):
            ordered = not line.startswith("- ")
            pattern = r"\d+\. " if ordered else "- "
            items = []
            while i < len(lines) and re.match(pattern, lines[i]):
                items.append(re.sub(pattern, "", lines[i], count=1))
                i += 1
            yield {"type": "list", "items": items, "ordered": ordered}
        else:
            yield {"type": "paragraph", "text": line}
            i += 1


def _stem(text):
    """Detect multiline program listings and RTN logs outside Markdown fences."""
    program = []
    for index, line in enumerate(text.splitlines()):
        if index and re.match(r"^(?:\d+\s+[A-Z]|[A-Z]\s{2,}|[A-Z]{2,}\b:?(?:\s|$))", line):
            instruction, separator, line = line.partition(". ")
            program.append(instruction + separator.rstrip())
            if not separator:
                continue
        if program:
            yield {"type": "code", "text": "\n".join(program)}
            program = []
        if line:
            yield {"type": "paragraph", "text": line}
    if program:
        yield {"type": "code", "text": "\n".join(program)}


def _part(part, independent, position, session, preview):
    out = {k: part[k] for k in ("id", "kind", "prompt", "points", "position")}
    out["label"] = ascii_lowercase[part["position"] - 1]
    out["limit"] = 8000 if part["kind"] == "open" else (128 if position == 39 else 500)
    out["format"] = part.get("answer_format", "")
    if part["kind"] == "mcq":
        out["options"] = [{"id": o["id"], "text": o["text"]} for o in part["options"]]
    if not independent and part.get("hint"):
        out["has_hint"] = True
        if preview or part["id"] in session.get("hints", ()):
            out["hint"] = part["hint"]
    return out


def present(unit, asset_url, *, independent=False, sessions=None, preview=False):
    """Only the fields rendered here may enter the learner template context."""
    meta = unit["meta"]
    position = unit["position"]
    independent = independent or meta["type"] in ("mastery", "assessment")
    figures = {item["slug"]: item for item in meta["images"]}

    def diagram(slug):
        item = figures[slug]
        return {"type": "diagram", "src": asset_url(item["file"]), "alt": item["alt"]}

    content = []
    heading = meta["title"]
    for block in unit["blocks"]:
        kind = block["type"]
        if kind == "heading":
            if block["level"] == 1:
                heading = block["text"]
            else:
                content.append({"type": kind, "text": block["text"]})
        elif kind == "markdown":
            content.extend(_reading(block["markdown"]))
        elif kind == "diagram":
            content.append(diagram(block["slug"]))
        elif kind == "reveal":
            if not independent:
                content.append({"type": kind, "label": block["label"], "body": list(_reading(block["markdown"]))})
        else:
            raise ValueError("Unsupported processor content block")

    tasks = []
    listing = None
    for question in unit["questions"]:
        task = {k: question[k] for k in ("id", "position", "points")}
        task["title"] = question.get("title", "")
        session = (sessions or {}).get("" if independent else task["id"], {})
        # A trace is a single input. Its marking groups have no learner-facing
        # prompts until a final, released breakdown exists for this sitting.
        result = session.get("result") or {}
        if "trace" in question and result.get("pending") is not False:
            task["parts"] = []
        else:
            task["parts"] = [_part(p, independent, position, session, preview) for p in question["parts"]]
        if "diagram" in question:
            task["figure"] = diagram(question["diagram"])
        if listing and question["position"] == 8:
            task["reference"] = listing
        if "trace" in question:
            trace = question["trace"]
            intro, listing, directions = question["stem"].split("\n\n", 2)
            task["stem"] = [{"type": "paragraph", "text": intro}]
            task["trace"] = {
                "program": listing, "instructions": directions,
                "columns": trace["columns"], "initial": trace["initial_row"],
                "rows": range(1, trace["limit"] + 1),
                "limit": 32 if position == 39 else 100,
            }
        else:
            task["stem"] = list(_stem(question["stem"]))
        if "scratch_workspace" in question:
            scratch = question["scratch_workspace"]
            task["scratch"] = {
                "columns": scratch["columns"], "rows": range(1, scratch["initial_rows"] + 1),
                "note": scratch["note"], "limit": 80,
            }
        tasks.append(task)
    return {"heading": heading, "reading": content, "tasks": tasks}
