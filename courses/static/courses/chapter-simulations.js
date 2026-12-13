// Only reviewed, server-validated simulation data reaches these components.
const find = (root, key) => root.querySelector(`[data-${key}]`);
const action = (root, key) => root.querySelector(`[data-action="${key}"]`);
const motion = window.matchMedia("(prefers-reduced-motion: no-preference)");
const svgNS = "http://www.w3.org/2000/svg";

function element(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function memory(root, {initial}) {
  const ram = find(root, "ram");
  const list = find(root, "allocation-list");
  const icons = {OS: "chip", Browser: "browser", Editor: "editor"};
  const cells = Array.from({length: initial.capacity_gib}, () => {
    const cell = element("span");
    ram.append(cell);
    return cell;
  });
  const rows = Object.keys(icons).concat("Free").map(name => {
    const row = element("div");
    row.dataset.owner = name;
    const amount = element("dd");
    row.append(element("dt", name), amount);
    list.append(row);
    return {name, amount, row};
  });

  function render(editorOpen) {
    const sizes = {...initial.allocations};
    if (!editorOpen) sizes.Editor = 0;
    const used = Object.values(sizes).reduce((sum, n) => sum + n, 0);
    sizes.Free = initial.capacity_gib - used;
    let index = 0;
    for (const {name, amount, row} of rows) {
      amount.textContent = `${sizes[name]} GiB`;
      row.classList.toggle("released", sizes[name] === 0);
      for (let count = 0; count < sizes[name]; count++) {
        const cell = cells[index++];
        if (cell.dataset.owner === name) continue;
        cell.dataset.owner = name;
        cell.replaceChildren();
        if (name !== "Free") {
          const icon = document.createElementNS(svgNS, "svg");
          icon.setAttribute("viewBox", "0 0 24 24");
          icon.setAttribute("class", "unit-icon");
          const shape = document.createElementNS(svgNS, "use");
          shape.setAttribute("href", "#unit-" + icons[name]);
          icon.append(shape);
          cell.append(icon);
        }
      }
    }
    const summary = find(root, "chapter-status");
    const usedText = element("span", `${used} GiB used`);
    const freeText = element("span", `${sizes.Free} GiB free`);
    usedText.dataset.used = used;
    freeText.dataset.free = sizes.Free;
    summary.replaceChildren(editorOpen ? "" : `Editor released ${initial.allocations.Editor} GiB. `,
                            usedText, ", ", freeText, ".");
    action(root, "close").disabled = !editorOpen;
  }
  action(root, "close").addEventListener("click", () => render(false));
  action(root, "reset").addEventListener("click", () => render(true));
  render(true);
}

function disk(root, spec) {
  const grid = find(root, "block-grid");
  const slots = spec.initial_blocks.map((file, i) => {
    const slot = element("div");
    slot.setAttribute("role", "listitem");
    slot.append(element("small", String(i + 1).padStart(2, "0")));
    const tile = element("strong", file ?? "Free");
    tile.dataset.block = file ?? "free";
    slot.append(tile);
    grid.append(slot);
    return slot;
  });
  for (const file of new Set(spec.initial_blocks.filter(Boolean))) {
    const key = element("span", "File " + file);
    key.dataset.block = file;
    find(root, "disk-key").append(key);
  }

  // The slots stay numbered. Match each piece in file order so that only its
  // tile travels, even when the responsive grid wraps onto several rows.
  function render(organised, animate = true) {
    const blocks = organised ? spec.final_blocks : spec.initial_blocks;
    const pieces = new Map();
    for (const slot of slots) {
      const tile = slot.lastElementChild;
      const key = tile.dataset.block;
      if (!pieces.has(key)) pieces.set(key, []);
      pieces.get(key).push({tile, from: tile.getBoundingClientRect()});
      tile.getAnimations?.().forEach(animation => animation.cancel());
    }
    const transfers = blocks.map((file, index) => {
      const slot = slots[index];
      const piece = pieces.get(file ?? "free").shift();
      if (file) slot.dataset.file = file;
      else delete slot.dataset.file;
      slot.setAttribute("aria-label", `Block ${index + 1}, ${file ? "file " + file : "free"}`);
      return {...piece, slot, file};
    });
    for (const {tile, slot} of transfers) slot.append(tile);
    if (animate && motion.matches) {
      for (const {file, tile, from} of transfers) {
        if (!file || !tile.animate) continue;
        const to = tile.getBoundingClientRect();
        const x = from.left - to.left;
        const y = from.top - to.top;
        if (x || y) tile.animate([
          {transform: `translate(${x}px, ${y}px)`, zIndex: 1},
          {transform: "translate(0, 0)", zIndex: 1},
        ], {duration: 480, easing: "cubic-bezier(.25,.75,.25,1)"});
      }
    }
    const runs = blocks.filter((value, i) => value && value !== blocks[i - 1]).length;
    const free = blocks.filter(file => file === null).length;
    find(root, "run-label").textContent = organised ? "Contiguous files" : "Fragmented files";
    find(root, "chapter-status").textContent = `${runs} file runs, ${free} free blocks, ${blocks.length} total blocks.`;
    action(root, "defragment").disabled = organised;
  }
  action(root, "defragment").addEventListener("click", () => render(true));
  action(root, "reset").addEventListener("click", () => render(false));
  render(false, false);
}

function library(root, {initial}) {
  const apps = find(root, "apps");
  const libraries = find(root, "copies");
  const embedded = initial.apps * (initial.app_mib + initial.library_mib);
  const shared = initial.apps * initial.app_mib + initial.library_mib;
  const panel = root.querySelector(".lab-library");
  for (let i = 1; i <= initial.apps; i++) {
    const app = element("div");
    app.append(element("strong", `App ${i}`), element("span", `${initial.app_mib} MiB`));
    apps.append(app);
  }

  function render(mode) {
    if (panel.dataset.mode === mode) return;
    const sharing = mode === "shared";
    const copies = sharing ? 1 : initial.apps;
    const size = sharing ? shared : embedded;
    panel.dataset.mode = mode;
    for (const option of ["embedded", "shared"]) {
      action(root, option).setAttribute("aria-pressed", String(mode === option));
    }
    libraries.replaceChildren();
    for (let i = 0; i < copies; i++) {
      const tile = element("div");
      tile.append(element("strong", sharing ? "Shared DLL" : "Library"),
                  element("span", `${initial.library_mib} MiB`));
      libraries.append(tile);
    }
    find(root, "storage-total").textContent = `${size} MiB total`;
    find(root, "storage-saving").textContent = sharing
      ? `${embedded - shared} MiB saved` : `${copies} library copies`;
    find(root, "chapter-status").textContent = sharing
      ? `One library copy, ${size} MiB total. Sharing saves ${embedded - shared} MiB.`
      : `Each app stores its own copy. ${initial.apps} × (${initial.app_mib} + ${initial.library_mib}) = ${size} MiB.`;
  }
  for (const mode of ["embedded", "shared"]) {
    action(root, mode).addEventListener("click", () => render(mode));
  }
  action(root, "reset").addEventListener("click", () => render(initial.mode));
  render(initial.mode);
}

const components = new Map([["os-memory", memory], ["hdd-defrag", disk], ["dll-sharing", library]]);
async function mount(lab) {
  const name = lab.dataset.simulation;
  const root = find(lab, "chapter-controls");
  let setup = components.get(name);
  if (!setup) {
    const {translationLabs} = await import(document.getElementById("chapter-labs").dataset.translationSrc);
    if (Object.hasOwn(translationLabs, name)) setup = translationLabs[name];
  }
  if (!setup) return;
  setup(root, JSON.parse(root.querySelector('script[type="application/json"]').textContent));
  lab.hidden = false;
  const diagram = lab.previousElementSibling;
  const reference = root.querySelector(".lab-diagram");
  if (reference && diagram?.matches(".lesson-diagram") &&
      diagram.querySelector("img")?.getAttribute("src") === reference.dataset.diagramSrc) {
    diagram.hidden = true;
  }
}

for (const lab of document.querySelectorAll(".chapter-lab[data-simulation]")) {
  mount(lab).catch(() => {
    // An unsupported browser or unavailable module must leave the original SVG readable.
    lab.hidden = true;
    console.warn("Could not open the simulation. The original diagram is available.");
  });
}
