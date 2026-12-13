"""Built-in course simulations and their allowed configuration."""

from collections.abc import Callable
from dataclasses import dataclass

from .chapter_media import validate_chapter_component

LOGIC_GATES = ("AND", "OR", "XOR", "NAND", "NOR", "XNOR", "NOT")
TRANSLATOR_MODES = (
    ("compiler", "Compiler"),
    ("interpreter", "Interpreter"),
    ("hybrid", "Bytecode and a virtual machine"),
)


@dataclass(frozen=True)
class Simulation:
    title: str
    description: str
    template: str
    validate: Callable[[dict], dict]


def _allowed(params, keys):
    if params.keys() - keys:
        if not keys:
            raise ValueError("this simulation does not accept parameters")
        raise ValueError(f"allowed simulation parameters: {', '.join(sorted(keys))}")


def _disk(params):
    _allowed(params, set())
    return {}


def _binary(params):
    _allowed(params, {"bits", "value"})
    bits = params.get("bits", 8)
    if type(bits) is not int or not 2 <= bits <= 16:
        raise ValueError("bits must be an integer from 2 to 16")
    maximum = (1 << bits) - 1
    value = params.get("value", min(13, maximum))
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"value must be an integer from 0 to {maximum}")
    return {"bits": bits, "value": value}


def _logic(params):
    _allowed(params, {"gate", "a", "b"})
    gate = params.get("gate", "AND")
    a, b = params.get("a", False), params.get("b", False)
    if gate not in LOGIC_GATES:
        raise ValueError(f"gate must be one of {', '.join(LOGIC_GATES)}")
    if type(a) is not bool or type(b) is not bool:
        raise ValueError("a and b must be booleans")
    return {"gate": gate, "a": a, "b": b}


def _translator(params):
    _allowed(params, {"mode"})
    mode = params.get("mode", "compiler")
    if mode not in ("compiler", "interpreter", "hybrid"):
        raise ValueError("mode must be compiler, interpreter or hybrid")
    return {"mode": mode}


_SIMULATIONS = {
    "disk_defragmentation": Simulation(
        "Disk defragmentation",
        "Compare the number of file runs before and after reorganising a simplified HDD.",
        "courses/simulations/_disk.html",
        _disk,
    ),
    "binary_converter": Simulation(
        "Binary place values",
        "Switch bits on or off to see how their place values make an unsigned decimal number.",
        "courses/simulations/_binary.html",
        _binary,
    ),
    "logic_gates": Simulation(
        "Logic gates",
        "Change the inputs and follow the matching row in the truth table.",
        "courses/simulations/_logic.html",
        _logic,
    ),
    "translator_flow": Simulation(
        "Program translation",
        "Step through compilation, interpretation and execution using bytecode.",
        "courses/simulations/_translator.html",
        _translator,
    ),
}

_CHAPTER_SIMULATIONS = {
    "os-memory": ("Memory allocation", ("initial",)),
    "hdd-defrag": ("Disk block reorganisation", ("initial_blocks", "final_blocks")),
    "dll-sharing": ("Library storage model", ("initial",)),
    "translator_error_demo": ("Translator error demo", ("initial", "source", "traces")),
    "java_pipeline": ("Java pipeline", ("initial", "source")),
    "ide_debugger": (
        "IDE debugger",
        ("initial", "code", "fixed_line_3", "trace_before_assignment_bug", "trace_after_assignment_bug",
         "trace_before_assignment_fixed", "trace_after_assignment_fixed"),
    ),
}

def validate_simulation(name, params):
    """Return normalized public options or reject the simulation block."""
    if not isinstance(name, str):
        raise ValueError("unknown simulation name")
    if name in _CHAPTER_SIMULATIONS:
        return validate_chapter_component(name, params)
    if name not in _SIMULATIONS:
        raise ValueError("unknown simulation name")
    if not isinstance(params, dict):
        raise ValueError("simulation params must be an object")
    if any(not isinstance(key, str) for key in params):
        raise ValueError("simulation parameter names must be strings")
    return _SIMULATIONS[name].validate(params)


def simulation_catalog():
    return [
        {"name": name, "title": simulation.title, "description": simulation.description,
         "params": validate_simulation(name, {})}
        for name, simulation in _SIMULATIONS.items()
    ]


def simulation_context(name, params):
    # Older or manually entered records may contain invalid options.
    try:
        options = validate_simulation(name, params)
    except ValueError:
        return {}
    if name in _CHAPTER_SIMULATIONS:
        title, keys = _CHAPTER_SIMULATIONS[name]
        return {
            "name": name,
            "chapter_lab": True,
            "simulation": {"title": title, "template": "courses/simulations/_chapter_component.html"},
            "params": {key: options[key] for key in keys},
        }
    return {
        "name": name,
        "simulation": _SIMULATIONS[name],
        "params": options,
        "logic_gates": LOGIC_GATES,
        "translator_modes": TRANSLATOR_MODES,
    }
