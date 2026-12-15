// The fixed boot and interrupt traces model only the classroom examples.
// State belongs to one mounted instance. Input is limited to button actions.
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function action(name, label, onClick) {
  const button = element("button", "", label);
  button.type = "button";
  button.dataset.action = name;
  button.addEventListener("click", onClick);
  return button;
}

function controls(labels, onAction) {
  const row = element("div", "ig-controls ig-sys-controls");
  for (const [id, label] of Object.entries(labels)) {
    row.append(action(id, label, () => onAction(id)));
  }
  return row;
}

function highlight(row, next) {
  for (const button of row.children) {
    button.classList.toggle("primary", button.dataset.action === next);
  }
}

function statusBox() {
  const node = element("div", "ig-status");
  node.setAttribute("role", "status");
  node.setAttribute("aria-live", "polite");
  node.setAttribute("aria-atomic", "true");
  return node;
}

function announce(node, title, text, blocked) {
  node.classList.toggle("is-error", blocked);
  node.replaceChildren(element("strong", "", title + ". "), text);
}

const bootStages = [
  {id: "powered_off", label: "Powered off", next: "power-on", message: "Power on to begin."},
  {id: "hardware_active", label: "Hardware active", next: "next",
    message: "The CPU now has power. It can fetch the first instructions from firmware."},
  {id: "firmware_running", label: "Firmware running", next: "next",
    message: "Firmware prepares the hardware and starts the boot process. The loader can now find the OS on storage."},
  {id: "os_loaded", label: "OS loaded", next: "next",
    message: "The loader copied OS code into RAM. The original stays on storage. The OS still needs to start its services."},
  {id: "application_ready", label: "OS ready", next: "launch-app",
    message: "The OS can now allocate memory and manage devices for an application. Try launching it."},
  {id: "application_running", label: "App running", next: "reset",
    message: "The app uses OS services. Reset to see what stays in non-volatile storage when RAM clears."}
];

export function bootState(index = 0) {
  const step = bootStages[index];
  return {
    stage: step.id, hardware_active: index > 0, firmware_available: true, os_on_storage: true,
    os_in_ram: index >= 3, os_ready: index >= 4, app_running: index === 5, feedback: step.message
  };
}

export function bootStep(state, id) {
  if (id === "reset") return bootState();
  const index = bootStages.findIndex(step => step.id === state.stage);
  if (id === bootStages[index].next) return bootState(index + 1);
  let feedback;
  if (state.app_running) feedback = "The application is already running. Reset to boot again.";
  else if (id === "launch-app") feedback = state.os_in_ram
    ? "The OS is in RAM but its services are not ready. Select Next before launching the app."
    : "The OS is not ready. Load it into RAM and start its services before launching the app.";
  else if (!state.hardware_active) feedback = "Power on the hardware before advancing.";
  else if (id === "power-on") feedback = "The hardware already has power. Continue from the current stage.";
  else feedback = "Boot is complete. Select Launch app to use the OS.";
  return {...state, feedback};
}

function memoryCell(name, label, caption) {
  const box = element("div", "ig-sys-memory");
  const value = element("strong");
  value.dataset.memory = name;
  const strip = element("div", "ig-sys-strip");
  strip.setAttribute("aria-hidden", "true");
  for (let i = 0; i < 6; i++) strip.append(element("span"));
  box.append(element("span", "ig-label", label), strip, value, element("small", "", caption));
  return {box, value};
}

export function mountBoot(root) {
  let state = bootState();
  const steps = element("ol", "ig-sys-steps");
  steps.setAttribute("aria-label", "Boot stages");
  const markers = bootStages.map((step, index) => {
    const item = element("li");
    const number = element("span", "", index);
    number.setAttribute("aria-hidden", "true");
    item.append(number, step.label);
    steps.append(item);
    return item;
  });
  const panel = element("div", "ig-panel ig-sys-memory-map");
  const firmware = memoryCell("firmware", "Firmware", "Non-volatile");
  const storage = memoryCell("storage", "Storage", "Non-volatile");
  const ram = memoryCell("ram", "RAM", "Volatile");
  panel.append(firmware.box, storage.box, ram.box);
  const info = element("div", "ig-sys-services");
  const buttons = controls({
    "power-on": "Power on", next: "Next", "launch-app": "Launch app", reset: "Reset"
  }, id => {
    const updated = bootStep(state, id);
    const blocked = id !== "reset" && updated.stage === state.stage;
    state = updated;
    render(blocked);
  });
  const status = statusBox();
  root.append(steps, panel, info, buttons, status);

  function render(blocked = false) {
    const active = bootStages.findIndex(step => step.id === state.stage);
    root.dataset.stage = state.stage;
    markers.forEach((item, i) => {
      if (i === active) item.setAttribute("aria-current", "step");
      else item.removeAttribute("aria-current");
      item.classList.toggle("ig-sys-done", i < active);
      item.firstChild.textContent = i < active ? "✓" : String(i);
    });
    firmware.value.textContent = state.stage === "firmware_running" ? "Running" : "Stored";
    storage.value.textContent = "OS stored";
    ram.value.textContent = state.app_running ? "OS + app" : state.os_in_ram ? "OS copy" : "No OS";
    ram.box.classList.toggle("ig-sys-empty", !state.os_in_ram);
    const focus = [null, null, firmware, ram, ram, ram][active];
    for (const cell of [firmware, storage, ram]) {
      cell.box.classList.toggle("ig-sys-active", cell === focus);
    }
    info.replaceChildren(
      element("span", "", state.hardware_active ? "Hardware on" : "Hardware off"),
      element("span", "", state.os_ready ? "OS services ready" : "OS services unavailable"),
      element("span", "", state.app_running ? "App running" : "App closed")
    );
    highlight(buttons, bootStages[active].next);
    announce(status, bootStages[active].label, state.feedback, blocked);
  }
  render();
}

