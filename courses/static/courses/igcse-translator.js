// Four fixed SHOW statements per preset. The simulated build contains display values only.
const presets = new Map([
  ["two_errors", ["10", "", "Ready", "?"]],
  ["valid", ["10", "20", "Ready", "Done"]],
  ["changed", ["12", "20", "Ready", "Done"]],
]);
const modes = new Map([["compiler", "Compiler"], ["interpreter", "Interpreter"]]);
const active = state => ["compiling", "interpreting", "executing"].includes(state.phase);
const canRun = state => state.mode === "compiler" && state.executable !== null && !active(state);

function clearTrace() {
  return {line_index: 0, line_states: Array(4).fill("not_reached"), errors: [], output: []};
}

export function initialTranslatorState() {
  return {
    mode: "compiler", preset: "two_errors", phase: "idle", ...clearTrace(), executable: null,
    translation_steps: 0, build_attempts: 0, completed_runs: 0, feedback: "Choose Start to begin.",
  };
}

export function advanceTranslator(state, action) {
  const reject = feedback => ({...state, feedback});
  const {type, value} = action || {};
  if (type === "RESET") return initialTranslatorState();
  if (type === "SET_MODE" || type === "SET_PRESET") {
    if (active(state)) return reject("Finish the current operation or choose Reset first.");
    if (type === "SET_MODE") {
      if (!modes.has(value)) return reject("Choose Compiler or Interpreter.");
      if (value === state.mode) return state;
      return {...initialTranslatorState(), mode: value, preset: state.preset};
    }
    if (!presets.has(value)) return reject("Choose a source preset from the list.");
    if (value === state.preset) return state;
    const fresh = {...initialTranslatorState(), mode: state.mode, preset: value};
    if (state.executable) fresh.feedback = "The source changed. Compile it again to build a new executable.";
    return fresh;
  }
  if (type === "START") {
    if (active(state)) return reject("Use Step to continue the current operation.");
    const compiler = state.mode === "compiler";
    return {
      ...state, ...clearTrace(), executable: null, phase: compiler ? "compiling" : "interpreting",
      build_attempts: state.build_attempts + (compiler ? 1 : 0),
      feedback: compiler
        ? "Choose Step to check each statement. The program will run only after a successful build."
        : "Choose Step to translate and run one statement at a time. Watch the program output.",
    };
  }
  if (type === "RUN_EXECUTABLE") {
    if (!canRun(state)) return reject("You need a successful build before running the executable.");
    return {...state, ...clearTrace(), phase: "executing",
      feedback: "Choose Step to run the saved operations. Watch the translation count stay the same."};
  }
  if (type !== "STEP") return reject("Choose one of the available actions.");
  if (!active(state)) return reject("Start a build or a run before stepping.");

  const i = state.line_index;
  const next = {...state, line_index: i + 1, line_states: [...state.line_states]};
  const source = presets.get(state.preset);
  const line = i + 1;
  const building = state.phase === "compiling";
  const translating = state.phase !== "executing";
  const operand = translating ? source[i] : state.executable[i];
  if (translating) next.translation_steps++;
  const error = operand === "" ? "Missing value" : operand === "?" ? "Invalid value" : null;
  if (error) {
    next.line_states[i] = "error";
    next.errors = [...state.errors, {line, message: error}];
    if (!building) {
      next.phase = "interpret_error";
      next.feedback = `The interpreter stopped at line ${line}. Earlier output remains. Later statements never ran.`;
      return next;
    }
    next.feedback = `The compiler found an error on line ${line}. Keep stepping to check the remaining source.`;
  } else if (building) {
    next.line_states[i] = "checked";
    next.feedback = `The compiler checked line ${line}. Checking the source produces no program output.`;
  } else {
    next.line_states[i] = "executed";
    next.output = [...state.output, operand];
    next.feedback = translating
      ? `The interpreter translated and ran line ${line}, displaying “${operand}”.`
      : `Saved operation ${line} displayed “${operand}” without further translation.`;
  }
  if (line < source.length) return next;
  if (building && next.errors.length) {
    next.phase = "compile_error";
    next.feedback = "The compiler found both errors and built no executable. Try the same source with Interpreter.";
  } else if (building) {
    next.phase = "compiled";
    next.executable = [...source];
    next.feedback = "Build complete. Choose Run executable, then Step to produce output.";
  } else {
    next.phase = "run_complete";
    next.completed_runs++;
    next.feedback = translating
      ? "Run complete. Choose Interpret again to see all four statements translated again."
      : "Run complete. Choose Run executable again to reuse this build without translating the source.";
  }
  return next;
}

