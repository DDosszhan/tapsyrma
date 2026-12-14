"""Parse the portable chapter's restricted Markdown and passive SVG images."""

import hashlib
import json
import re
from pathlib import PurePosixPath
from xml.etree import ElementTree


SVG_NAMESPACE = "{http://www.w3.org/2000/svg}"
SVG_TAGS = frozenset({"svg", "g", "rect", "path", "circle", "text", "title", "desc", "defs", "marker"})
SVG_LENGTH = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)%?")
SVG_ID = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,79}")
SVG_ATTRIBUTES = {
    "viewBox": re.compile(r"[-.0-9 ]+"),
    "fill": re.compile(r"(?:#[\da-fA-F]{3,8}|[a-zA-Z]+)"),
    "stroke": re.compile(r"(?:#[\da-fA-F]{3,8}|[a-zA-Z]+)"),
    "text-anchor": re.compile(r"(?:start|middle|end)"),
    "font-family": re.compile(r"[a-zA-Z0-9 ,_-]+"),
    "font-weight": re.compile(r"(?:[1-9]00|normal|bold)"),
    "d": re.compile(r"[MLHVCSQTAZmlhvcsqtaz\s,0-9.eE+-]+"),
    "role": re.compile(r"img"),
    "aria-labelledby": re.compile(r"title desc"),
    "orient": re.compile(r"auto(?:-start-reverse)?"),
    "markerUnits": re.compile(r"userSpaceOnUse"),
    "id": SVG_ID,
    "marker-end": re.compile(r"url\(#([a-zA-Z][a-zA-Z0-9_-]{0,79})\)"),
    "{http://www.w3.org/XML/1998/namespace}space": re.compile(r"(?:preserve|default)"),
    **dict.fromkeys(("x", "y", "width", "height", "rx", "stroke-width", "font-size", "markerWidth",
                     "markerHeight", "refX", "refY", "cx", "cy", "r"), SVG_LENGTH),
}
ASSET_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
_IMAGE = re.compile(r"!\[([^\]\n]+)\]\(assets/([a-z0-9][a-z0-9-]{0,79})\.svg\)")
_HEADING = re.compile(r"(#{1,3})\s+(.+)")
_LIST = re.compile(r"([-+*]|[1-9]\d*\.)\s+(.+)")
_FENCE = re.compile(r"```([a-zA-Z0-9_+-]*)")
_TABLE_RULE = re.compile(r":?-{3,}:?")

# The client implements only the six reviewed state machines. The digest
# pins each supplied data contract without embedding academic source in JS.
COMPONENT_DIGESTS = {
    "os-memory": "481752d31b9d07051e69f8fb0619aa59566d4210128e6d45c3da99d5101cdf1f",
    "hdd-defrag": "8b4bb606c9cf443e20400dff8967638ca72be8f2a57ffc7c37c1379f243f75de",
    "dll-sharing": "d11dcd0f17a560dce9dd1e557b33e7245f7c562a4ce5c4a8d90b2a51389e6377",
    "translator_error_demo": "c3b942da3cbe4915cc73c1cc472efeb2b75e151da4a39b8a09ee0d0e26398c0d",
    "java_pipeline": "984f5d7840c2e54ff0d94af306714e3f935c1e7e28a60040b57929ed2ec4d225",
    "ide_debugger": "2a0e9f1822f05b5292c03de6023bbf6c1a2b764d236def99250d42b7eee54321",
}


def sanitize_svg(payload: bytes) -> str:
    """Accept only passive SVG and return its exact authored UTF-8 text."""
    if not isinstance(payload, bytes) or len(payload) > 64 * 1024:
        raise ValueError("diagram exceeds the SVG size limit")
    try:
        source = payload.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("diagram must be UTF-8") from exc
    if "<!" in source or "<?" in source:
        raise ValueError("SVG declarations, entities and processing instructions are forbidden")
    try:
        root = ElementTree.fromstring(source)
    except ElementTree.ParseError as exc:
        raise ValueError("diagram is not valid SVG XML") from exc
    if root.tag != SVG_NAMESPACE + "svg" or "viewBox" not in root.attrib:
        raise ValueError("diagram must be an SVG with a viewBox")
    pending = [(root, 0, False)]
    ids = set()
    markers = set()
    marker_uses = set()
    count = 0
    while pending:
        node, depth, in_marker = pending.pop()
        count += 1
        if depth > 24 or count > 1024:
            raise ValueError("diagram is too complex")
        if not node.tag.startswith(SVG_NAMESPACE) or node.tag[len(SVG_NAMESPACE):] not in SVG_TAGS:
            raise ValueError("diagram contains an unsupported SVG element")
        is_marker = node.tag == SVG_NAMESPACE + "marker"
        if is_marker and in_marker:
            raise ValueError("diagram markers cannot be nested")
        in_marker |= is_marker
        for attribute, value in node.attrib.items():
            rule = SVG_ATTRIBUTES.get(attribute)
            if rule is None or rule.fullmatch(value) is None:
                raise ValueError("diagram contains an unsupported SVG attribute")
            if attribute == "marker-end":
                if in_marker:
                    raise ValueError("diagram markers cannot reference other markers")
                marker_uses.add(value[5:-1])
            elif attribute == "id":
                if value in ids:
                    raise ValueError("diagram must have unique SVG ids")
                ids.add(value)
                if is_marker:
                    markers.add(value)
        pending.extend((child, depth + 1, in_marker) for child in node)
    if not marker_uses <= markers:
        raise ValueError("diagram marker references must resolve within the SVG")
    return source


