(() => {
  // Keep reports outside the practice and exam forms, including after live updates.
  const template = document.querySelector('[data-report-template]');
  if (!template || !window.HTMLDialogElement?.prototype.showModal) return;
  document.documentElement.classList.add('can-report-question');

  document.addEventListener('click', event => {
    const trigger = event.target.closest('[data-report-question]');
    if (!trigger) return;
    const dialog = template.content.firstElementChild.cloneNode(true);
    const form = dialog.querySelector('form');
    const fields = dialog.querySelector('[data-report-fields]');
    const status = dialog.querySelector('[data-report-status]');
    const submit = dialog.querySelector('[type="submit"]');
    const close = dialog.querySelector('[data-report-close]');
    const {reportQuestion, reportNumber, reportAttempt, reportRevision} = trigger.dataset;
    dialog.querySelector('[data-report-number]').textContent = reportNumber;
    dialog.querySelector('[data-report-timer]').hidden = !trigger.closest('[data-exam-shell]');

    let pending;
    close.addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
      pending?.abort();
      dialog.remove();
    });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (pending || submit.hidden) return;
      const body = new FormData(form);
      if (reportAttempt) body.set('attempt_id', reportAttempt);
      if (reportRevision) body.set('revision', reportRevision);
      pending = new AbortController();
      const timeout = setTimeout(() => pending.abort(), 15000);
      submit.disabled = true;
      fields.inert = true;
      status.classList.remove('error');
      status.textContent = 'Sending…';
      try {
        const response = await fetch(reportQuestion, {
          method: 'POST', body, signal: pending.signal, mode: 'same-origin', redirect: 'error',
          headers: {Accept: 'application/json'},
        });
        const result = await response.json();
        if (!response.ok || !result.ok) {
          status.classList.add('error');
          status.textContent = result.error || 'Could not send the report. Please try again.';
          return;
        }
        if (!dialog.open) return;
        fields.hidden = submit.hidden = true;
        close.textContent = 'Close';
        close.focus();
        status.textContent = 'Report sent. Thank you.';
      } catch {
        status.classList.add('error');
        status.textContent = 'Could not confirm delivery. Check your connection and try again.';
      } finally {
        clearTimeout(timeout);
        pending = null;
        fields.inert = false;
        submit.disabled = false;
      }
    });
    document.body.append(dialog);
    dialog.showModal();
  });
})();
