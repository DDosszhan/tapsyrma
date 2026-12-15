// Each tool works on its own fixed example. The program is always display text.
const points = "points = 4 * 3 + 2\nprint(points)";
const features = [
  {id: "editor", tab: "Editor", title: "Code editor", actions: ["edit"],
    source: "points = 4 * 2 + 2\nprint(points)", replacement: points,
    hint: "Change the multiplier from 2 to 3. Will editing produce any output?"},
  {id: "runtime", tab: "Run-time", title: "Run-time environment", actions: ["run"],
    source: points, output: "14", hint: "Predict the value of points, then run the example."},
  {id: "translator", tab: "Translators", title: "Translators", actions: ["build", "run", "edit"],
    source: points, replacement: "points = 5 * 3 + 2\nprint(points)", output: "14", editedOutput: "17",
    hint: "Build and run the program. Then edit the source and try to run it again."},
  {id: "diagnostics", tab: "Diagnostics", title: "Error diagnostics", actions: ["diagnose"],
    source: "print(total", hint: "Find the missing symbol, then check what the IDE reports."},
  {id: "completion", tab: "Completion", title: "Auto-completion", actions: ["suggest"],
    source: "tot", choices: ["totalPoints", "totalRounds"],
    hint: "Ask the IDE for names that start with the letters you have typed."},
  {id: "correction", tab: "Correction", title: "Auto-correction", actions: ["suggest"],
    source: "pritn(score)", choices: ["print(score)"],
    hint: "Spot the typing mistake, then ask the IDE to suggest a fix."},
  {id: "prettyprint", tab: "Prettyprint", title: "Prettyprint", actions: ["run", "format"],
    source: "score=3+2\nprint(score)", replacement: "score = 3 + 2\nprint(score)", output: "5",
    hint: "Run the example before and after formatting. Compare the results."},
];

export function initial(id) {
  const feature = features.find(item => item.id === id);
  if (!feature) throw new Error("Choose one of the seven IDE features.");
  return {feature, source: feature.source, version: 0, builtVersion: null, output: "",
    suggestions: [], diagnostic: "", formatted: false, feedback: feature.hint};
}

export function transition(state, action, value) {
  const {feature, version, suggestions} = state;
  if (action === "select") return initial(value);
  if (action !== "accept" && value !== undefined) throw new Error("This action needs no extra input.");
  if (action === "reset") return initial(feature.id);
  if (!feature.actions.includes(action) && !((action === "accept" || action === "dismiss") && suggestions.length)) {
    throw new Error("Choose an available action for this feature.");
  }
  switch (action) {
    case "edit":
      if (version) throw new Error("The edit is already applied. Reset to restore the original source.");
      return {...state, source: feature.replacement, version: version + 1, builtVersion: null, output: "",
        feedback: feature.id === "editor"
          ? "You changed 2 to 3. The editor updated the source. To see the result, select Run-time."
          : "You changed 4 to 5. Build the edited source before running it."};
    case "build":
      return {...state, builtVersion: version, output: "",
        feedback: "The translator created an executable. Run it to produce output."};
    case "run":
      if (feature.id === "translator" && state.builtVersion !== version) {
        throw new Error("Build the current source first. Run needs a matching executable.");
      }
      return {...state, output: version ? feature.editedOutput : feature.output,
        feedback: feature.id === "prettyprint" && state.formatted
          ? "The formatted source still prints 5. Only its appearance changed."
          : "The program ran and printed " + (version ? feature.editedOutput : feature.output) + "."};
    case "diagnose":
      return {...state, diagnostic: "Line 1: expected closing parenthesis.",
        feedback: "The diagnostic points to the end of line 1. The source is unchanged."};
    case "suggest":
      if (version) throw new Error("You already accepted a suggestion. Reset to try again.");
      return {...state, suggestions: feature.choices,
        feedback: "Choose a suggestion to apply it, or dismiss it to keep the original source."};
    case "accept":
      if (!suggestions.includes(value)) throw new Error("Choose a suggestion from the list.");
      return {...state, source: value, version: version + 1, suggestions: [],
        feedback: feature.id === "completion" ? "The IDE completed the name as " + value + "."
          : "The IDE corrected the typo in print. Check the change before running a program."};
    case "dismiss":
      return {...state, suggestions: [], feedback: "You dismissed the suggestion. The source is unchanged."};
    case "format":
      return {...state, source: feature.replacement, formatted: true,
        feedback: "Prettyprint added spaces and syntax colours. The calculation is unchanged."};
  }
}

function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text !== undefined) item.textContent = text;
  return item;
}

function button(label, handler) {
  const control = node("button", "", label);
  control.type = "button";
  control.addEventListener("click", handler);
  return control;
}

