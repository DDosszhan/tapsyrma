(() => {
  "use strict";
  const page = document.querySelector("[data-pf-unit]");
  if (!page) return;
  // The readable static walkthrough remains available when scripts are disabled.
  for (const frame of page.querySelectorAll("iframe[data-interactive-src]")) {
    frame.src = frame.dataset.interactiveSrc;
  }
  const sessionData = document.getElementById("processor-sessions");
  if (!sessionData) return; // Read-only teacher preview.
  const sessions = JSON.parse(sessionData.textContent);
  const csrf = page.querySelector("[name=csrfmiddlewaretoken]").value;
  const confirmation = page.querySelector("[data-confirm]");
  const review = page.querySelector("[data-review]");
  const clock = page.querySelector("[data-deadline]");
  const deadline = clock ? Date.now() + (Number(clock.dataset.deadline) - Number(clock.dataset.serverNow)) * 1000 : Infinity;
  let busy = false;
  let expired = false;
  let leaving = false;

  // Only entered cells are copied. There is no connection to the simulator or answer key.
  function gridRows(wrapper) {
    const rows = [...wrapper.querySelectorAll("tbody tr")].map(row =>
      [...row.querySelectorAll("input")].map(cell => cell.value));
    while (rows.length && rows.at(-1).every(cell => !cell.trim())) rows.pop();
    return rows;
  }

  function setupGrid(wrapper) {
    const body = wrapper.querySelector("tbody");
    const labels = [...wrapper.querySelectorAll("thead tr:first-child th")].slice(1).map(th => th.textContent);
    const address = wrapper.querySelector("[data-cell-address]");
    const add = wrapper.querySelector("[data-add-row]");
    function addRow() {
      const row = body.rows[0].cloneNode(true);
      const index = body.rows.length + 1;
      row.cells[0].textContent = index;
      row.querySelectorAll("input").forEach((cell, col) => {
        cell.value = "";
        cell.setAttribute("aria-label", "Step " + index + ", " + labels[col]);
      });
      body.append(row);
      add.disabled = index >= 100;
      return row;
    }
    if (add) add.addEventListener("click", () => addRow().querySelector("input").focus());
    wrapper.addEventListener("focusin", event => {
      if (event.target.matches("input")) address.textContent = event.target.getAttribute("aria-label");
    });
    wrapper.addEventListener("keydown", event => {
      if (!event.target.matches("input") || event.isComposing || event.altKey || event.metaKey) return;
      const moves = {ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1],
        Enter: [event.shiftKey ? -1 : 1, 0]};
      if (!Object.hasOwn(moves, event.key) || event.ctrlKey || (event.shiftKey && event.key !== "Enter")) return;
      event.preventDefault();
      const [dy, dx] = moves[event.key];
      const cell = event.target.closest("td");
      const row = body.rows[cell.parentElement.sectionRowIndex + dy];
      const next = row?.cells[cell.cellIndex + dx]?.querySelector("input");
      if (next) {
        next.focus({preventScroll: true});
        next.select();
        next.scrollIntoView({block: "nearest", inline: "nearest"});
      }
    });
    return saved => {
      if (add) {
        while (body.rows.length < Math.min(saved.length, 100)) addRow();
        if (saved.length) wrapper.closest("details").open = true;
      }
      for (const [index, row] of Array.from(body.rows).entries()) {
        row.querySelectorAll("input").forEach((cell, col) => { cell.value = saved[index]?.[col] ?? ""; });
      }
    };
  }

  function collect(form) {
    const responses = {}, scratch = {};
    for (const field of form.querySelectorAll(".pf-part")) {
      const input = field.querySelector("[name]");
      responses[field.dataset.part] = input.type === "radio"
        ? field.querySelector(":checked")?.value || "" : input.value;
    }
    for (const grid of form.querySelectorAll("[data-trace]")) responses[grid.dataset.trace] = gridRows(grid);
    for (const grid of form.querySelectorAll("[data-scratch]")) scratch[grid.dataset.scratch] = gridRows(grid);
    return {responses, scratch};
  }

  function showHint(button, open) {
    const text = document.getElementById(button.getAttribute("aria-controls"));
    text.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    button.textContent = open ? "Hide hint" : "Show hint";
  }

  function displayGrade(form, result) {
    if (!result || result.pending) return;
    // A page opened while AI was working contains no trace criteria. Add only
    // those released by the status endpoint after the whole unit is reviewed.
    for (const task of form.querySelectorAll("[data-pf-task]")) {
      const trace = task.querySelector(".pf-trace-review");
      if (!trace || trace.querySelector("[data-part]")) continue;
      for (const [id, part] of Object.entries(result.parts)) {
        if (part.trace_id !== task.dataset.pfTask) continue;
        const field = document.createElement("div");
        field.dataset.part = id;
        field.textContent = part.prompt;
        trace.append(field);
      }
    }
    for (const field of form.querySelectorAll("[data-part]")) {
      const part = result.parts[field.dataset.part];
      if (!part || part.score == null) continue;
      const message = document.createElement("p");
      message.className = "pf-feedback" + (part.score ? " pf-correct" : "");
      const mark = document.createElement("strong");
      mark.textContent = part.score + "/1" + (part.carried ? " · Follow-through" : "");
      message.append(mark);
      if (part.feedback) message.append(" " + part.feedback);
      field.append(message);
      const trace = field.closest(".pf-trace-review");
      if (trace) trace.hidden = false;
    }
  }

  function renderResult(work, result, retry, appealURL) {
    const {form, state, message} = work;
    state.appeal_url = appealURL;
    form.querySelector("[data-wire=retry]").hidden = !retry;
    form.querySelector("[data-appeal]").hidden = !appealURL;
    if (result?.pending) message(result.checking ? "Submitted · Checking your answers…" : "Submitted · Awaiting review");
    else if (result?.score != null) message(result.score + "/" + result.points + " marks");
    else message("Submitted");
    displayGrade(form, result);
  }

  function poll(work) {
    setTimeout(async () => {
      if (leaving || work.intent || work.conflict) return;
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 15000);
      try {
        const response = await fetch(work.state.status_url, {
          credentials: "same-origin", mode: "same-origin", cache: "no-store", redirect: "error",
          signal: controller.signal,
        });
        if ([401, 403, 404, 409].includes(response.status)) return;
        if (response.ok) {
          const data = await response.json();
          if (!data.result.checking) {
            renderResult(work, data.result, data.retry, data.appeal_url);
            return;
          }
        }
      } catch { /* Leave the submission and any neighbouring answers untouched. */ }
      finally { clearTimeout(timer); }
      poll(work);
    }, document.hidden ? 20000 : 4000);
  }

  function backupUnavailable() {
    page.querySelector("[data-backup-warning]").hidden = false;
  }

  function needsSync(work) {
    return !!(work.dirty || work.pending || work.intent);
  }

  function backup(work) {
    if (!work.store) return;
    const {state, pending, intent} = work;
    // Explicit allowlist. Do not persist server state, status URL, CSRF or recovery key.
    const snapshot = {attempt: state.attempt, version: state.version, ...collect(work.form), pending, intent};
    work.saved = work.store.write(snapshot).then(() => {
      work.previous?.remove();
      work.previous = null;
      return true;
    }).catch(() => { backupUnavailable(); return false; });
  }

  function acknowledged(work) {
    try {
      work.store?.clear();
      work.previous?.remove();
      work.previous = null;
    } catch { backupUnavailable(); }
  }

  function freeze(work) {
    work.form.querySelector(".pf-fields").disabled = work.state.locked || !!work.intent || work.conflict || expired;
    for (const button of work.form.querySelectorAll("[data-wire=retry],[data-wire=submit],[data-appeal]")) {
      button.disabled = !!work.intent || work.conflict || expired;
    }
  }

  // A stale edit stays available to copy next to the server's version. It is
  // never force-applied, even if the stale request was a confirmed submit click.
  function showCopy(work, {copy, remove}) {
    const panel = work.form.querySelector("[data-recovery]");
    panel.hidden = false;
    const details = document.createElement("details");
    const heading = document.createElement("summary");
    heading.textContent = "Unsynced copy on this device · Attempt " + copy.attempt;
    const note = document.createElement("p");
    note.textContent = "Check these answers against the current version. Copy any changes you need.";
    const area = document.createElement("textarea");
    area.readOnly = true;
    area.rows = 5;
    area.setAttribute("aria-label", "Unsynced answers");
    area.value = Object.entries({...copy.responses, ...copy.scratch}).map(([id, value]) =>
      id + "\n" + (Array.isArray(value) ? value.map(row => row.join("\t")).join("\n") : value)).join("\n\n");
    details.append(heading, note, area);
    if (!remove) {
      details.open = true;
      note.textContent = "This page is the only copy. Copy your answers before reloading.";
      panel.append(details);
      return;
    }
    if (!work.state.locked && work.state.attempt === copy.attempt) {
      const restore = document.createElement("button");
      restore.type = "button";
      restore.className = "pf-link";
      restore.textContent = "Restore this draft";
      restore.addEventListener("click", () => {
        if (busy || expired || work.conflict || leaving || work.intent) return;
        if (needsSync(work)) {
          work.message("Wait for current changes to save before restoring this copy.", true);
          return;
        }
        if (!confirm("Replace your current answers with this copy and save them? This will not submit.")) return;
        work.paint(copy);
        work.previous = {remove};
        work.dirty = true;
        work.invalid = false;
        backup(work);
        enqueue(work, "save");
        details.remove();
        panel.hidden = !panel.children.length;
      });
      details.append(restore);
    }
    const discard = document.createElement("button");
    discard.type = "button";
    discard.className = "pf-link";
    discard.textContent = "Delete this copy";
    discard.addEventListener("click", () => {
      if (!confirm("Remove only this unsynced copy from this device?")) return;
      try { remove(); } catch { backupUnavailable(); return; }
      details.remove();
      panel.hidden = !panel.children.length;
    });
    details.append(discard);
    panel.append(details);
  }

  function recover(work) {
    if (!work.store) return;
    const {state} = work;
    const candidates = [];
    const server = JSON.stringify(collect(work.form));
    for (const item of work.store.copies) {
      const {copy} = item;
      const same = JSON.stringify({responses: copy.responses, scratch: copy.scratch}) === server;
      const received = copy.pending && copy.pending.operation_id === state.last_operation;
      if (received) {
        copy.pending = null;
        copy.version = state.version;
      }
      if ((same && !copy.intent && !copy.pending) || (state.submitted && same && copy.intent !== "retry")
          || (copy.intent === "retry" && state.attempt > copy.attempt)) {
        item.remove();
      } else if (copy.attempt !== state.attempt || copy.version !== state.version ||
                 (state.locked && !(copy.intent === "retry" && state.retry))) {
        showCopy(work, item);
      } else candidates.push(item);
    }
    if (candidates.length !== 1) {
      for (const item of candidates) showCopy(work, item);
      return;
    }
    const {copy, remove} = candidates[0];
    work.previous = {remove};
    work.paint(copy);
    work.pending = copy.pending;
    work.intent = copy.intent;
    work.dirty = true;
    work.message(work.intent === "submit" ? "Submission pending · Retrying…" : "Recovered · Syncing…");
    backup(work);
  }

  const works = [...page.querySelectorAll("[data-pf-work]")].map(form => {
    const state = sessions[form.dataset.pfWork];
    const footer = form.querySelector("[data-save-state]");
    const summary = page.querySelector("[data-work-state]");
    const retrySave = form.querySelector("[data-wire=save]");
    const grids = Array.from(form.querySelectorAll("[data-trace],[data-scratch]"), grid => ({
      key: grid.dataset.trace || grid.dataset.scratch,
      group: grid.hasAttribute("data-trace") ? "responses" : "scratch",
      fill: setupGrid(grid),
    }));
    function paint(data) {
      for (const input of form.querySelectorAll(".pf-part [name]")) {
        const value = data.responses[input.name] ?? "";
        if (input.type === "radio") input.checked = value === input.value;
        else input.value = value;
      }
      for (const grid of grids) grid.fill(data[grid.group]?.[grid.key] ?? []);
    }
    function message(text, error = false) {
      footer.textContent = text;
      footer.classList.toggle("pf-error", error);
      if (summary) {
        summary.textContent = text;
        summary.classList.toggle("pf-error", error);
      }
    }
    paint(state);
    for (const button of form.querySelectorAll("[data-hint]")) {
      if (state.hints.includes(button.dataset.hint)) showHint(button, true);
      if (state.locked || state.submitted) button.hidden = true;
    }
    const work = {form, state, message, retrySave, paint, dirty: false, conflict: false,
      queue: Promise.resolve(), pending: null, intent: null};
    form.querySelector("[data-wire=submit]").hidden = state.locked || state.submitted;
    form.querySelector("[data-attempt]").textContent = "Attempt " + state.attempt;
    if (state.submitted) {
      renderResult(work, state.result, state.retry, state.appeal_url);
      if (state.status_url && state.result?.checking) poll(work);
    } else if (state.version > 0) message("Saved");
    return work;
  });

  function resume(work) {
    if (expired || work.conflict || work.invalid || busy || !needsSync(work)) return;
    if (work.intent) finish(work, work.intent);
    else enqueue(work, "save");
  }

  function schedule(work, retry = false) {
    clearTimeout(work.timeout);
    if (expired || work.conflict || work.invalid || busy || !needsSync(work)) return;
    const now = Date.now();
    work.since ??= now;
    // A continuous typing stream must not postpone every save until the deadline.
    const nearEnd = deadline - now < 10000;
    const normal = Math.min(nearEnd ? 150 : 650, work.since + (nearEnd ? 350 : 2500) - now);
    const delay = retry ? (nearEnd ? 600 : 5000) : (deadline - now < 2000 ? 0 : normal);
    work.timeout = setTimeout(() => resume(work), Math.max(0, delay));
  }

  function retryLater(work) {
    const label = work.intent === "submit" ? "Submission" : work.intent === "retry" ? "New attempt" : "Save";
    work.message(label + " not confirmed. Retrying automatically…", true);
    work.retrySave.textContent = "Retry now";
    work.retrySave.hidden = false;
    schedule(work, true);
  }

  function fail(work, status, data) {
    work.conflict = [401, 403, 404, 409, 410].includes(status);
    work.invalid = !work.conflict;
    work.pending = work.intent = null;
    work.retrySave.hidden = true;
    work.message(data.error || "Could not confirm. Check your answers before continuing.", true);
    freeze(work);
    if (work.conflict) {
      const panel = work.form.querySelector("[data-recovery]");
      panel.hidden = false;
      const reload = document.createElement("button");
      reload.type = "button";
      reload.className = "pf-link";
      reload.textContent = "Reload to compare versions";
      reload.disabled = true;
      reload.addEventListener("click", async () => {
        await Promise.all(works.map(item => item.saved));
        location.reload();
      });
      panel.append(reload);
      backup(work);
      Promise.resolve(work.saved).then(stored => {
        if (!stored) {
          showCopy(work, {copy: {attempt: work.state.attempt, ...collect(work.form)}});
          reload.textContent = "Reload from server";
        }
        reload.disabled = false;
      });
    } else if (work.dirty) backup(work);
    else acknowledged(work);
  }

  function go(redirect) {
    const target = new URL(redirect, location.href);
    if (target.origin !== location.origin) throw Error("Invalid redirect");
    leaving = true;
    if (target.pathname === location.pathname && target.search === location.search) {
      history.replaceState(null, "", target.href);
      location.reload();
    } else location.assign(target.href);
  }

  async function send(work, operation) {
    const {form, state, message, retrySave} = work;
    const {action} = operation;
    work.since = null;
    work.pending = operation;
    backup(work);
    retrySave.hidden = true;
    message(work.intent === "submit" ? "Submitting…" : "Saving…");
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const body = JSON.stringify({...operation, storage_key: state.storage_key});
      const response = await fetch(state.url, {
        method: "POST", credentials: "same-origin", mode: "same-origin", cache: "no-store",
        redirect: "error", signal: controller.signal, keepalive: new Blob([body]).size < 60000,
        headers: {"Content-Type": "application/json", "X-CSRFToken": csrf}, body,
      });
      const data = await response.json().catch(() => ({}));
      if (response.status >= 400 && response.status < 500 && ![408, 429].includes(response.status)) {
        fail(work, response.status, data);
        return false;
      }
      if (!response.ok || !Number.isInteger(data.version) || (action === "submit" && !data.submitted)
          || (action === "hint" && typeof data.hint !== "string")) throw Error("Unconfirmed write");
      state.version = data.version;
      work.invalid = false;
      work.pending = null;
      if (action === "submit" || action === "retry") {
        acknowledged(work);
        message(action === "submit" ? "Submitted" : "New attempt started");
        go(data.redirect);
        return true;
      }
      if (action === "hint") {
        const button = [...form.querySelectorAll("[data-hint]")].find(btn => btn.dataset.hint === operation.hint);
        if (button) {
          state.hints.push(operation.hint);
          document.getElementById(button.getAttribute("aria-controls")).textContent = data.hint;
          showHint(button, true);
        }
      }
      // Edits can continue while a save or hint request is waiting for its response.
      work.dirty = JSON.stringify(collect(form)) !== JSON.stringify({
        responses: operation.responses, scratch: operation.scratch,
      });
      if (needsSync(work)) backup(work);
      else acknowledged(work);
      if (!work.intent) message(work.dirty ? "Unsaved changes" : "Saved");
      return true;
    } catch {
      retryLater(work);
      return false;
    } finally {
      clearTimeout(timeout);
    }
  }

  // Replay the same UUID and snapshot until acknowledged. Only then may a later
  // edit use the next server version, or a waiting submission be sent.
  function enqueue(work, action, hint) {
    work.queue = work.queue.then(async () => {
      if (expired || work.conflict || leaving) return false;
      if (work.pending) {
        const pending = work.pending;
        if (!await send(work, pending)) return false;
        if (leaving || (pending.action === "hint" && pending.hint === hint)) return true;
      }
      if (action === "save" && !work.dirty) return true;
      const {attempt, version} = work.state;
      const operation_id = crypto.randomUUID?.() ?? ProcessorRecovery.id();
      const operation = {action, attempt, version, operation_id, ...collect(work.form)};
      if (hint) operation.hint = hint;
      return send(work, operation);
    });
    return work.queue;
  }

  async function finish(work, action) {
    if (busy || expired || work.conflict || leaving) return;
    busy = true;
    if (action === "appeal") review.close();
    else {
      // Record intent before waiting for any in-flight sibling group save.
      work.invalid = false;
      work.intent = action;
      backup(work);
      freeze(work);
    }
    for (const item of works) {
      clearTimeout(item.timeout);
      item.form.inert = true;
    }
    try {
      const others = works.filter(item => item !== work || action === "appeal");
      const saved = await Promise.all(others.map(item => item.intent ? true : enqueue(item, "save")));
      if (saved.includes(false)) {
        work.message("Another answer could not sync. Check it before continuing.", true);
        return;
      }
      if (action === "appeal") {
        leaving = true;
        review.querySelector("form").submit();
      } else {
        await enqueue(work, action);
      }
    } finally {
      if (!leaving) {
        busy = false;
        for (const item of works) {
          item.form.inert = false;
          if (needsSync(item)) schedule(item, true);
        }
      }
    }
  }

  function bind(work) {
    const {form, state} = work;
    form.addEventListener("input", () => {
      if (state.locked || work.intent || work.conflict || expired) return;
      work.invalid = false;
      work.dirty = true;
      backup(work);
      work.message("Unsaved changes");
      schedule(work);
    });
    form.addEventListener("keydown", event => {
      if (event.key === "Enter" && event.target.matches("input")) event.preventDefault();
    });
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (busy || expired || work.intent || work.conflict || state.locked || state.submitted) return;
      const entries = Object.entries(collect(form).responses);
      const blanks = entries.filter(([, value]) => Array.isArray(value) ? !value.length : !value.trim());
      if (form.dataset.pfWork) {
        if (blanks.length) {
          work.message("Complete all parts of this task before submitting.", true);
          form.querySelector("[name='" + CSS.escape(blanks[0][0]) + "']")?.focus();
        } else finish(work, "submit");
      } else {
        confirmation.querySelector("[data-confirm-text]").textContent = blanks.length
          ? "Unanswered fields: " + blanks.length + ". Check any spare trace rows before you submit."
          : "Check your answers and any trace entries before you submit.";
        confirmation.showModal();
      }
    });
    work.retrySave.addEventListener("click", () => resume(work));
    form.querySelector("[data-wire=retry]").addEventListener("click", () => finish(work, "retry"));
    form.querySelector("[data-appeal]").addEventListener("click", () => {
      review.querySelector("form").action = state.appeal_url;
      review.showModal();
    });
    form.querySelectorAll("[data-hint]").forEach(button => {
      button.addEventListener("click", async () => {
        if (state.hints.includes(button.dataset.hint)) {
          showHint(button, button.getAttribute("aria-expanded") !== "true");
        } else {
          button.disabled = true;
          await enqueue(work, "hint", button.dataset.hint);
          button.disabled = !!work.conflict;
        }
      });
    });
  }

  confirmation.querySelector("[data-confirm-submit]").addEventListener("click", () => {
    confirmation.close();
    finish(works[0], "submit");
  });
  review.querySelector("form").addEventListener("submit", event => {
    event.preventDefault();
    const work = works.find(item => item.state.appeal_url === event.target.action
      || item.state.appeal_url === event.target.getAttribute("action"));
    if (work) finish(work, "appeal");
  });
  page.querySelectorAll("[data-cancel]").forEach(btn =>
    btn.addEventListener("click", () => btn.closest("dialog").close()));

  addEventListener("beforeunload", event => {
    if (!leaving && (busy || works.some(needsSync))) {
      event.preventDefault();
      event.returnValue = true;
    }
  });
  addEventListener("online", () => works.forEach(resume));
  addEventListener("pageshow", event => {
    if (event.persisted) location.reload();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) works.forEach(resume);
  });

  if (clock) {
    function tick() {
      const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      clock.textContent = Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0");
      clock.parentElement.classList.toggle("pf-error", left < 300);
      if (left > 0) {
        if (left <= 3 && works[0].dirty && !works[0].pending) resume(works[0]);
        return;
      }
      clearInterval(timer);
      expired = true;
      confirmation.close();
      freeze(works[0]);
      works[0].retrySave.hidden = true;
      const outstanding = works.some(needsSync);
      clock.textContent = outstanding ? "Time ended. Only saved work can be marked." : "Time ended.";
      if (!outstanding && !busy) location.reload();
    }
    const timer = setInterval(tick, 1000);
    tick();
  }

  Promise.all(works.map(async work => {
    bind(work);
    try {
      work.store = await ProcessorRecovery.open(work.state.storage_key);
      recover(work);
    } catch { backupUnavailable(); }
    freeze(work);
    work.form.querySelector(".pf-actions").hidden = false;
  })).then(() => works.forEach(resume));
})();