def validate_chapter_component(name, component):
    expected = COMPONENT_DIGESTS.get(name) if isinstance(name, str) else None
    if expected is None or not isinstance(component, dict):
        raise ValueError("unknown chapter simulation")
    canonical = json.dumps(component, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if hashlib.sha256(canonical.encode("ascii")).hexdigest() != expected:
        raise ValueError(f"chapter simulation {name} differs from its reviewed specification")
    return component


def simulation_blocks(spec, units):
    """Index the six immutable components by their canonical fallback paths."""
    components = spec.get("components") if isinstance(spec, dict) else None
    if not isinstance(components, list) or len(components) != len(COMPONENT_DIGESTS):
        raise ValueError("chapter must provide all six simulation specifications")
    unit_by_id = {unit["id"]: unit for unit in units}
    unit_by_position = {unit["position"]: unit for unit in units}
    blocks = {}
    seen = set()
    for component in components:
        if not isinstance(component, dict):
            raise ValueError("invalid simulation specification")
        name = component.get("id") or component.get("component")
        validate_chapter_component(name, component)
        unit = unit_by_position.get(component.get("unit")) if "unit" in component else unit_by_id.get(component.get("unit_id"))
        fallback = component["fallback"]
        if name in seen or fallback in blocks or not unit or str(PurePosixPath(fallback).parent) != unit["path"] + "/assets":
            raise ValueError("simulation fallback must uniquely match its declared unit")
        seen.add(name)
        blocks[fallback] = {"type": "simulation", "name": name, "params": component}
    return blocks


def _kind(line):
    if not line:
        return "blank"
    if _HEADING.fullmatch(line):
        return "heading"
    if _FENCE.fullmatch(line):
        return "code"
    if line.startswith("!["):
        return "diagram"
    if line.startswith("|") and line.endswith("|"):
        return "table"
    if _LIST.fullmatch(line):
        return "list"
    return "paragraph"


def parse_unit_content(unit_path, markdown, read_bytes, components, *, title=None):
    """Preserve supported Markdown content as escaped, structured lesson blocks."""
    lines = markdown.splitlines()
    blocks = []
    diagram_ids = set()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        kind = _kind(line)
        index += 1
        if kind == "blank":
            continue
        if kind == "heading":
            hashes, text = _HEADING.fullmatch(line).groups()
            if len(hashes) != 1 or text != title or blocks:
                blocks.append({"type": kind, "level": min(3, len(hashes)), "text": text})
        elif kind == "diagram":
            match = _IMAGE.fullmatch(line)
            if not match:
                raise ValueError("image must reference a unit-local SVG and have alternative text")
            alt, asset = match.groups()
            if asset in diagram_ids:
                raise ValueError("SVG occurs more than once in this unit")
            diagram_ids.add(asset)
            path = f"{unit_path}/assets/{asset}.svg"
            blocks.append({"type": kind, "asset": asset, "alt": alt, "svg": sanitize_svg(read_bytes(path))})
            if path in components:
                blocks.append(components[path])
        elif kind == "code":
            language = _FENCE.fullmatch(line).group(1)
            code = []
            while index < len(lines) and lines[index].strip() != "```":
                code.append(lines[index])
                index += 1
            if index == len(lines):
                raise ValueError("unclosed Markdown code fence")
            index += 1
            blocks.append({"type": kind, "language": language, "code": "\n".join(code)})
        elif kind == "table":
            table = [line]
            while index < len(lines) and _kind(lines[index].strip()) == "table":
                table.append(lines[index].strip())
                index += 1
            headers, *rows = [[cell.strip() for cell in row[1:-1].split("|")] for row in table]
            if not rows or not all(_TABLE_RULE.fullmatch(cell) for cell in rows[0]):
                raise ValueError("Markdown table is missing its separator")
            if any(len(row) != len(headers) for row in rows):
                raise ValueError("Markdown table has inconsistent column counts")
            blocks.append({"type": kind, "headers": headers, "rows": rows[1:], "portable": True})
        elif kind == "list":
            marker, item = _LIST.fullmatch(line).groups()
            ordered = marker.endswith(".")
            items = [item]
            while index < len(lines):
                match = _LIST.fullmatch(lines[index].strip())
                if match is None or match.group(1).endswith(".") != ordered:
                    break
                items.append(match.group(2))
                index += 1
            blocks.append({"type": kind, "ordered": ordered,
                           "start": int(marker[:-1]) if ordered else 1, "items": items})
        else:
            paragraph = [line]
            while index < len(lines) and _kind(lines[index].strip()) == "paragraph":
                paragraph.append(lines[index].strip())
                index += 1
            blocks.append({"type": kind, "text": "\n".join(paragraph), "portable": True})
    return blocks
