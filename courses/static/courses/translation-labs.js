/* The only executable transitions are these fixed traces. All source is displayed as text. */
const find = (root, name) => root.querySelector("[data-" + name + "]");
const action = (root, name) => root.querySelector('[data-action="' + name + '"]');
const on = (root, name, handler) => action(root, name).addEventListener("click", handler);
const status = (root, message) => { find(root, "chapter-status").textContent = message; };

function setCode(node, statement) {
  if (node.textContent === statement) return;
  const tokens = statement.split(/(\b(?:DISPLAY|DISPLY|for|in|print|public|class|static|void|String|\d+)\b)/g);
  node.replaceChildren(...tokens.map((token, i) => {
    if (i % 2 === 0) return token;
    const span = document.createElement("span");
    span.className = /^\d/.test(token) ? "trace-literal" : "trace-keyword";
    span.textContent = token;
    return span;
  }));
}

function codeLines(container, source, toggleBreakpoint) {
  return source.map((statement, index) => {
    const line = index + 1;
    const row = document.createElement("li");
    const number = document.createElement(toggleBreakpoint ? "button" : "span");
    number.className = "trace-number";
    number.textContent = line;
    if (toggleBreakpoint) {
      number.type = "button";
      number.setAttribute("aria-label", "Breakpoint at line " + line);
      number.addEventListener("click", () => toggleBreakpoint(line));
    } else {
      number.setAttribute("aria-hidden", "true");
    }
    const code = document.createElement("code");
    setCode(code, statement);
    row.append(number, code);
    container.append(row);
    return {row, line, number, code};
  });
}

function markCurrent(row, current) {
  row.classList.toggle("simulation-current", current);
  if (current) row.setAttribute("aria-current", "step");
  else row.removeAttribute("aria-current");
}

function showCorrection(root, corrected, part) {
  const button = action(root, "fix");
  button.setAttribute("aria-pressed", String(corrected));
  button.textContent = corrected ? "Undo fix" : "Fix the " + part;
  button.title = corrected ? "Restore the original " + part : button.textContent;
}

function translator(root, spec) {
  const choices = find(root, "translator-choice");
  const source = find(root, "source");
  const lines = codeLines(source, spec.source);
  let corrected = spec.initial.fixed;
  let step = spec.initial.step;
  choices.value = spec.initial.mode;

  function render() {
    const trace = spec.traces[choices.value + (corrected ? "_fixed" : "_bug")];
    const state = trace[step];
    const keyword = spec.source[2];
    setCode(lines[2].code, corrected ? keyword.replace(/^DISPLY\b/, "DISPLAY") : keyword);
    for (const {row, line} of lines) {
      markCurrent(row, (state.error_line || state.line) === line);
      row.classList.toggle("is-error", state.error_line === line);
    }
    source.classList.toggle("is-analysing", state.status === "analysing");
    const label = find(root, "trace-label");
    label.classList.toggle("is-error", Boolean(state.error_line));
    label.textContent = state.error_line ? "Error · line " + state.error_line :
      state.line ? "Line " + state.line : state.status;
    find(root, "trace-count").textContent = "Step " + step + " of " + (trace.length - 1);
    find(root, "output").textContent = state.output.join(", ");

    const messages = {
      ready: choices.value === "compiler" ? "Ready to check the entire program." :
        "This teaching interpreter executes one statement at a time.",
      analysing: "Analysing the entire program.",
      built: "Compilation succeeded. The program is ready to run.",
      finished: "Program finished.",
    };
    if (state.error_line) status(root, "Error at line " + state.error_line + ". " +
      (choices.value === "compiler" ? "Compilation stopped before execution." : "Execution stopped here."));
    else status(root, messages[state.status] || "Executed line " + state.line + ".");
    action(root, "step").disabled = step === trace.length - 1;
    showCorrection(root, corrected, "keyword");
  }
  function reset() { step = spec.initial.step; render(); }
  choices.addEventListener("change", reset);
  on(root, "step", () => { step += 1; render(); });
  on(root, "fix", () => { corrected = !corrected; reset(); });
  on(root, "reset", reset);
  render();
}