const events = {
  LOW: {source: "Printer status", priority: 1, result: "The ISR reads the printer status."},
  EQUAL: {source: "Timer event", priority: 2, result: "The ISR records a timer tick."},
  HIGH: {source: "Keyboard input", priority: 3, result: "The ISR copies the key code into the input buffer."},
  HIGH2: {source: "Scanner complete", priority: 3, result: "The ISR marks the scanned data as ready."}
};
const interruptPhases = {
  running: {label: "Running", next: "boundary", guide: "Complete an instruction to check pending requests."},
  selected: {label: "Request selected", next: "save", guide: "Save the task context before running the ISR."},
  saved: {label: "Context saved", next: "service", guide: "Run the interrupt service routine (ISR) before restoring the saved task."},
  serviced: {label: "ISR complete", next: "restore", guide: "Restore the saved context to resume the task."}
};

export function interruptState() {
  return {
    phase: "running", task: "Background task", priority: 2, pc: 100, acc: 7,
    queue: [], selected: null, saved: null, counter: 0,
    feedback: "Generate a request or complete an instruction."
  };
}

// The queue is kept in arrival order. Strict comparison preserves the first arrival on ties.
function eligibleRequest(state) {
  let best = null;
  for (const event of state.queue) {
    if (event.priority > (best?.priority ?? state.priority)) best = event;
  }
  return best;
}

export function interruptStep(state, id, preset) {
  const {phase, task, priority, pc, acc, queue, counter, selected} = state;
  if (id === "reset") return interruptState();
  if (id === "generate") {
    if (!Object.hasOwn(events, preset)) return {...state, feedback: "Choose a preset event."};
    if (queue.length >= 6) return {...state, feedback: "All six queue slots are full. Handle a request to make space."};
    const event = events[preset];
    const added = {source: event.source, priority: event.priority, seq: counter + 1};
    return {...state, queue: [...queue, added], counter: added.seq,
      feedback: `Request ${added.seq} for ${added.source.toLowerCase()} joined the queue. ${interruptPhases[phase].guide}`};
  }
  if (id === "boundary" && phase === "running") {
    const chosen = eligibleRequest(state);
    const step = `PC advances from ${pc} to ${pc + 4}. `;
    if (!chosen) {
      const reason = queue.length ? `No request exceeds priority ${priority}. The task continues.`
        : "The queue is empty, so the task continues.";
      return {...state, pc: pc + 4, feedback: step + reason};
    }
    const tied = queue.some(e => e !== chosen && e.priority === chosen.priority);
    return {...state, phase: "selected", selected: chosen, pc: pc + 4, queue: queue.filter(e => e !== chosen),
      feedback: step + `${chosen.source} has priority ${chosen.priority}, higher than ${priority}.`
        + (tied ? " The earliest arrival wins the tie." : "")};
  }
  if (id === "save" && phase === "selected") {
    return {...state, phase: "saved", saved: {pc, acc, task, priority},
      feedback: `PC ${pc} and ACC ${acc} are safe. The ISR can now use the registers.`};
  }
  if (id === "service" && phase === "saved") {
    const event = Object.values(events).find(item => item.source === selected.source);
    return {...state, phase: "serviced", pc: 804, acc: 2,
      feedback: `${event.result} The ISR uses PC 804 and ACC 2. The task’s saved registers stay unchanged.`};
  }
  if (id === "restore" && phase === "serviced") {
    return {...state, ...state.saved, phase: "running", selected: null, saved: null,
      feedback: `${state.saved.task} resumes with PC ${state.saved.pc} and ACC ${state.saved.acc}. Pending requests wait for the next boundary.`};
  }
  if (id === "finish-task" && phase === "running") {
    return {...state, task: "Idle", priority: 0, pc: 0, acc: 0,
      feedback: "The CPU is idle at priority 0. Complete an instruction to check any waiting requests."};
  }
  return {...state, feedback: interruptPhases[phase].guide};
}

