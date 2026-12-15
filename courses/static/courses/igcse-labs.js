// Module names and exports are application code. The package only supplies the activity ID.
const activities = new Map([
  ["SIM01", ["igcse-system-labs.js", "mountBoot"]],
  ["SIM02", ["igcse-system-labs.js", "mountInterrupts"]],
  ["SIM03", ["igcse-translator.js", "mountTranslator"]],
  ["SIM04", ["igcse-ide.js", "mountIde"]],
]);

async function mount(card) {
  const activity = activities.get(card.dataset.igLab);
  if (!activity) return;
  const [file, entry] = activity;
  const module = new URL(file, import.meta.url);
  const versioned = new URL(card.dataset.module, document.baseURI);
  if (versioned.origin !== module.origin || versioned.pathname !== module.pathname) return;
  module.search = versioned.search;
  const api = await import(module.href);
  const stage = card.querySelector(".ig-stage");
  await api[entry](stage);
  stage.hidden = false;
  card.querySelector(".ig-fallback").hidden = true;
  const diagrams = card.querySelector(".ig-diagrams");
  if (diagrams) diagrams.open = false;
  card.dataset.ready = "true";
}

for (const card of document.querySelectorAll("[data-ig-lab]")) {
  mount(card).catch(() => { card.dataset.ready = "false"; });
}
