// "Next runs" preview under the schedule form. The server computes the
// times (POST /api/tasks/schedule-preview) so the preview matches what the
// scheduler will do, zone and DST included.
import { debounceTrailing } from '/static/js/shared/platform/debounce.js';

const PREVIEW_DEBOUNCE_MS = 250;

/**
 * `fetchPreview(fields, { signal })` resolves to { valid, error, next_runs }.
 * `formatRun(isoUtc)` turns one instant into display text.
 */
export function createSchedulePreview({ fetchPreview, formatRun, count = 5 }) {
  const root = document.createElement('div');
  root.className = 'tsched-preview';
  root.setAttribute('aria-live', 'polite');
  const title = document.createElement('div');
  title.className = 'tsched-preview-title';
  title.textContent = 'Next runs (your time)';
  const list = document.createElement('ol');
  list.className = 'tsched-preview-list';
  const status = document.createElement('div');
  status.className = 'tsched-preview-status';
  root.append(title, list, status);
  root.hidden = true;

  let controller = null;
  let lastKey = '';
  let onResult = () => {};

  async function run(fields) {
    const key = JSON.stringify(fields);
    if (key === lastKey) return;
    lastKey = key;
    if (controller) controller.abort();
    controller = new AbortController();
    const mine = controller;
    root.hidden = false;
    root.classList.add('tsched-preview-loading');
    status.textContent = 'Checking…';
    let result;
    try {
      result = await fetchPreview({ ...fields, count }, { signal: mine.signal });
    } catch (error) {
      if (error && error.name === 'AbortError') return;
      result = { valid: null, error: 'Preview unavailable', next_runs: [] };
    }
    if (mine !== controller) return;
    root.classList.remove('tsched-preview-loading');
    list.replaceChildren(...(result.next_runs || []).map(iso => {
      const item = document.createElement('li');
      const time = document.createElement('time');
      time.dateTime = iso;
      time.textContent = formatRun(iso);
      item.appendChild(time);
      return item;
    }));
    root.classList.toggle('tsched-preview-invalid', result.valid === false);
    status.textContent = result.error || '';
    status.hidden = !result.error;
    onResult(result, fields);
  }

  const debounced = debounceTrailing(run, PREVIEW_DEBOUNCE_MS);
  return {
    element: root,
    /** Schedule fields as sent to the server; null hides the preview. */
    update(fields) {
      if (!fields) {
        debounced.cancel();
        if (controller) controller.abort();
        controller = null;
        lastKey = '';
        root.hidden = true;
        return;
      }
      debounced(fields);
    },
    onResult(fn) { onResult = typeof fn === 'function' ? fn : () => {}; },
    destroy() { debounced.cancel(); if (controller) controller.abort(); },
  };
}