function renderCode(code, state) {
  const {source, feature, version, formatted} = state;
  const lines = source.split("\n");
  code.replaceChildren();
  lines.forEach((line, index) => {
    if (index) code.append("\n");
    const number = node("span", "ide-line", index + 1);
    number.setAttribute("aria-hidden", "true");
    code.append(number);
    if (formatted) {
      for (const token of line.split(/(\bprint\b|\d+)/)) {
        if (token === "print") code.append(node("span", "ide-call", token));
        else if (/^\d/.test(token)) code.append(node("span", "ide-number", token));
        else code.append(token);
      }
    } else if (version && !index) {
      const original = feature.source.split("\n")[0];
      const position = feature.choices ? 0 : [...line].findIndex((ch, i) => ch !== original[i]);
      const end = feature.choices ? line.length : position + 1;
      code.append(line.slice(0, position), node("mark", "ide-edit", line.slice(position, end)), line.slice(end));
    } else {
      code.append(line);
    }
  });
}

const labels = {edit: "Apply edit", run: "Run", build: "Build", format: "Format", diagnose: "Check code",
  suggest: "Show suggestions", dismiss: "Dismiss", reset: "Reset"};
let instance = 0;

export function mountIde(root) {
  let state = initial("editor");
  const id = "ide-panel-" + (++instance);
  const tabs = node("div", "ide-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "IDE features");
  const picker = node("select", "ide-picker");
  picker.dataset.featureSelect = "";
  picker.setAttribute("aria-label", "IDE feature");
  picker.addEventListener("change", () => apply("select", picker.value));
  features.forEach(({id: featureId, tab, title}, index) => {
    const control = button(tab, () => apply("select", featureId));
    control.dataset.feature = featureId;
    control.setAttribute("role", "tab");
    control.setAttribute("aria-controls", id);
    control.setAttribute("aria-label", title);
    control.addEventListener("keydown", event => {
      const destination = {ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: features.length - 1};
      if (!Object.hasOwn(destination, event.key)) return;
      event.preventDefault();
      const next = tabs.children[(destination[event.key] + features.length) % features.length];
      next.focus();
      next.click();
    });
    tabs.append(control);
    const option = node("option", "", (index + 1) + " · " + title);
    option.value = featureId;
    picker.append(option);
  });
  const panel = node("div", "ide-panel");
  panel.id = id;
  panel.setAttribute("role", "tabpanel");
  const heading = node("h4", "ide-heading");
  const grid = node("div", "ide-workspace");
  const editor = node("div", "ide-editor");
  const sourceLabel = node("div", "ide-label");
  const source = node("pre", "ide-source");
  source.setAttribute("aria-label", "Source code");
  const code = node("code");
  source.append(code);
  editor.append(sourceLabel, source);
  const consolePanel = node("div", "ide-console");
  const output = node("output", "ide-output");
  output.setAttribute("aria-label", "Program output");
  const build = node("div", "ide-build");
  consolePanel.append(node("div", "ide-label", "Output"), output, build);
  grid.append(editor, consolePanel);
  const diagnostics = node("div", "ide-diagnostic");
  diagnostics.setAttribute("role", "status");
  diagnostics.setAttribute("aria-label", "Diagnostics");
  const controls = node("div", "ig-controls ide-actions");
  const options = node("div", "ig-controls ide-options");
  options.setAttribute("role", "group");
  options.setAttribute("aria-label", "Suggestions");
  const feedback = node("div", "ig-status");
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  panel.append(heading, grid, diagnostics, controls, options, feedback);
  root.classList.add("ig-ide");
  root.replaceChildren(tabs, picker, panel);

  function actionButton(action, value) {
    const control = button(value || labels[action], () => apply(action, value));
    control.dataset.action = action;
    if (action === "accept") control.setAttribute("aria-label", "Accept " + value);
    return control;
  }

  function render() {
    const {feature, suggestions, builtVersion, version} = state;
    picker.value = feature.id;
    for (const tab of tabs.children) {
      const selected = tab.dataset.feature === feature.id;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
    }
    panel.setAttribute("aria-label", feature.title);
    if (heading.textContent !== feature.title) {
      heading.textContent = feature.title;
      controls.replaceChildren(...feature.actions.map(action => actionButton(action)), actionButton("reset"));
      controls.firstChild.classList.add("primary");
    }
    sourceLabel.textContent = state.formatted ? "Source · formatted" : "Source · v" + version;
    renderCode(code, state);
    output.textContent = state.output || "No output";
    output.classList.toggle("is-empty", !state.output);
    build.hidden = feature.id !== "translator";
    build.textContent = builtVersion === null ? "Build needed" : "Executable v" + builtVersion + " ready";
    build.classList.toggle("is-built", builtVersion !== null);
    diagnostics.hidden = !state.diagnostic;
    diagnostics.textContent = state.diagnostic;
    options.hidden = !suggestions.length;
    options.replaceChildren();
    if (suggestions.length) {
      options.append(...suggestions.map(value => actionButton("accept", value)), actionButton("dismiss"));
    }
    feedback.classList.remove("is-error");
    feedback.textContent = state.feedback;
  }

  function apply(action, value) {
    try {
      state = transition(state, action, value);
    } catch (error) {
      feedback.classList.add("is-error");
      feedback.textContent = error.message;
      return;
    }
    render();
    if (action === "suggest") options.firstChild.focus();
    if (action === "dismiss" || action === "accept") controls.firstChild.focus();
  }
  render();
}
