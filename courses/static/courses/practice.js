(() => {
  const practice = document.querySelector("[data-practice-url]");
  if (!practice) return;

  const questions = practice.querySelector("[data-practice-questions]");
  const notice = practice.querySelector("[data-practice-notice]");
  const pending = "[data-practice-pending]";
  let timer;
  const status = practice.querySelector("[data-unit-submit-notice]");
  let request;
  let posting = false;
  let stopped = false;
  let changedQuestions = false;

  function showNotice(message) {
    notice.hidden = !message;
    const status = notice.querySelector("[role=status]");
    if (status.textContent !== message) status.textContent = message;
  }

  function updateCompletion(value, studyStatus) {
    const changed = questions.dataset.practiceCompleted !== value;
    questions.dataset.practiceCompleted = value;
    const completed = value === "1";
    for (const count of document.querySelectorAll("[data-practice-completed-count]")) {
      if (changed) count.textContent = Number(count.textContent) + (completed ? 1 : -1);
    }
    for (const marker of document.querySelectorAll("[data-unit-completion]")) {
      marker.hidden = !completed;
    }
    for (const tab of document.querySelectorAll("[data-practice-lesson-tab]")) {
      tab.classList.toggle("is-completed", completed);
      const status = studyStatus || (completed ? "Completed" : "Opened");
      const label = `Unit ${tab.dataset.practiceLessonTab} — ${status}`;
      tab.title = label;
      tab.setAttribute("aria-label", label);
      const indicator = tab.querySelector("[data-unit-status]");
      if (indicator) indicator.textContent = status;
    }
  }

  function updateSummary(fresh, selector) {
    const current = practice.querySelector(selector);
    const incoming = fresh.querySelector(selector);
    if (!current || !incoming || current.innerHTML === incoming.innerHTML) return;
    const focused = current.contains(document.activeElement) ? document.activeElement.getAttribute("href") : null;
    current.replaceChildren(...incoming.childNodes);
    if (focused) {
      const link = [...current.querySelectorAll("a")].find(item => item.getAttribute("href") === focused);
      link?.focus({ preventScroll: true });
    }
  }

  function updateQuestion(current, fresh) {
    if (!fresh || current.dataset.practiceRevision !== fresh.dataset.practiceRevision) return false;

    const currentControls = current.querySelector("[data-practice-controls]");
    const freshControls = fresh.querySelector("[data-practice-controls]");
    if (currentControls.dataset.practiceControls !== freshControls.dataset.practiceControls) {
      if (hasDraft(currentControls) || currentControls.contains(document.activeElement)) return false;
      currentControls.replaceWith(freshControls);
    }

    if (current.dataset.practiceState !== fresh.dataset.practiceState) {
      const result = fresh.querySelector("[data-practice-result]");
      current.querySelector("[data-practice-result]").replaceChildren(...result.childNodes);
      current.dataset.practiceState = fresh.dataset.practiceState;
    }
    current.toggleAttribute("data-practice-pending", fresh.hasAttribute("data-practice-pending"));
    return true;
  }

  function hasDraft(scope) {
    return [...scope.querySelectorAll('[name="answer"], [name^="q_"]')].some(field =>
      field.matches('input[type="radio"], input[type="checkbox"]') ? field.checked : field.value !== ""
    );
  }

  function warnBeforeLeaving(event) {
    event.preventDefault();
    event.returnValue = true;
  }

  // Drafts live only in this page, never in persistent storage on a shared device.
  function protectDrafts() {
    if (posting || hasDraft(questions)) window.addEventListener("beforeunload", warnBeforeLeaving);
    else window.removeEventListener("beforeunload", warnBeforeLeaving);
  }

  function applySnapshot(html, submitted) {
    const template = document.createElement("template");
    template.innerHTML = html;
    const fresh = template.content.querySelector("[data-practice-questions]");
    if (!fresh) throw new Error("Missing practice snapshot");

    // Only an acknowledged answer may replace its own form. The last Mastery
    // answer also releases earlier results. Leave other edited controls intact.
    for (const card of questions.querySelectorAll("[data-practice-question]")) {
      const incoming = template.content.getElementById(card.id);
      if (submitted === card && incoming && card.dataset.practiceRevision === incoming.dataset.practiceRevision) {
        card.replaceWith(incoming);
      } else if (!updateQuestion(card, incoming)) {
        card.removeAttribute("data-practice-pending");
        changedQuestions = true;
      }
    }
    updateCompletion(fresh.dataset.practiceCompleted, fresh.dataset.studyStatus);
    if (fresh.dataset.practiceCompleted === "1") practice.querySelector(".learn-finish")?.remove();
    if (fresh.querySelector("[data-unit-progress]")) {
      updateSummary(fresh, "[data-unit-progress]");
      updateSummary(fresh, "[data-unit-result]");
    } else {
      updateSummary(fresh, "[data-mastery-summary]");
    }
    showNotice(changedQuestions ? "Practice changed while this lesson was open." : "");
  }

  function showError(form, message) {
    const alert = document.createElement("p");
    alert.className = "course-message";
    alert.setAttribute("role", "alert");
    alert.textContent = message;
    if (form.matches(".learn-finish")) {
      const next = questions.querySelector('.unit-question-link[data-state="unanswered"]')
        || questions.querySelector('.unit-question-link[data-state="incorrect"]');
      if (next) {
        const jump = document.createElement("a");
        jump.href = next.hash;
        jump.textContent = "Go to question " + next.textContent + " →";
        alert.append(" ", jump);
      }
    }
    form.append(alert);
    if (document.activeElement === document.body || form.contains(document.activeElement)) {
      alert.scrollIntoView({block: "nearest"});
    }
  }

  function schedule(delay = 4000) {
    window.clearTimeout(timer);
    if (!stopped && !request && !document.hidden && questions.querySelector(pending)) {
      timer = window.setTimeout(() => update(), delay);
    }
  }

  async function update(form = null) {
    if (posting || (request && !form)) return;
    // Ignore a late polling response from before this submission.
    request?.abort();
    const controller = new AbortController();
    request = controller;
    const timeout = window.setTimeout(() => controller.abort(), 20000);
    const button = form?.querySelector('button[type="submit"]');
    const label = button?.textContent;
    const submitted = form?.matches(".practice-answer-form") ? form.closest("[data-practice-question]") : null;
    const options = {signal: controller.signal, cache: "no-store", redirect: "manual", mode: "same-origin"};
    try {
      if (form) {
        posting = true;
        protectDrafts();
        form.querySelector('[role="alert"]')?.remove();
        options.method = "POST";
        options.headers = {"X-Practice-Update": "1"};
        options.body = new FormData(form);
        form.inert = true;
        button.setAttribute("aria-busy", "true");
        button.textContent = button.dataset.unitSubmit || "Saving…";
        for (const other of practice.querySelectorAll('button[type="submit"]:enabled')) {
          other.disabled = true;
          other.dataset.waitForSubmit = "";
        }
        if (status) status.textContent = button.textContent;
      }
      const response = await fetch(form?.action || practice.dataset.practiceUrl, options);
      if (request !== controller) return;
      if ([0, 401, 403, 404].includes(response.status)) {
        stopped = true;
        const message = "Practice is unavailable. Check your sign-in and copy any unsent answers before leaving.";
        if (form) showError(form, message);
        else showNotice(message);
        return;
      }
      if (form && [409, 422].includes(response.status)) {
        showError(form, await response.text());
        return;
      }
      if (!response.ok) throw new Error("Practice request failed");
      const html = await response.text();
      if (request !== controller) return;
      applySnapshot(html, submitted);
      if (submitted) practice.querySelector('.learn-finish [role="alert"]')?.remove();
      if (form && status) status.textContent = submitted ? "Answer submitted." : "Updated.";
      if (submitted && !submitted.isConnected && document.activeElement === document.body) {
        const card = document.getElementById(submitted.id);
        history.replaceState(history.state, "", "#" + card.id);
        card.focus({preventScroll: true});
        card.scrollIntoView({block: "start"});
      }
    } catch {
      if (request !== controller) return;
      if (form) showError(form, "Could not confirm submission. Your input is still here. Check your connection and try again.");
      else showNotice("Could not check the result. Trying again…");
    } finally {
      window.clearTimeout(timeout);
      if (request === controller) {
        request = null;
        if (form) {
          posting = false;
          form.inert = false;
          for (const other of practice.querySelectorAll("[data-wait-for-submit]")) {
            other.disabled = false;
            delete other.dataset.waitForSubmit;
          }
          button.removeAttribute("aria-busy");
          button.textContent = label;
          if (status && status.textContent === button.dataset.unitSubmit) status.textContent = "";
          protectDrafts();
        }
        schedule();
      }
    }
  }

  practice.addEventListener("submit", event => {
    const form = event.target;
    if (event.defaultPrevented || !form.matches(".practice-question form, .learn-finish")) return;
    event.preventDefault();
    if (posting) {
      if (status) status.textContent = "Please wait for the previous submission.";
      return;
    }
    update(form);
  });
  questions.addEventListener("input", protectDrafts);
  questions.addEventListener("change", protectDrafts);
  document.addEventListener("visibilitychange", () => schedule(0));
  schedule();
})();
