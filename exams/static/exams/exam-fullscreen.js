import {initExamAttempt} from './attempt.js?v=8';

const root = document.documentElement;
// iPad can report a desktop user agent and use a trackpad as its primary pointer.
const touchExam = matchMedia('(pointer: coarse)').matches ||
  /\b(iPad|iPhone|iPod|Android)\b/.test(navigator.userAgent) ||
  (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const unavailable = 'This browser cannot open the exam in full screen. Use a compatible browser or device.';
const denied = 'Full screen could not be opened. Try again or switch to a compatible browser.';

function isFullscreen() {
  return document.fullscreenElement === root;
}

function supportsFullscreen() {
  return document.fullscreenEnabled && typeof root.requestFullscreen === 'function';
}

async function enterFullscreen() {
  if (!isFullscreen()) await root.requestFullscreen();
  if (!isFullscreen()) throw new Error(denied);
}

function mountAttempt(shell, startedInFullscreen = false) {
  const gate = shell.querySelector('[data-fullscreen-gate]');
  if (!gate) {
    initExamAttempt(shell);
    return;
  }

  const protectedBlocks = shell.querySelectorAll('[data-exam-questions], [data-exam-reference]');
  if (touchExam) {
    gate.hidden = true;
    for (const block of protectedBlocks) block.hidden = false;
    initExamAttempt(shell);
    return;
  }

  const button = gate.querySelector('button');
  const message = gate.querySelector('[data-fullscreen-error]');
  const listeners = [];
  let active = isFullscreen();

  function updateView() {
    gate.hidden = active;
    for (const block of protectedBlocks) block.hidden = !active;
  }

  initExamAttempt(shell, {
    isActive: isFullscreen,
    onChange: listener => listeners.push(listener),
    startedInFullscreen,
  });
  updateView();
  document.addEventListener('fullscreenchange', () => {
    const next = isFullscreen();
    if (active === next) return;
    active = next;
    updateView();
    for (const listener of listeners) listener(active);
    if (!active && !document.hidden) button.focus();
  });

  button.disabled = !supportsFullscreen();
  if (button.disabled) message.textContent = unavailable;
  button.addEventListener('click', async () => {
    message.textContent = '';
    button.disabled = true;
    try {
      await enterFullscreen();
    } catch {
      message.textContent = denied;
    } finally {
      button.disabled = false;
    }
  });
}

function mountStart(form) {
  const setup = form.closest('[data-exam-setup]');
  const button = form.querySelector('button');
  if (touchExam) {
    const label = form.hasAttribute('data-assessment-start') ? 'Start assessment' : 'Start exam';
    setup.querySelector('[data-exam-start-instructions]').textContent =
      `The timer starts when you select ${label}. Stay on this tab until you submit.`;
    button.textContent = label;
    button.disabled = false;
    return;
  }

  const message = setup.querySelector('[data-exam-start-message]');
  button.disabled = !supportsFullscreen();
  if (button.disabled) message.textContent = unavailable;

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (button.disabled) return;
    message.textContent = '';
    button.disabled = true;
    try {
      await enterFullscreen();
    } catch {
      message.textContent = denied;
      button.disabled = false;
      return;
    }

    try {
      // A full navigation would immediately exit the fullscreen the student just entered.
      const response = await fetch(form.action, {method: 'POST', body: new FormData(form), mode: 'same-origin'});
      if (!response.ok) throw new Error();
      if (response.redirected && new URL(response.url).pathname !== new URL(form.action).pathname) {
        location.assign(response.url);
        return;
      }

      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const shell = page.querySelector('[data-exam-shell]');
      const styles = page.querySelector('#exam-attempt-style');
      if (!shell || !styles) {
        const serverMessage = page.querySelector('[data-exam-setup] .error, .home-error');
        message.textContent = serverMessage?.textContent.trim() || 'The exam could not be opened. Refresh and try again.';
        return;
      }
      document.head.append(styles);
      setup.closest('main').classList.add('exam-page');
      setup.replaceWith(shell);
      mountAttempt(shell, true);
      window.scrollTo(0, 0);
    } catch {
      message.textContent = 'The exam could not be opened. Check your connection and try again.';
    } finally {
      button.disabled = false;
    }
  });
}

const shell = document.querySelector('[data-exam-shell]');
const startForm = document.querySelector('[data-exam-start]');
if (shell) mountAttempt(shell);
if (startForm) mountStart(startForm);
