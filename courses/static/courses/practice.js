(() => {
  const practice = document.querySelector("[data-practice-url]");
  if (!practice) return;

  const questions = practice.querySelector("[data-practice-questions]");
  const notice = practice.querySelector("[data-practice-notice]");
  const pending = "[data-practice-pending]";
  let timer;
  let fetching = false;
  let stopped = false;
  let changedQuestions = false;

  function showNotice(message) {
    notice.hidden = !message;
    const status = notice.querySelector("[role=status]");
    if (status.textContent !== message) status.textContent = message;
  }

  function updateCompletion(value) {
    if (questions.dataset.practiceCompleted === value) return;
    questions.dataset.practiceCompleted = value;
    const completed = value === "1";
    const count = document.querySelector("[data-practice-completed-count]");
    const tab = document.querySelector("[data-practice-lesson-tab]");
    count.textContent = Number(count.textContent) + (completed ? 1 : -1);
    tab.classList.toggle("is-completed", completed);
    const label = `Lesson ${tab.dataset.practiceLessonTab} — ${completed ? "Practice completed" : "Opened"}`;
    tab.title = label;
    tab.setAttribute("aria-label", label);
  }

  function updateQuestion(current, fresh) {
    if (!fresh || current.dataset.practiceRevision !== fresh.dataset.practiceRevision) return false;

    const currentControls = current.querySelector("[data-practice-controls]");
    const freshControls = fresh.querySelector("[data-practice-controls]");
    if (currentControls.dataset.practiceControls !== freshControls.dataset.practiceControls) {
      const hasDraft = Array.from(currentControls.querySelectorAll('[name="answer"]')).some((field) => (
        field.type === "radio" ? field.checked : field.value.length > 0
      ));
      if (hasDraft || currentControls.contains(document.activeElement)) return false;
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

  async function refresh() {
    fetching = true;
    try {
      const response = await fetch(practice.dataset.practiceUrl, { cache: "no-store", redirect: "manual" });
      if ([0, 401, 403, 404].includes(response.status)) {
        stopped = true;
        showNotice("Practice is unavailable.");
        return;
      }
      if (!response.ok) throw new Error("Could not fetch practice.");
      const template = document.createElement("template");
      template.innerHTML = await response.text();
      const fresh = template.content.querySelector("[data-practice-questions]");
      if (!fresh) throw new Error("Could not read practice updates.");
      for (const card of questions.querySelectorAll(pending)) {
        if (!updateQuestion(card, template.content.getElementById(card.id))) {
          card.removeAttribute("data-practice-pending");
          changedQuestions = true;
        }
      }
      if (fresh.dataset.practiceCompleted) updateCompletion(fresh.dataset.practiceCompleted);
      showNotice(changedQuestions ? "Practice changed while this lesson was open." : "");
    } catch {
      showNotice("Could not check the result. Trying again…");
    } finally {
      fetching = false;
      schedule();
    }
  }

  function schedule(delay = 4000) {
    window.clearTimeout(timer);
    if (!stopped && !fetching && !document.hidden && questions.querySelector(pending)) {
      timer = window.setTimeout(refresh, delay);
    }
  }

  document.addEventListener("visibilitychange", () => schedule(0));
  schedule();
})();
