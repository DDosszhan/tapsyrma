"""Exercise the real marker without bundling the private archive or executing its code."""
from collections import Counter
from copy import deepcopy
from itertools import product
import json
import os
from unittest import TestCase, skipUnless
from zipfile import ZipFile

from .processor.grading import grade, response_ids, validate_responses
from .processor.grade_scalars import mark_scalar


def sample():
    groups = [
        {"id": "g", "parts": [{"id": "x", "kind": "short"}, {"id": "y", "kind": "short"}]},
        {"id": "h", "parts": [{"id": "z", "kind": "open"},
                              {"id": "i", "kind": "mcq", "options": [{"id": "B"}, {"id": "A"}]}]},
    ]
    keys = [
        {"id": "h", "parts": [
            {"id": "i", "deterministic": True, "accepted_answers": ["A"]},
            {"id": "z", "deterministic": False},
        ]},
        {"id": "g", "parts": [
            {"id": "y", "deterministic": True, "normalization": "integer", "accepted_answers": [12],
             "ecf": {"depends_on": "x", "multiply": 3}},
            {"id": "x", "deterministic": True, "normalization": "integer", "accepted_answers": [4]},
        ]},
    ]
    return {"position": 2, "questions": groups, "keys": keys, "meta": {"type": "practice"}, "form": ""}


class ProcessorGradingTests(TestCase):
    def test_group_and_raw_input_boundaries(self):
        unit = sample()
        raw = {"x": " 004 \n"}
        self.assertEqual(response_ids(unit, "g"), ["x", "y"])
        self.assertEqual(validate_responses(unit, raw, task="g"), raw)
        with self.assertRaises(ValueError):
            validate_responses(unit, raw, task="g", final=True)
        with self.assertRaises(ValueError):
            grade(unit, raw)
        with self.assertRaises(ValueError):
            validate_responses(unit, {"i": "A"}, task="g")
        for bad in [None, [], {"score": "1"}, {"form": "A"}, {"x": None}, {"x": False}, {"x": {}},
                    {"x": ["4"]}, {"x": "\x00"}, {"x": "\ud800"}, {"x": "0" * 501},
                    {"i": "1"}, {"i": "Z"}, {"z": "X" * 8001}]:
            with self.assertRaises(ValueError):
                validate_responses(unit, bad)
        marks = grade(unit, {"z": "My own explanation", "i": "A"})
        self.assertEqual(set(marks), {"z", "i"})
        self.assertEqual(marks["i"]["score"], 1)
        self.assertIsNone(marks["z"]["score"])
        self.assertTrue(marks["z"]["moderate"])

    def test_independent_unit_requires_all_groups(self):
        unit = sample()
        unit["meta"]["type"] = "mastery"
        with self.assertRaises(ValueError):
            validate_responses(unit, {}, task="g")
        with self.assertRaises(ValueError):
            grade(unit, {"x": "4", "y": "12"})
        blank = {name: "" for name in response_ids(unit)}
        self.assertEqual([r["score"] for r in grade(unit, blank).values()], [0, 0, None, 0])

    def test_standalone_credit_has_priority_and_recovery_needs_real_evidence(self):
        unit = sample()
        for x, y, score, recovered in [("1", "3", 1, True), ("0005", "015", 1, True),
                                      ("", "12", 1, False), ("4", "12", 1, False),
                                      ("5", "12", 1, False), ("0", "0", 0, False),
                                      ("+1", "3", 0, False), ("1", "", 0, False)]:
            mark = grade(unit, {"x": x, "y": y})["y"]
            self.assertEqual((mark["score"], mark["carried"]), (score, recovered))
            if recovered:
                self.assertEqual(mark["depends_on"], "x")

    def test_lesson_modes_do_not_share_a_permissive_number_parser(self):
        for mode, accepted, rejected in [
            ("ascii_char", ["Q"], ["q", "Ｑ"]),
            ("signed_integer", ["-2", "−02"], ["2", "- 2", "−2.0"]),
            ("integer", ["002", "2"], ["+2", "-2", "2.0"]),
            ("rtn", ["A ← [B]", "a<-[b]"], ["A ← [[B]]", "A → [B]"]),
            ("bitstring", ["00110", "00 110"], ["110", "000110"]),
            ("bitpair8", ["11000000,10101010", "1100 0000 , 1010 1010"], ["11000000 10101010", "1100000,10101010"]),
            ("sequence", ["-1,2", "-1, +02"], ["-1", "2,-1", "-1;2"]),
        ]:
            key = {"id": "v", "normalization": mode, "deterministic": True, "accepted_answers": accepted[:1]}
            for raw in accepted + rejected:
                self.assertEqual(mark_scalar(1, key, {"v": raw})["score"], int(raw in accepted), mode)


