// Keep answer snapshots in this page only. A shared school device must not
// expose a previous student's work through persistent browser storage.
export function syncExamAnswers(form, status, onClosed) {
  const confirm = form.querySelector('[data-submit-confirm]');
  const message = form.querySelector('[data-submit-message]');
  let revision = 0;
  let saved = 0;
  let pending = null;
  let sending = false;
  let finishing = false;
  let stopped = false;
  let timer;
  let delay = 1000;

  function show(state, text) {
    status.dataset.state = state;
    if (status.textContent !== text) status.textContent = text;
    confirm.disabled = finishing || stopped || !navigator.onLine;
  }

  function warnBeforeLeaving(event) {
    event.preventDefault();
    event.returnValue = true;
  }

  function stop() {
    stopped = true;
    clearTimeout(timer);
    window.removeEventListener('beforeunload', warnBeforeLeaving);
    window.removeEventListener('online', reconnect);
    window.removeEventListener('offline', offline);
  }

  function offline() {
    clearTimeout(timer);
    timer = null;
    show('offline', finishing ? 'Offline · Submission pending'
      : saved !== revision ? 'Offline · Unsaved changes' : 'Offline · Reconnect to submit');
  }

  function reconnect() {
    if (stopped || sending) return;
    if (!navigator.onLine) return offline();
    if (finishing || saved !== revision) send();
    else show('saved', 'Answers saved.');
  }

  function reject(response) {
    finishing = false;
    form.inert = false;
    pending = null;
    if (response.status === 400) {
      message.textContent = 'Check your answers and try again.';
    } else {
      // Never overwrite a newer copy opened on another device or tab.
      stopped = true;
      message.textContent = response.status === 412
        ? 'Answers changed in another tab. Keep this page open and ask your teacher for help.'
        : 'Saving is unavailable. Keep this page open and ask your teacher for help.';
    }
    message.hidden = false;
    show('error', response.status === 412 ? 'Unsaved · Another tab saved changes' : 'Not saved · Check your answers');
  }

  async function send() {
    clearTimeout(timer);
    timer = null;
    if (stopped || sending || (!finishing && saved === revision)) return;
    if (!navigator.onLine) return offline();

    // Serialize writes. Replay a lost acknowledgement with the same body and
    // base version, then immediately send any edits made while waiting.
    pending ??= {body: new FormData(form), revision};
    const final = finishing && pending.revision === revision;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    sending = true;
    show('saving', finishing ? 'Submitting…' : 'Saving…');
    try {
      const response = await fetch(final ? form.action : form.dataset.saveUrl, {
        method: 'POST', mode: 'same-origin', body: pending.body,
        headers: {Accept: 'application/json'}, signal: controller.signal,
      });
      if (stopped) return;
      if (response.status === 409) {
        stop();
        onClosed();
        return;
      }
      if (response.redirected || (response.status < 500 && !response.ok && ![408, 429].includes(response.status))) {
        reject(response);
        return;
      }
      if (!response.ok) throw Error('Temporary failure');
      const data = await response.json();
      if (stopped) return;
      if (final && data.submitted) {
        stop();
        onClosed();
        return;
      }
      if (final || !data.saved || !data.answer_version) throw Error('Missing confirmation');
      form.elements.answer_version.value = data.answer_version;
      saved = pending.revision;
      pending = null;
      delay = 1000;
    } catch {
      if (stopped) return;
      if (!navigator.onLine) return offline();
      show('retrying', finishing ? 'Submission pending · Retrying…' : 'Not saved · Retrying…');
      timer = setTimeout(send, delay);
      delay = Math.min(delay * 2, 8000);
      return;
    } finally {
      clearTimeout(timeout);
      sending = false;
    }
    if (finishing || saved !== revision) {
      send();
    } else {
      window.removeEventListener('beforeunload', warnBeforeLeaving);
      if (navigator.onLine) show('saved', 'Answers saved.');
      else offline();
    }
  }

  window.addEventListener('offline', offline);
  window.addEventListener('online', reconnect);
  if (!navigator.onLine) offline();

  return {
    change() {
      if (stopped || finishing) return;
      revision++;
      window.addEventListener('beforeunload', warnBeforeLeaving);
      message.hidden = true;
      if (!navigator.onLine) return offline();
      if (!sending && !timer) {
        show('saving', 'Saving…');
        timer = setTimeout(send, 700);
      }
    },
    submit() {
      if (stopped || finishing) return;
      if (!navigator.onLine) return offline();
      finishing = true;
      form.inert = true;
      window.addEventListener('beforeunload', warnBeforeLeaving);
      show('saving', 'Submitting…');
      send();
    },
    expire() {
      stop();
      form.inert = true;
      show('error', 'Time is up. Only saved answers count.');
      if (navigator.onLine) onClosed();
      else window.addEventListener('online', onClosed, {once: true});
    },
  };
}