function java(root, spec) {
  const platform = find(root, "platform");
  const compatible = find(root, "compatible");
  const stages = root.querySelectorAll("[data-stage]");
  const output = find(root, "output");
  setCode(find(root, "source"), spec.source);
  let compiled;

  function render(message, ran = false) {
    find(root, "bytecode").textContent = compiled ? "Main.class" : "";
    find(root, "runtime").textContent = platform.value;
    output.textContent = ran ? String(6 * 7) : "";
    const current = ran ? 2 : compiled ? 1 : 0;
    stages.forEach((stage, index) => {
      stage.classList.toggle("is-past", index < current);
      if (index === current) stage.setAttribute("aria-current", "step");
      else stage.removeAttribute("aria-current");
    });
    action(root, "compile").classList.toggle("simulation-primary", !compiled);
    action(root, "run").classList.toggle("simulation-primary", compiled);
    status(root, message);
  }
  function reset() {
    compiled = spec.initial.compiled;
    platform.value = spec.initial.platform || "";
    compatible.checked = spec.initial.compatible;
    render("Ready to compile Main.java.");
  }
  function runtimeChanged() { render("Runtime selection changed."); }
  platform.addEventListener("change", runtimeChanged);
  compatible.addEventListener("change", runtimeChanged);
  on(root, "compile", () => {
    compiled = true;
    render("Compiled to JVM bytecode.");
  });
  on(root, "run", () => {
    if (!compiled) render("Compile to create Main.class first.");
    else if (!platform.value || !compatible.checked) render("Choose a platform with a compatible JVM.");
    else render("Ran Main.class on " + platform.value + ".", true);
  });
  on(root, "reset", reset);
  reset();
}

function debuggerTrace(spec, corrected) {
  const before = corrected ? spec.trace_before_assignment_fixed : spec.trace_before_assignment_bug;
  const after = corrected ? spec.trace_after_assignment_fixed : spec.trace_after_assignment_bug;
  const states = [{line: 1}, {line: 2, total: 0}];
  before.forEach(({value, total}, index) => {
    states.push({line: 3, value, total}, {line: 2, value, total: after[index]});
  });
  const {value, total} = states.at(-1);
  states.push({line: 4, value, total}, {line: null, value, total, output: total});
  return states;
}

function debuggerComponent(root, spec) {
  const breakpoints = new Set(spec.initial.breakpoints);
  let corrected = spec.initial.fixed;
  let trace = debuggerTrace(spec, corrected);
  let cursor = spec.initial.cursor;
  let pausedAt = -1;
  const lines = codeLines(find(root, "code-lines"), spec.code, line => {
    if (breakpoints.has(line)) breakpoints.delete(line);
    else breakpoints.add(line);
    render();
  });

  function render() {
    const state = trace[cursor];
    for (const {row, line, number} of lines) {
      markCurrent(row, state.line === line);
      number.setAttribute("aria-pressed", String(breakpoints.has(line)));
    }
    setCode(lines[2].code, corrected ? spec.fixed_line_3 : spec.code[2]);
    find(root, "trace-label").textContent = state.line ? "Line " + state.line : "Finished";
    find(root, "total").textContent = state.total ?? "";
    find(root, "value").textContent = state.value ?? "";
    find(root, "watch").textContent = "total" in state && "value" in state ? state.total + state.value : "";
    find(root, "output").textContent = state.output ?? "";
    status(root, state.line ? "Paused before line " + state.line + "." : "Program finished.");
    action(root, "step").disabled = action(root, "run").disabled = state.line === null;
    showCorrection(root, corrected, "assignment");
  }
  function reset() {
    trace = debuggerTrace(spec, corrected);
    cursor = spec.initial.cursor;
    pausedAt = -1;
    render();
  }
  on(root, "step", () => { cursor += 1; pausedAt = cursor; render(); });
  on(root, "run", () => {
    const start = pausedAt === cursor ? cursor + 1 : cursor;
    const next = trace.findIndex((state, index) => index >= start && breakpoints.has(state.line));
    cursor = next < 0 ? trace.length - 1 : next;
    pausedAt = cursor;
    render();
  });
  on(root, "fix", () => { corrected = !corrected; reset(); });
  on(root, "reset", reset);
  render();
}

export const translationLabs = {
  translator_error_demo: translator,
  java_pipeline: java,
  ide_debugger: debuggerComponent,
};
