// Inline description and validation for the cron expression input:
// "Every weekday at 08:30" while valid, the first problem while not.
// The client parser gives instant feedback; the server (croniter) has the
// last word, so syntax only croniter knows (L, #, ?) is not shown as wrong
// once the server accepts it.
import { describeCron } from '../domain/cronDescription.js';

export function attachCronDescription(input, { formatTime = t => t } = {}) {
  const line = document.createElement('div');
  line.className = 'tsched-cron-desc';
  line.id = `${input.id || 'task-form-cron'}-desc`;
  line.setAttribute('aria-live', 'polite');
  input.insertAdjacentElement('afterend', line);
  input.setAttribute('aria-describedby', line.id);
  input.spellcheck = false;
  input.autocomplete = 'off';

  // Server verdict for the current text: null (not checked yet) or { valid, error }.
  let verdict = null;
  function check() {
    const local = describeCron(input.value, { formatTime });
    let error = '';
    let text = '';
    if (local.ok) {
      if (verdict && verdict.valid === false) error = verdict.error || 'Invalid cron expression';
      else text = local.text;
    } else if (verdict && verdict.valid) {
      text = 'Valid cron expression';
    } else {
      error = local.error;
    }
    line.classList.toggle('tsched-cron-desc-error', !!error);
    if (error) input.setAttribute('aria-invalid', 'true');
    else input.removeAttribute('aria-invalid');
    line.textContent = error || text;
    return error ? { ok: false, error } : { ok: true, text };
  }
  input.addEventListener('input', () => { verdict = null; check(); });
  check();
  return {
    check,
    /** Apply the server's preview result for the current text. */
    setServerVerdict(result) {
      verdict = result && typeof result.valid === 'boolean' ? { valid: result.valid, error: result.error } : null;
      check();
    },
  };
}
