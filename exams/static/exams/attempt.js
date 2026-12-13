import {clearDuplicateMatches, updateChoiceLimits} from '../questions/widgets.js';
import {syncExamAnswers} from './answer-sync.js?v=1';

function enableMobileAnswerSizing(form) {
  // Browsers without intrinsic textarea sizing need the height refreshed on
  // resume and rotation as well as during input.
  if (CSS.supports('field-sizing', 'content')) return;
  const narrow = matchMedia('(max-width: 840px)');
  function resize(field) {
    field.style.removeProperty('height');
    if (!narrow.matches || !field.clientWidth) return;
    field.style.height = 'auto';
    field.style.height = (field.scrollHeight + field.offsetHeight - field.clientHeight) + 'px';
  }
  const resizeAll = () => form.querySelectorAll('textarea').forEach(resize);
  form.addEventListener('input', event => {
    if (event.target.matches('textarea')) resize(event.target);
  });
  window.addEventListener('resize', resizeAll);
  requestAnimationFrame(resizeAll);
}

async function showExamBattery(indicator) {
  if (!indicator || typeof navigator.getBattery !== 'function') return;

  let battery;
  try {
    battery = await navigator.getBattery();
  } catch {
    return;
  }

  const levelLabel = indicator.querySelector('[data-battery-level]');
  const warning = indicator.parentElement.querySelector('[data-battery-warning]');
  let hasReading = false;
  function update() {
    const {level, charging} = battery;
    // A browser without battery data can report 100% and charging by default.
    hasReading ||= level < 1 || !charging;
    if (!hasReading) return;

    const percent = Math.round(level * 100);
    levelLabel.textContent = `Battery ${percent}%${charging && percent < 100 ? ' · Charging' : ''}`;
    indicator.parentElement.hidden = false;
    indicator.hidden = false;
    const message = !charging && level <= 0.2 ? 'Low battery. Connect a charger.' : '';
    if (warning.textContent !== message) warning.textContent = message;
  }

  battery.addEventListener('levelchange', update);
  battery.addEventListener('chargingchange', update);
  update();
}