function registerTable() {
  const table = element("table", "ig-sys-registers");
  table.setAttribute("aria-label", "CPU registers and saved context");
  const head = table.createTHead().insertRow();
  for (const label of ["Context", "Task", "Priority", "PC", "ACC"]) {
    const column = element("th", "", label);
    column.scope = "col";
    head.append(column);
  }
  const body = table.createTBody();
  function row(label, name) {
    const line = body.insertRow();
    const heading = element("th", "", label);
    heading.scope = "row";
    line.append(heading);
    line.dataset.context = name;
    const cells = ["task", "priority", "pc", "acc"].map(key => {
      const cell = line.insertCell();
      cell.dataset.register = key;
      return cell;
    });
    return data => {
      for (const cell of cells) cell.textContent = data?.[cell.dataset.register] ?? "—";
      line.classList.toggle("ig-sys-empty", !data);
    };
  }
  return {table, current: row("CPU", "cpu"), saved: row("Saved", "saved")};
}

function waitingReason(state, event, next) {
  if (state.phase !== "running") return "Waiting for restore";
  if (event.priority <= state.priority) {
    return event.priority === state.priority ? "Same priority as task" : "Lower priority than task";
  }
  if (event === next) return "Next at boundary";
  return next.priority === event.priority ? "Earlier arrival first" : "Higher priority first";
}

export function mountInterrupts(root) {
  let state = interruptState();
  const registers = registerTable();
  const selected = element("div", "ig-sys-selected");
  const note = element("small", "", "PC = program counter · ACC = accumulator. Each instruction advances the PC by 4 in this model.");
  const display = element("div", "ig-panel ig-sys-display");
  display.append(registers.table, selected, note);

  const eventsPanel = element("div", "ig-sys-events");
  const presets = element("div", "ig-sys-presets");
  for (const [id, event] of Object.entries(events)) {
    const button = action("generate", event.source, () => run("generate", id));
    button.dataset.event = id;
    button.append(element("span", "", "Priority " + event.priority));
    presets.append(button);
  }
  eventsPanel.append(element("h4", "", "Generate a request"), presets);
  const pending = element("div", "ig-sys-pending");
  const queueTitle = element("h4");
  const list = element("ol", "ig-sys-queue");
  list.setAttribute("aria-label", "Pending requests in arrival order");
  const empty = element("small", "", "No requests waiting. Higher numbers have priority. The first arrival wins a tie.");
  pending.append(queueTitle, empty, list);

  const buttons = controls({
    boundary: "Complete instruction", save: "Save context", service: "Run ISR",
    restore: "Restore", "finish-task": "Finish task", reset: "Reset"
  }, run);
  const status = statusBox();
  root.append(eventsPanel, pending, display, buttons, status);

  function run(id, event) {
    const updated = interruptStep(state, id, event);
    const blocked = id === "generate" ? updated.counter === state.counter
      : id !== "reset" && id !== interruptPhases[state.phase].next && !(id === "finish-task" && state.phase === "running");
    state = updated;
    render(blocked);
  }

  function render(blocked = false) {
    const phase = interruptPhases[state.phase];
    root.dataset.phase = state.phase;
    queueTitle.textContent = `Pending requests · ${state.queue.length}/6`;
    empty.hidden = Boolean(state.queue.length);
    list.hidden = !state.queue.length;
    const next = eligibleRequest(state);
    list.replaceChildren(...state.queue.map(event => {
      const line = element("li");
      const reason = waitingReason(state, event, next);
      line.append(element("span", "ig-sys-arrival", "#" + event.seq),
        element("strong", "", event.source), element("span", "", "Priority " + event.priority),
        element("small", "", reason));
      if (state.phase === "running" && event === next) line.classList.add("ig-sys-active");
      return line;
    }));
    const request = state.selected;
    registers.current(state.phase === "serviced" ? {...state, task: "ISR", priority: request.priority} : state);
    registers.saved(state.saved);
    selected.textContent = request
      ? `Selected #${request.seq} · ${request.source} · Priority ${request.priority}`
      : "No request selected";
    selected.classList.toggle("ig-sys-active", Boolean(request));
    highlight(buttons, phase.next);
    announce(status, phase.label, state.feedback, blocked);
  }
  render();
}