function element(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function mountTranslator(root) {
  let state = initialTranslatorState();
  const settings = element("div", "ig-tr-settings");
  function selector(label, key, choices, type) {
    const field = element("label", "ig-tr-field", label);
    const select = element("select");
    select.dataset[key] = "";
    for (const [value, caption] of choices) {
      const option = element("option", "", caption);
      option.value = value;
      select.append(option);
    }
    select.addEventListener("change", () => dispatch({type, value: select.value}));
    field.append(select);
    settings.append(field);
    return select;
  }
  const mode = selector("Translator", "mode", modes, "SET_MODE");
  const preset = selector("Preset", "preset", [
    ["two_errors", "Two errors"], ["valid", "Valid source"], ["changed", "Changed source"],
  ], "SET_PRESET");

  const bench = element("div", "ig-tr-bench");
  const editor = element("div", "ig-tr-editor");
  const title = element("div", "ig-tr-title");
  const phase = element("span", "ig-tr-phase");
  title.append(element("strong", "", "Source"), phase);
  editor.append(title);
  const rows = Array.from({length: 4}, (_, i) => {
    const row = element("div", "ig-tr-row");
    const code = element("code");
    const value = element("span");
    code.append("SHOW", value);
    const status = element("span", "ig-tr-row-status");
    row.append(element("span", "ig-tr-number", i + 1), code, status);
    editor.append(row);
    return {row, value, status};
  });

  const results = element("div", "ig-tr-results");
  const errors = element("div", "ig-tr-errors");
  errors.setAttribute("aria-live", "polite");
  errors.setAttribute("aria-atomic", "true");
  const output = element("div", "ig-tr-output");
  output.setAttribute("aria-live", "polite");
  const artifact = element("span", "ig-tr-artifact");
  function readout(label, value) {
    const item = element("div", "ig-tr-readout");
    item.append(element("strong", "ig-label", label), value);
    results.append(item);
  }
  readout("Program output", output);
  readout("Errors", errors);
  readout("Simulated executable", artifact);
  bench.append(editor, results);

  const counters = element("div", "ig-tr-counts");
  const metrics = [
    ["translation_steps", "Translations"], ["build_attempts", "Build attempts"], ["completed_runs", "Completed runs"],
  ].map(([key, caption]) => {
    const item = element("div");
    const number = element("strong");
    item.append(number, element("span", "", caption));
    counters.append(item);
    return [key, number];
  });

  const controls = element("div", "ig-controls ig-tr-actions");
  function button(label, type) {
    const node = element("button", "", label);
    node.type = "button";
    node.dataset.action = type.toLowerCase().replaceAll("_", "-");
    node.addEventListener("click", () => dispatch({type}));
    controls.append(node);
    return node;
  }
  const start = button("Compile", "START");
  const step = button("Step", "STEP");
  const run = button("Run executable", "RUN_EXECUTABLE");
  button("Reset", "RESET");
  const feedback = element("div", "ig-status");
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  feedback.setAttribute("aria-atomic", "true");
  const phases = {
    idle: "Ready", compiling: "Checking", interpreting: "Interpreting", compiled: "Built",
    executing: "Running build", run_complete: "Finished", interpret_error: "Stopped", compile_error: "Build failed",
  };
  const labels = {not_reached: "Not reached", checked: "Checked", error: "Error", executed: "Executed"};

  function dispatch(action) {
    const focused = document.activeElement;
    const previous = state;
    state = advanceTranslator(state, action);
    mode.value = state.mode;
    preset.value = state.preset;
    mode.disabled = preset.disabled = start.disabled = active(state);
    start.textContent = state.mode === "compiler" ? "Compile" : "Interpret";
    step.disabled = !active(state);
    run.disabled = !canRun(state);
    const primary = active(state) ? step : canRun(state) ? run : start;
    for (const control of [start, step, run]) control.classList.toggle("primary", control === primary);
    phase.textContent = phases[state.phase];
    rows.forEach(({row, value, status}, i) => {
      const operand = presets.get(state.preset)[i];
      value.textContent = operand ? " " + operand : "";
      const next = active(state) && state.line_index === i;
      if (next) row.setAttribute("aria-current", "step");
      else row.removeAttribute("aria-current");
      row.dataset.state = state.line_states[i];
      status.textContent = next ? "Next" : labels[state.line_states[i]];
    });
    if (state.output !== previous.output) {
      output.classList.toggle("ig-tr-empty", !state.output.length);
      output.textContent = state.output.length ? state.output.join("  ") : "No output";
    }
    if (state.errors !== previous.errors) {
      errors.replaceChildren(...state.errors.map(error =>
        element("div", "ig-tr-error", `Line ${error.line} · ${error.message}`)));
      if (!state.errors.length) errors.textContent = "None detected";
    }
    artifact.textContent = state.executable ? "Available" : "None";
    artifact.classList.toggle("ig-tr-ready", Boolean(state.executable));
    for (const [key, node] of metrics) node.textContent = state[key];
    feedback.textContent = state.feedback === "Choose Start to begin."
      ? `Choose ${start.textContent}, then Step. A translation counts even if the statement contains an error.`
      : state.feedback;
    feedback.classList.toggle("is-error", state.errors.length > 0);
    if (focused?.disabled && controls.contains(focused)) primary.focus({preventScroll: true});
  }

  root.classList.add("ig-tr");
  root.replaceChildren(settings, bench, counters, controls, feedback);
  dispatch({type: "RESET"});
}
