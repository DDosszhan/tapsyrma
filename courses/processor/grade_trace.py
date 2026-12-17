"""Shared trace tables for Chapter Mastery and both assessment forms.

Only the trusted listing can drive the single-step calculation. No student
assembly is evaluated. No model rows are included in the result.
"""
import re


def _read_row(row, previous, mastery):
    state = []
    last = len(row) - 1
    for column, raw in enumerate(row):
        value = raw.strip()
        if value == "=" and 0 < column < last:
            cell = previous[column]
        elif column == 4:
            cell = value.upper() if value.upper() in ("T", "F", "U") else None
        elif column == last:
            pattern = r"[-0-3]" if mastery else r"[-A-Z]"
            cell = value if re.fullmatch(pattern, value) else None
        else:
            cell = str(int(value)) if re.fullmatch("-?[0-9]{1,6}", value) else None
        state.append(cell)
    return state


def _next_row(trace, previous, targets, index):
    """Recompute one instruction from the immediately preceding submitted state."""
    if None in previous[1:-1]:
        return None
    pc, acc, ix = map(int, previous[1:4])
    flag = previous[4]
    memory = dict(zip((int(name[1:]) for name in trace["columns"][5:-1]), map(int, previous[5:-1])))
    initial = trace["initial"]
    constants = initial["memory"]
    program = initial["program"]
    instruction = program.get(str(pc))
    if instruction is None:
        return None
    op, _, operand = instruction.partition(" ")
    following = pc + 1
    output = "-"
    if op == "LDX":
        address = int(operand) + ix
        if address in memory or str(address) not in constants:
            return None
        acc = constants[str(address)]
    elif op == "LDD":
        acc = memory[int(operand)]
    elif op == "LDI":
        acc = memory[constants[operand]]
    elif op == "STO":
        memory[int(operand)] = acc
    elif op == "MOV" and operand == "IX":
        ix = acc
    elif op == "CMP":
        flag = "T" if acc == int(operand.removeprefix("#")) else "F"
    elif op in ("JPE", "JPN"):
        if flag not in ("T", "F"):
            return None
        if (flag == "T") == (op == "JPE"):
            following = int(operand)
    elif op == "INC" and operand == "IX":
        ix += 1
    elif op == "INC" and operand == "ACC":
        acc += 1
    elif op == "DEC" and operand == "ACC":
        acc -= 1
    elif op == "ADD":
        acc += int(operand.removeprefix("#"))
    elif op == "IN":
        # Only an original input visit may consume that visit's fixed input.
        if targets[index][0] != str(pc):
            return None
        visit = sum(row[0] == str(pc) for row in targets[:index])
        acc = ord(initial["input"][visit])
    elif op == "OUT":
        if len(memory) == 2:
            if not ord("0") <= acc <= ord("3"):
                return None
        elif initial["input"]:
            if acc not in map(ord, initial["input"]):
                return None
        else:
            lower = next(int(ins.removeprefix("CMP #")) for ins in program.values() if ins.startswith("CMP #"))
            upper = constants[str(next(iter(memory)))]
            if not lower <= acc <= upper:
                return None
        output = chr(acc)
    elif op != "END":
        raise ValueError("Unsupported trace instruction in the paper.")
    return list(map(str, [pc, following, acc, ix, flag, *memory.values(), output]))


def mark_trace(task, key, rows):
    """Credit row groups once. Quarantine route and length mismatches for review."""
    trace = task["trace"]
    reference = key["trace_key"]
    targets = reference["rows"]
    previous = list(map(str, reference["initial"]))
    mastery = len(trace["columns"]) == 8
    valid, carried, deviations = set(), set(), []
    for index, row in enumerate(rows[:len(targets)]):
        number = index + 1
        current = _read_row(row, previous, mastery)
        target = targets[index]
        if current == target:
            valid.add(number)
        elif current[:2] != target[:2]:
            deviations.append(number)
        elif current == _next_row(trace, previous, targets, index):
            valid.add(number)
            carried.add(number)
        previous = current

    length_mismatch = len(rows) != len(targets)
    moderate = bool(deviations or length_mismatch)
    results = {}
    for part in key["parts"]:
        group = set(part["trace_rows"])
        terminal = len(targets) in group
        award = int(group <= valid and not (terminal and length_mismatch))
        record = {
            "score": None if moderate else award,
            "moderate": moderate,
            "carried": bool(award and group & carried),
            "carry_rows": sorted(group & carried),
        }
        if moderate:
            record.update(provisional=award, route_mismatch=deviations, length_mismatch=length_mismatch,
                          reason="Check the trace by executed address and visit.")
        results[part["id"]] = record
    return results