export function initExamAttempt(shell, fullscreen = null) {
  const content = shell.querySelector('[data-exam-content]');
  const preview = content.dataset.preview === 'true';
  const form = content.querySelector('#answers');
  const status = content.querySelector('#save-status');
  const warning = content.querySelector('#visibility-warning');
  const mapLinks = content.querySelectorAll('.question-grid a');
  const answerProgress = content.querySelector('[data-answer-progress]');
  const submitOpen = form.querySelector('[data-submit-open]');
  const submitConfirmation = form.querySelector('[data-submit-confirmation]');
  const submitCancel = form.querySelector('[data-submit-cancel]');
  const submitConfirm = form.querySelector('[data-submit-confirm]');
  const missingBox = form.querySelector('[data-submit-missing]');
  const firstMissing = form.querySelector('[data-first-missing]');
  let leavingExam = false;
  const sync = preview ? null : syncExamAnswers(form, status, () => {
    leavingExam = true;
    location.replace(form.dataset.resultUrl);
  });

  function hasAnswer(question) {
    if (question.dataset.openPartsAnswer) {
      const fields = [...question.querySelectorAll('.open-part input[type=text], .open-part textarea')];
      return fields.length > 0 && fields.every(element => element.value.trim());
    }
    if (question.dataset.traceAnswer) {
      return [...question.querySelectorAll('input[type=text], select, textarea')]
        .some(element => element.value.trim());
    }
    const checks = [...question.querySelectorAll('input[type=checkbox]')];
    if (checks.length) {
      const selected = checks.filter(box => box.checked).length;
      return question.dataset.exactChoices ? selected === Number(question.dataset.exactChoices) : selected > 0;
    }
    const parts = [...question.querySelectorAll('input[type=text], select')];
    if (parts.length) return parts.every(element => element.value.trim());
    return Boolean(question.querySelector('input[type=radio]:checked') || question.querySelector('textarea')?.value.trim());
  }

  function updateMap() {
    let answered = 0;
    for (const link of mapLinks) {
      const question = content.querySelector(`#question-${link.dataset.question}`);
      const filled = hasAnswer(question);
      link.classList.toggle('answered', filled);
      link.setAttribute('aria-label', `Question ${link.textContent}, ${filled ? 'answered' : 'unanswered'}`);
      if (filled) answered++;
    }
    content.querySelector('#answered-count').textContent = answered;
    if (answerProgress) answerProgress.value = answered;
    if (missingBox && !submitConfirmation.hidden) updateMissing();
  }

  function updateMissing() {
    const missing = [...mapLinks].filter(link => !link.classList.contains('answered'));
    const list = missingBox.querySelector('p');
    missingBox.hidden = missing.length === 0;
    if (!missing.length) {
      list.textContent = '';
      return;
    }
    const numbers = missing.map(link => link.textContent.trim());
    const label = numbers.length === 1 ? 'unanswered question' : 'unanswered questions';
    list.textContent = `${numbers.length} ${label} · ${numbers.join(', ')}`;
    firstMissing.href = missing[0].getAttribute('href');
    firstMissing.textContent = `Go to question ${numbers[0]} →`;
  }

  function scheduleSave(event) {
    clearDuplicateMatches(event.target);
    updateChoiceLimits(form);
    updateMap();
    sync?.change();
  }

  enableMobileAnswerSizing(form);
  updateChoiceLimits(form);
  updateMap();
  form.addEventListener('input', scheduleSave);
  form.addEventListener('change', scheduleSave);
  submitCancel?.addEventListener('click', () => {
    submitConfirmation.hidden = true;
    submitOpen.hidden = false;
    submitOpen.focus();
  });
  firstMissing?.addEventListener('click', () => {
    submitConfirmation.hidden = true;
    submitOpen.hidden = false;
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (preview || (fullscreen && !fullscreen.isActive())) return;
    const incomplete = [...form.querySelectorAll('[data-exact-choices]')].find(question => {
      const selected = question.querySelectorAll('input[type=checkbox]:checked').length;
      return selected > 0 && selected < Number(question.dataset.exactChoices);
    });
    if (incomplete) {
      const number = incomplete.querySelector('h2').textContent;
      status.textContent = `${number}: select exactly ${incomplete.dataset.exactChoices} options or clear the answer.`;
      const reduced = answerProgress && matchMedia('(prefers-reduced-motion: reduce)').matches;
      incomplete.scrollIntoView({behavior: reduced ? 'instant' : 'smooth', block: 'center'});
      return;
    }
    if (!submitConfirmation) {
      status.textContent = 'Keep this page open and ask your teacher for help.';
      return;
    }
    if (submitConfirmation.hidden || event.submitter !== submitConfirm) {
      submitOpen.hidden = true;
      submitConfirmation.hidden = false;
      updateMissing();
      submitCancel.focus();
      submitConfirmation.closest('.exam-actions').scrollIntoView({block: 'nearest'});
      return;
    }
    sync.submit();
  });

  function trackExamFocus() {
    const url = form.dataset.visibilityUrl;
    const storageKey = `exam-focus:${form.elements.attempt_id.value}`;
    const pendingReturns = new Set();
    let awayId = null;
    let reporting = false;
    let canTrackDeparture = !fullscreen || fullscreen.startedInFullscreen || fullscreen.isActive();

    try {
      const saved = JSON.parse(sessionStorage.getItem(storageKey));
      awayId = saved?.awayId ?? null;
      saved?.returns?.forEach(id => pendingReturns.add(id));
    } catch {
      // Storage can be unavailable. Tracking still works within the current page.
    }
    function saveTrackingState() {
      try {
        if (awayId || pendingReturns.size) {
          sessionStorage.setItem(storageKey, JSON.stringify({awayId, returns: [...pendingReturns]}));
        } else {
          sessionStorage.removeItem(storageKey);
        }
      } catch {
        // Retain the in-memory state if storage is unavailable.
      }
    }
    function eventData(action, id) {
      const data = new FormData();
      data.append('csrfmiddlewaretoken', form.elements.csrfmiddlewaretoken.value);
      data.append('attempt_id', form.elements.attempt_id.value);
      data.append('action', action);
      data.append('event_id', id);
      return data;
    }
    function markAway() {
      if (!canTrackDeparture || leavingExam || awayId) return;
      awayId = crypto.randomUUID();
      saveTrackingState();
      const body = eventData('hidden', awayId);
      try {
        if (navigator.sendBeacon?.(url, body)) return;
      } catch {
        // Try keepalive fetch when the browser rejects a beacon.
      }
      fetch(url, {method: 'POST', body, keepalive: true}).catch(() => {});
    }
    async function reportReturns() {
      if (reporting || !pendingReturns.size) return;
      reporting = true;
      try {
        for (const id of pendingReturns) {
          const response = await fetch(url, {method: 'POST', body: eventData('returned', id), keepalive: true});
          if (response.status === 409) {
            pendingReturns.clear();
            saveTrackingState();
            return;
          }
          if (!response.ok) throw Error('Not saved');
          const {count} = await response.json();
          pendingReturns.delete(id);
          saveTrackingState();
          warning.textContent = `You left the exam screen. This event was recorded. Total: ${count}.`;
          warning.hidden = false;
        }
      } catch {
        warning.textContent = 'You left the exam screen. The event could not be confirmed yet.';
        warning.hidden = false;
      } finally {
        reporting = false;
      }
    }
    function markReturn() {
      if (leavingExam || document.hidden ||
          (fullscreen && (!fullscreen.isActive() || !document.hasFocus()))) return;
      if (awayId) {
        pendingReturns.add(awayId);
        awayId = null;
        saveTrackingState();
      }
      reportReturns();
    }
    if (fullscreen) {
      fullscreen.onChange(active => {
        if (active) {
          canTrackDeparture = true;
          markReturn();
        } else {
          markAway();
        }
      });
      window.addEventListener('blur', markAway);
      window.addEventListener('pagehide', markAway);
      document.addEventListener('freeze', markAway);
    }
    // On tablets, keyboard and browser controls can blur the visible exam page.
    window.addEventListener('focus', markReturn);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) markAway();
      else markReturn();
    });
    window.addEventListener('pageshow', markReturn);
    document.addEventListener('resume', markReturn);
    window.addEventListener('online', markReturn);
    if (!fullscreen || fullscreen.isActive()) markReturn();
    else markAway();
  }
  if (!preview) {
    trackExamFocus();
    const questions = [...form.querySelectorAll('.question')];
    document.addEventListener('copy', event => {
      if (event.target.matches?.('input[type="text"], textarea')) return;
      const selection = window.getSelection();
      if (!selection || selection.isCollapsed) return;
      for (let index = 0; index < selection.rangeCount; index++) {
        const range = selection.getRangeAt(index);
        if (questions.some(question => range.intersectsNode(question))) {
          event.preventDefault();
          return;
        }
      }
    });
  }
  const countdown = content.querySelector('#countdown');
  if (countdown && sync) {
    const deadline = Date.now() + Number(countdown.dataset.remaining) * 1000;
    const pad = value => String(value).padStart(2, '0');
    function tick() {
      const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      const hours = Math.floor(left / 3600);
      const minutes = Math.floor(left % 3600 / 60);
      const seconds = left % 60;
      countdown.textContent = (hours ? `${pad(hours)}:` : '') + `${pad(minutes)}:${pad(seconds)}`;
      if (left === 0) {
        clearInterval(interval);
        sync.expire();
      }
    }
    const interval = setInterval(tick, 1000);
    tick();
  }
  showExamBattery(content.querySelector('[data-exam-battery]'));
}
