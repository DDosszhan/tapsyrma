// Run with node --test courses/igcse_labs.test.mjs (Node 22+). No private fixtures needed.
import test from "node:test";
import assert from "node:assert/strict";
import {bootState, bootStep, interruptState, interruptStep} from "./static/courses/igcse-system-labs.js";
import {initialTranslatorState, advanceTranslator} from "./static/courses/igcse-translator.js";
import {initial, transition} from "./static/courses/igcse-ide.js";

function unchangedExceptMessage(previous, next) {
  assert.deepEqual({...next, feedback:previous.feedback}, previous);
}

test("The OS must start before the app. Reset clears RAM and preserves storage", () => {
  const start = bootState();
  let s = start;
  for (const action of ["power-on", "next", "next", "next"]) {
    unchangedExceptMessage(s, bootStep(s, "launch-app"));
    s = bootStep(s, action);
  }
  assert.equal(s.os_ready, true);
  assert.equal(s.os_in_ram, true);
  const ready = bootStep(s, "launch-app");
  assert.ok(ready.app_running);
  assert.deepEqual(bootStep(ready, "reset"), start);
  assert.ok(!start.os_in_ram && start.os_on_storage && start.firmware_available);
});

test("An ISR waits for an instruction boundary and restores the exact saved context", () => {
  const start = interruptState();
  let s = interruptStep(start, "generate", "EQUAL");
  s = interruptStep(s, "boundary");
  assert.equal(s.phase, "running");
  for (const event of ["LOW", "HIGH2", "HIGH"]) s = interruptStep(s, "generate", event);
  s = interruptStep(s, "boundary");
  assert.equal(s.selected.seq, 3);
  unchangedExceptMessage(s, interruptStep(s, "service"));
  const before = interruptStep(s, "save");
  unchangedExceptMessage(before, interruptStep(before, "restore"));
  s = interruptStep(before, "service");
  assert.notEqual(s.pc, before.pc);
  s = interruptStep(s, "restore");
  assert.deepEqual([s.pc, s.acc, s.priority], [before.pc, before.acc, before.priority]);
  s = interruptStep(s, "boundary");
  assert.equal(s.selected.seq, 4);
  assert.deepEqual(interruptStep(s, "reset"), start);
});

test("The event queue cannot overflow or inject events outside the presets", () => {
  let s = interruptState();
  unchangedExceptMessage(s, interruptStep(s, "generate", "constructor"));
  for (let i = 0; i < 6; i++) s = interruptStep(s, "generate", "LOW");
  unchangedExceptMessage(s, interruptStep(s, "generate", "HIGH"));
  s = interruptStep(interruptStep(s, "finish-task"), "boundary");
  assert.equal(s.selected.seq, 1);
});

const step = (s, type, value) => advanceTranslator(s, {type, value});
const fourSteps = s => Array.from({length:4}).reduce(state => step(state, "STEP"), s);

test("A compiler finds both errors. The interpreter stops on its first error after producing output", () => {
  const start = initialTranslatorState();
  const bad = fourSteps(step(start, "START"));
  assert.equal(bad.errors.length, 2);
  assert.deepEqual(bad.output, []);
  assert.equal(bad.executable, null);
  unchangedExceptMessage(bad, step(bad, "RUN_EXECUTABLE"));
  const interpreted = fourSteps(step(step(start, "SET_MODE", "interpreter"), "START"));
  assert.equal(interpreted.errors.length, 1);
  assert.equal(interpreted.output.length, 1);
  assert.deepEqual(step(interpreted, "RESET"), start);
});

test("Build once, run twice, invalidate the executable after a change", () => {
  let s = step(initialTranslatorState(), "SET_PRESET", "valid");
  s = fourSteps(step(s, "START"));
  assert.equal(s.translation_steps, 4);
  assert.equal(s.output.length, 0);
  for (let i = 0; i < 2; i++) s = fourSteps(step(s, "RUN_EXECUTABLE"));
  assert.equal(s.translation_steps, 4);
  assert.equal(s.completed_runs, 2);
  assert.equal(s.output.length, 4);
  unchangedExceptMessage(s, step(s, "SET_PRESET", "unknown"));
  s = step(s, "SET_PRESET", "changed");
  assert.equal(s.executable, null);
});

test("The editor, translator, run-time and formatter have independent effects", () => {
  assert.equal(transition(initial("editor"), "edit").output, "");
  assert.ok(transition(initial("runtime"), "run").output);
  const built = transition(initial("translator"), "build");
  const changed = transition(built, "edit");
  assert.throws(() => transition(changed, "run"));
  assert.notEqual(transition(built, "run").output, transition(transition(changed, "build"), "run").output);
  const p = initial("prettyprint");
  assert.equal(transition(p, "run").output, transition(transition(p, "format"), "run").output);
});

test("Diagnostics leave source untouched and suggestions can only apply supplied presets", () => {
  const s = initial("diagnostics");
  const diagnosed = transition(s, "diagnose");
  assert.equal(diagnosed.source, s.source);
  assert.ok(diagnosed.diagnostic);
  for (const id of ["completion", "correction"]) {
    const start = initial(id);
    const offer = transition(start, "suggest");
    assert.equal(transition(offer, "dismiss").source, start.source);
    assert.throws(() => transition(offer, "accept", "arbitrary input"));
    const applied = transition(offer, "accept", offer.suggestions[0]);
    assert.notEqual(applied.source, start.source);
    assert.deepEqual(transition(applied, "reset"), start);
  }
});
