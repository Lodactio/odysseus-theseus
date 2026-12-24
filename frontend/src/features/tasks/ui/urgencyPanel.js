// Popover for the urgency sort's coefficients (Taskwarrior names and
// defaults). Portaled to <body>, stacked with topPortalZ() and dismissed
// through the shared Escape / outside-click stack.
import { DEFAULT_URGENCY_COEFFICIENTS, URGENCY_TERMS, normalizeCoefficients } from '../domain/urgency.js';
import { bindMenuDismiss, dismissOrRemove } from '/static/js/escMenuStack.js';
import { topPortalZ } from '/static/js/toolWindowZOrder.js';

const PANEL_CLASS = 'turg-panel';

function row(id, label, hint, value, { min, max, step }) {
  const wrap = document.createElement('div');
  wrap.className = 'turg-row';
  const lab = document.createElement('label');
  lab.htmlFor = id;
  lab.className = 'turg-label';
  lab.textContent = label;
  const input = document.createElement('input');
  input.type = 'number';
  input.id = id;
  input.className = 'task-form-input turg-input';
  input.min = String(min); input.max = String(max); input.step = String(step);
  input.value = String(value);
  input.inputMode = 'decimal';
  if (hint) input.title = hint;
  wrap.append(lab, input);
  return { wrap, input };
}

/** Toggle the panel under `anchor`. `onChange(coefficients)` saves. */
export function toggleUrgencyPanel(anchor, { coefficients, onChange }) {
  const existing = document.querySelector(`.${PANEL_CLASS}`);
  if (existing) {
    const same = existing._anchor === anchor;
    dismissOrRemove(existing);
    if (same) return;
  }
  const current = normalizeCoefficients(coefficients);
  const panel = document.createElement('div');
  panel.className = PANEL_CLASS;
  panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', 'Urgency weights');
  panel._anchor = anchor;

  const head = document.createElement('div');
  head.className = 'turg-head';
  head.textContent = 'Urgency weights';
  const sub = document.createElement('p');
  sub.className = 'turg-sub';
  sub.textContent = 'Taskwarrior’s formula: each factor (0 to 1) times its weight. Negative weights push tasks down.';
  panel.append(head, sub);

  const inputs = {};
  for (const term of URGENCY_TERMS) {
    const { wrap, input } = row(`turg-${term.key}`, term.label, term.hint, current[term.key], { min: -100, max: 100, step: 0.5 });
    inputs[term.key] = input;
    panel.appendChild(wrap);
  }
  const age = row('turg-ageMaxDays', 'Age counts up to (days)', 'Age stops growing after this many days.', current.ageMaxDays, { min: 1, max: 36500, step: 1 });
  inputs.ageMaxDays = age.input;
  panel.appendChild(age.wrap);

  const actions = document.createElement('div');
  actions.className = 'turg-actions';
  const reset = document.createElement('button');
  reset.type = 'button';
  reset.className = 'memory-toolbar-btn turg-reset';
  reset.textContent = 'Reset to defaults';
  actions.appendChild(reset);
  panel.appendChild(actions);

  const emit = () => {
    const raw = {};
    for (const [key, input] of Object.entries(inputs)) raw[key] = input.value;
    onChange(normalizeCoefficients(raw));
  };
  panel.addEventListener('change', emit);
  reset.addEventListener('click', () => {
    for (const [key, input] of Object.entries(inputs)) input.value = String(DEFAULT_URGENCY_COEFFICIENTS[key]);
    emit();
  });

  document.body.appendChild(panel);
  panel.style.zIndex = String(topPortalZ());
  const rect = anchor.getBoundingClientRect();
  const width = panel.offsetWidth;
  let left = Math.min(rect.left, window.innerWidth - width - 8);
  if (left < 8) left = 8;
  let top = rect.bottom + 4;
  if (top + panel.offsetHeight > window.innerHeight - 8) top = Math.max(8, rect.top - panel.offsetHeight - 4);
  panel.style.left = `${left}px`;
  panel.style.top = `${top}px`;
  anchor.setAttribute('aria-expanded', 'true');
  bindMenuDismiss(panel, () => {
    anchor.setAttribute('aria-expanded', 'false');
    panel.remove();
  }, ev => !panel.contains(ev.target) && !anchor.contains(ev.target));
  inputs.due.focus();
}
