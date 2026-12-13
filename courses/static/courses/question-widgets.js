import {clearDuplicateMatches, updateChoiceLimits} from '../questions/widgets.js';

function updateMatches(select) {
  const widget = select.closest('[data-answer-widget]');
  const progress = widget?.querySelector('.match-progress');
  if (!progress) return;
  const fields = [...widget.querySelectorAll('.matching-select')];
  const used = fields.filter(field => field.value);
  clearDuplicateMatches(select);
  const displaced = used.find(field => !field.value);
  const empty = fields.filter(field => !field.value);
  const missing = displaced || empty[0];
  for (const field of fields) {
    if (field.value) field.classList.remove('match-cleared');
  }
  displaced?.classList.add('match-cleared');
  progress.hidden = false;
  progress.querySelector('[role=status]').textContent =
    `${fields.length - empty.length} of ${fields.length} selected.` +
    (displaced ? ` Choice moved from row ${fields.indexOf(displaced) + 1}.` : '');
  const jump = progress.querySelector('button');
  jump.hidden = !missing;
  if (missing) {
    jump.textContent = `Fill row ${fields.indexOf(missing) + 1} ↑`;
    jump.onclick = () => {
      missing.focus({preventScroll: true});
      missing.scrollIntoView({block: 'center'});
    };
  }
}

for (const practice of document.querySelectorAll('[data-practice-url], [data-question-form-scope]')) {
  practice.addEventListener('change', event => {
    const form = event.target.closest('.practice-answer-form');
    if (!form) return;
    if (event.target.matches('select.matching-select')) updateMatches(event.target);
    updateChoiceLimits(form);
  });
  updateChoiceLimits(practice);
}