ARCHIVE = os.environ.get("TAPSYRMA_PROCESSOR_FIXTURE")


@skipUnless(ARCHIVE, "Supply the private Processor Fundamentals revision 10 ZIP")
class ProcessorReferenceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.units = []
        with ZipFile(ARCHIVE) as archive:
            def read(name):
                return json.loads(archive.read(name))

            for number in range(1, 41):
                position = min(number, 39)
                form = {39: "A", 40: "B"}.get(number, "")
                public = "teacher/retake/39" if form == "B" else f"units/{position:02d}"
                private = public + "/marking" if form == "B" else "teacher/" + public
                cls.units.append({
                    "position": position, "form": form,
                    "meta": read(public + "/unit.json"),
                    "questions": read(public + "/questions.json"),
                    "keys": read(private + "/teacher-keys.json"),
                })

    @staticmethod
    def responses(unit):
        result = {}
        for key in unit["keys"]:
            if "trace_key" in key:
                result[key["id"]] = deepcopy(key["trace_key"]["rows"])
            else:
                for field in key["parts"]:
                    result[field["id"]] = str(field["answer"]) if field["deterministic"] else "To review"
        return result

    def test_every_mark_and_alias_including_retake(self):
        totals = Counter()
        alternatives = 0
        for unit in self.units:
            answers = self.responses(unit)
            self.assertEqual(list(answers), response_ids(unit))
            marks = grade(unit, answers)
            self.assertEqual(len(marks), unit["meta"]["marks"])
            self.assertFalse(any(v["carried"] for v in marks.values()))
            totals.update(v["score"] for v in marks.values())
            for group in unit["keys"]:
                for field in group["parts"]:
                    pid = field["id"]
                    self.assertEqual(marks[pid]["score"], 1 if field["deterministic"] else None)
                    if unit["position"] < 38 and field["deterministic"]:
                        for value in field["accepted_answers"]:
                            self.assertEqual(grade(unit, {**answers, pid: str(value)})[pid]["score"], 1, pid)
                            alternatives += 1
                    if field["deterministic"] and "trace_key" not in group:
                        self.assertEqual(grade(unit, {**answers, pid: ""})[pid]["score"], 0, pid)
        self.assertEqual((totals, alternatives), ({1: 353, None: 184}, 372))

    def test_every_authorised_scalar_follow_through(self):
        counts = Counter()
        for unit in self.units:
            number = unit["position"]
            answers = self.responses(unit)
            for group in unit["keys"]:
                for field in group["parts"]:
                    if "ecf" not in field:
                        continue
                    pid = field["id"]
                    rule = field["ecf"]
                    prior = rule["depends_on"]
                    for prev, value in self._ecf_inputs(rule):
                        audit = grade(unit, {**answers, prior: prev, pid: value})[pid]
                        direct = grade(unit, {**answers, prior: "", pid: value})[pid]
                        self.assertEqual(audit["score"], 1, pid)
                        self.assertEqual(audit["carried"], direct["score"] == 0, pid)
                        counts[1 if number < 38 else number] += 1
        self.assertEqual(counts, {1: 18, 38: 832, 39: 276})

    @staticmethod
    def _ecf_inputs(rule):
        kind = rule.get("rule")
        if "table" in rule:
            for key, result in rule["table"].items():
                yield key, str(result)
        elif "multiply" in rule:
            yield "17", str(17 * rule["multiply"])
        elif kind in ("address6", "address7"):
            width = int(kind[-1])
            for value in range(1 << width):
                yield str(value), format(value, f"0{width}b")
        elif kind == "shift":
            for distance in range(1, 4):
                value = rule["value"]
                yield f"LSR {distance}", format(value >> distance, "08b")
                yield f"LSL {distance}", format((value << distance) % 256, "08b")
        else:
            for value in range(256):
                expected = {"xor87": value ^ 135, "or08": value | 8, "tohex": value}[kind]
                yield format(value, "08b"), format(expected, "02X" if kind == "tohex" else "08b")

    def test_grid_boundaries_and_cross_form_rejection(self):
        with self.assertRaises(ValueError):
            grade(self.units[-1], self.responses(self.units[-2]))
        for unit in self.units[-3:]:
            group = unit["questions"][6]
            grid = group["id"]
            trace = group["trace"]
            columns, limit = len(trace["columns"]), trace["limit"]
            blank = [""] * columns
            row = [" 002 "] * columns
            raw = {grid: [row, blank, row, blank]}
            self.assertEqual(validate_responses(unit, raw)[grid], [row, blank, row])
            for bad in ("", {}, [row] * (limit + 1), [row[:-1]], [[0] * columns],
                        [[None] * columns], [["9" * 101] * columns]):
                with self.assertRaises(ValueError):
                    validate_responses(unit, {grid: bad})
            with self.assertRaises(ValueError):
                validate_responses(unit, {group["parts"][0]["id"]: "1"})

    def test_all_single_cell_faults_and_moderation(self):
        cases = 0
        for unit in self.units[-3:]:
            key = unit["keys"][6]
            grid = key["id"]
            answers = self.responses(unit)
            table = answers[grid]
            groups = len(key["parts"])
            for i, j in product(range(len(table)), range(len(table[0]))):
                original = table[i][j]
                table[i][j] = "?"
                scores = grade(unit, answers)
                trace = [scores[part["id"]] for part in key["parts"]]
                self.assertEqual(sum(row.get("provisional", row["score"]) for row in trace), groups - 1)
                self.assertTrue(all(row["moderate"] == (j < 2) for row in trace))
                if j < 2:
                    self.assertTrue(all(row["score"] is None and row["route_mismatch"] == [i + 1] for row in trace))
                table[i][j] = original
                cases += 1
            for bad in [table[:-1], table + [table[-1]], []]:
                marks = grade(unit, {**answers, grid: bad})
                self.assertTrue(all(marks[p["id"]]["length_mismatch"] for p in key["parts"]))
        self.assertEqual(cases, 548)

    def test_shared_grid_carry_symbols_and_local_follow_through(self):
        for unit in self.units[-3:]:
            group = unit["keys"][6]
            grid = group["id"]
            answers = self.responses(unit)
            table = answers[grid]
            previous = list(map(str, group["trace_key"]["initial"]))
            compact = []
            for row in table:
                compact.append(["=" if 0 < j < len(row) - 1 and value == previous[j] else value
                                for j, value in enumerate(row)])
                previous = row
            compact.append([""] * len(row))
            self.assertEqual(grade(unit, answers), grade(unit, {**answers, grid: compact}))
            if unit["position"] == 38:
                for row in table[-3:]:
                    row[2] = str(int(row[2]) - 1)
                table[-2][-1] = chr(int(table[-2][2]))
            else:
                for row in table[-3:]:
                    row[3] = "12"
            marks = grade(unit, answers)
            trace = [marks[p["id"]] for p in group["parts"]]
            self.assertEqual(sum(item["score"] for item in trace), len(trace) - 1)
            self.assertEqual(sorted(i for item in trace for i in item["carry_rows"]), [len(table) - 1, len(table)])
