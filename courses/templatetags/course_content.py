import re

from django import template
from django.templatetags.static import static
from django.utils.html import escape, format_html, format_html_join


register = template.Library()
_INLINE_MARKDOWN = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`|(?<!\w)\*(?!\s)[^*\n]+(?<!\s)\*(?!\w))")


@register.filter
def unit_number(unit):
    """Match the short references in lessons, falling back to the chapter's sequence."""
    if isinstance(unit, dict):
        code, position = unit.get("id"), unit.get("position", "")
    else:
        code, position = unit.unit_id, f"{unit.position:02}"
    return code if isinstance(code, str) and re.fullmatch(r"[LPMA]\d{2}", code) else position


@register.filter
def portable_inline(value):
    """Render only the emphasis and inline code present in authored text."""
    def render_token(token):
        if token.startswith("**") and token.endswith("**") and len(token) > 4:
            return format_html("<strong>{}</strong>", escape(token[2:-2]))
        if token.startswith("`") and token.endswith("`") and len(token) > 2:
            return format_html("<code>{}</code>", escape(token[1:-1]))
        if token.startswith("*") and token.endswith("*") and len(token) > 2:
            return format_html("<em>{}</em>", escape(token[1:-1]))
        return escape(token)

    return format_html_join("", "{}", ((render_token(token),) for token in _INLINE_MARKDOWN.split(str(value))))

DIAGRAMS = {
    "place-values": ("Binary place values and the number 45", "courses/diagrams/place-values.svg"),
    "binary-operations": ("Eight-bit addition and overflow", "courses/diagrams/binary-operations.svg"),
    "sound-sampling": ("Sampling a sound wave at regular intervals", "courses/diagrams/sound-sampling.svg"),
    "pixel-grid": ("A small image represented by a grid of coloured pixels", "courses/diagrams/pixel-grid.svg"),
    "file-size": ("How to calculate uncompressed image and sound file sizes", "courses/diagrams/file-size.svg"),
    "compression": ("Run-length encoding compared with lossy compression", "courses/diagrams/compression.svg"),
}

DIAGRAMS.update({
    slug: (alt, f"courses/diagrams/hardware/{slug}.svg")
    for slug, alt in {
        "cpu-units": "Main memory connected to the CPU, showing the control unit and arithmetic logic unit.",
        "von-neumann": "Instructions and data stored together in main memory for the CPU to fetch.",
        "register-map": "The five Cambridge CPU registers with their roles.",
        "bus-map": "Direction and purpose of address, data and control buses.",
        "fde-cycle": "Three stages of the fetch-decode-execute cycle with relevant registers.",
        "performance": "Clock, cache and cores as distinct CPU performance factors.",
        "input-families": "Examples of input devices grouped by the data they capture.",
        "touch-types": "Resistive, capacitive and infrared touchscreen detection methods.",
        "control-loop": "Flow of information from a sensor to a controller and actuator.",
        "output-families": "Common output devices and the kinds of outputs they produce.",
        "memory-hierarchy": "Relationship between CPU, primary storage and secondary storage.",
        "volatile": "Effect of power loss on RAM, ROM and SSD storage.",
        "three-storage": "Distinct physical mechanisms of HDD, optical disc and SSD.",
        "storage-choice": "Factors to compare when selecting a storage medium.",
        "paging": "Memory pages moving between RAM and secondary storage.",
        "cloud": "Two devices accessing data on a physical remote cloud server.",
        "network-path": "A device accessing a remote server through a network interface and router.",
        "address-types": "Examples of correctly formatted MAC, IPv4 and IPv6 addresses.",
    }.items()
})

DIAGRAMS.update({
    slug: (alt, f"courses/diagrams/as_hardware/{slug}.svg")
    for slug, alt in {
        "as-io-process": "Input, processing and output in an interactive computer system.",
        "as-storage-compare": "Primary memory keeps active data; secondary storage retains files.",
        "as-memory-family": "RAM, SRAM, DRAM and ROM roles in a computer.",
        "as-rom-types": "PROM, EPROM and EEPROM programming and erasure methods.",
        "as-control-loop": "Temperature sensor, controller and heater or fan in a feedback loop.",
        "as-monitor-vs-control": "Monitoring reports measurements; control also triggers an action.",
        "as-gates-reference": "Standard symbols for NOT, AND, OR, NAND, NOR and XOR logic gates.",
        "as-truthtable-example": "Truth-table outputs for two-input AND and OR gates.",
        "as-circuit-chain": "A and B enter an AND gate; its output and C enter an OR gate to produce X.",
        "as-logic-conversions": "A problem, Boolean expression and truth table describe the same logic.",
    }.items()
})


def lesson_blocks(value):
    for raw in re.split(r"\n\s*\n", (value or "").strip()):
        block = raw.strip()
        if block:
            yield block


def diagram_slug(block):
    match = re.fullmatch(r"\[diagram:([a-z-]+)\]", block)
    return match.group(1) if match else None


@register.filter
def render_lesson_content(value):
    """Render a deliberately small, escaped lesson format with approved diagrams."""
    blocks = []
    for block in lesson_blocks(value):
        slug = diagram_slug(block)
        if slug in DIAGRAMS:
            alt, path = DIAGRAMS[slug]
            url = static(path)
            blocks.append(format_html(
                '<figure class="lesson-diagram">'
                '<img src="{}" alt="{}" loading="lazy">'
                '<figcaption><a class="lesson-diagram-link" href="{}" target="_blank" rel="noopener" '
                'aria-label="Open full-size diagram in a new tab. {}">'
                'Open full-size diagram <span aria-hidden="true">↗</span></a></figcaption></figure>',
                url, alt, url, alt,
            ))
        elif block.startswith("## "):
            blocks.append(format_html("<h3>{}</h3>", block[3:]))
        elif block.startswith("### "):
            blocks.append(format_html("<h4>{}</h4>", block[4:]))
        elif block.startswith("Tip: "):
            blocks.append(format_html('<p class="lesson-tip"><strong>Tip</strong> {}</p>', block[5:]))
        else:
            lines = format_html_join("<br>", "{}", ((line,) for line in block.splitlines()))
            blocks.append(format_html("<p>{}</p>", lines))
    return format_html_join("", "{}", ((block,) for block in blocks))
