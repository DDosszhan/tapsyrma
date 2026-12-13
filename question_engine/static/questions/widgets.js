export function updateChoiceLimits(scope) {
  for (const widget of scope.querySelectorAll('[data-max-choices]')) {
    const boxes = [...widget.querySelectorAll('input[type=checkbox]')];
    const limit = Number(widget.dataset.maxChoices);
    const full = boxes.filter(box => box.checked).length >= limit;
    for (const box of boxes) box.disabled = full && !box.checked;
  }
}

export function clearDuplicateMatches(target) {
  if (!target.matches('select.matching-select') || !target.value) return;
  const widget = target.closest('[data-answer-widget]');
  if (!widget || widget.hasAttribute('data-repeatable-matching')) return;

  for (const other of widget.querySelectorAll('select.matching-select')) {
    if (other !== target && other.value === target.value) other.value = '';
  }
}
