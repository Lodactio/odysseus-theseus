// RRULE recurrence editor for the Tasks schedule form: frequency, interval,
// weekdays, monthly day or nth weekday, start, and end (never / on a date /
// after N runs), with inline errors and a live plain-language summary.
import {
  FREQUENCIES,
  WEEKDAYS,
  WEEKDAY_NAMES,
  buildRule,
  defaultRecurrence,
  describeRecurrence,
  validateRecurrence,
} from '../domain/recurrence.js';

const UNIT_LABELS = { HOURLY: ['hour', 'hours'], DAILY: ['day', 'days'], WEEKLY: ['week', 'weeks'], MONTHLY: ['month', 'months'], YEARLY: ['year', 'years'] };
const NTH_OPTIONS = [[1, 'first'], [2, 'second'], [3, 'third'], [4, 'fourth'], [-1, 'last']];

let _uid = 0;

function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null) continue;
    if (key === 'className') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key in node && typeof value !== 'string') node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

function select(id, options, value, label) {
  const sel = el('select', { id, className: 'task-form-input tsched-select', 'aria-label': label });
  for (const [v, text] of options) {
    const opt = el('option', { value: String(v), text });
    if (String(v) === String(value)) opt.selected = true;
    sel.appendChild(opt);
  }
  return sel;
}

function numberInput(id, value, { min, max, label }) {
  return el('input', { id, type: 'number', className: 'task-form-input tsched-num', min: String(min), max: String(max), step: '1', value: String(value), inputmode: 'numeric', 'aria-label': label });
}

/**
 * Build the editor. `initial` is editor state (domain/recurrence.js) or null
 * for a new rule starting `today` ("YYYY-MM-DD") at `time` ("HH:MM").
 * `onChange(state, { valid, rule })` runs after every edit.
 */
export function createRecurrenceEditor({ initial = null, today, time = '09:00', formatTime = t => t, onChange = () => {} }) {
  const uid = `tsched-${++_uid}`;
  const state = initial ? { ...initial, byDay: [...(initial.byDay || [])] } : defaultRecurrence(today, time);
  const root = el('div', { className: 'tsched-editor', role: 'group', 'aria-label': 'Repeat rule' });

  // --- Repeat every N <unit> ---
  const interval = numberInput(`${uid}-interval`, state.interval, { min: 1, max: 999, label: 'Repeat interval' });
  const freq = select(`${uid}-freq`, FREQUENCIES.map(f => [f, UNIT_LABELS[f][state.interval === 1 ? 0 : 1]]), state.freq, 'Repeat unit');
  const everyRow = el('div', { className: 'tsched-row' }, [
    el('label', { className: 'tsched-label', for: `${uid}-interval`, text: 'Repeat every' }), interval, freq,
  ]);

  // --- Weekly: weekday toggles ---
  const dayButtons = WEEKDAYS.map(code => el('button', {
    type: 'button', className: 'tsched-day', 'data-day': code,
    'aria-pressed': String(state.byDay.includes(code)), 'aria-label': WEEKDAY_NAMES[code], title: WEEKDAY_NAMES[code],
    text: WEEKDAY_NAMES[code].slice(0, 2),
  }));
  const daysLabelId = `${uid}-days-label`;
  const weeklyRow = el('div', { className: 'tsched-row tsched-weekly' }, [
    el('span', { className: 'tsched-label', id: daysLabelId, text: 'On' }),
    el('div', { className: 'tsched-days', role: 'group', 'aria-labelledby': daysLabelId }, dayButtons),
  ]);

  // --- Monthly: day of month or nth weekday ---
  const modeName = `${uid}-mmode`;
  const modeDay = el('input', { type: 'radio', name: modeName, value: 'day', id: `${uid}-mmode-day`, checked: state.monthlyMode !== 'nth' });
  const modeNth = el('input', { type: 'radio', name: modeName, value: 'nth', id: `${uid}-mmode-nth`, checked: state.monthlyMode === 'nth' });
  const dayOptions = [...Array.from({ length: 31 }, (_, i) => [i + 1, String(i + 1)]), [-1, 'last day']];
  const monthDay = select(`${uid}-mday`, dayOptions, state.monthDay, 'Day of the month');
  const nth = select(`${uid}-nth`, NTH_OPTIONS, state.nth, 'Which week of the month');
  const nthDay = select(`${uid}-nthday`, WEEKDAYS.map(c => [c, WEEKDAY_NAMES[c]]), state.nthWeekday, 'Weekday');
  const monthlyRow = el('div', { className: 'tsched-row tsched-monthly', role: 'radiogroup', 'aria-label': 'Monthly on' }, [
    el('div', { className: 'tsched-choice' }, [modeDay, el('label', { for: modeDay.id, text: 'On day' }), monthDay]),
    el('div', { className: 'tsched-choice' }, [modeNth, el('label', { for: modeNth.id, text: 'On the' }), nth, nthDay]),
  ]);

  // --- Start date + time ---
  const start = el('input', { type: 'date', id: `${uid}-start`, className: 'task-form-input tsched-date', value: state.start, 'aria-label': 'Start date' });
  const timeInput = el('input', { type: 'time', id: `${uid}-time`, className: 'task-form-input tsched-time', value: state.time, step: '60', 'aria-label': 'Time' });
  const startRow = el('div', { className: 'tsched-row' }, [
    el('label', { className: 'tsched-label', for: start.id, text: 'Starts' }), start,
    el('label', { className: 'tsched-label tsched-label-inline', for: timeInput.id, text: 'at' }), timeInput,
  ]);

  // --- End ---
  const endName = `${uid}-end`;
  const endNever = el('input', { type: 'radio', name: endName, value: 'never', id: `${uid}-end-never`, checked: state.end === 'never' });
  const endUntil = el('input', { type: 'radio', name: endName, value: 'until', id: `${uid}-end-until`, checked: state.end === 'until' });
  const endCount = el('input', { type: 'radio', name: endName, value: 'count', id: `${uid}-end-count`, checked: state.end === 'count' });
  const until = el('input', { type: 'date', id: `${uid}-until`, className: 'task-form-input tsched-date', value: state.until || '', 'aria-label': 'End date' });
  const count = numberInput(`${uid}-count`, state.count || 10, { min: 1, max: 9999, label: 'Number of runs' });
  const endRow = el('div', { className: 'tsched-row tsched-end', role: 'radiogroup', 'aria-label': 'Ends' }, [
    el('span', { className: 'tsched-label', text: 'Ends' }),
    el('div', { className: 'tsched-end-options' }, [
      el('div', { className: 'tsched-choice' }, [endNever, el('label', { for: endNever.id, text: 'Never' })]),
      el('div', { className: 'tsched-choice' }, [endUntil, el('label', { for: endUntil.id, text: 'On' }), until]),
      el('div', { className: 'tsched-choice' }, [endCount, el('label', { for: endCount.id, text: 'After' }), count, el('span', { className: 'tsched-unit', text: 'runs' })]),
    ]),
  ]);

  const errorBox = el('div', { className: 'tsched-error', id: `${uid}-error`, role: 'alert' });
  errorBox.hidden = true;
  const summary = el('div', { className: 'tsched-summary', id: `${uid}-summary`, 'aria-live': 'polite' });
  root.append(everyRow, weeklyRow, monthlyRow, startRow, endRow, errorBox, summary);

  const fieldInputs = { interval: [interval], byDay: dayButtons, monthDay: [monthDay], nth: [nth, nthDay], start: [start], time: [timeInput], until: [until], count: [count] };

  function read() {
    state.interval = Number(interval.value);
    state.freq = freq.value;
    state.byDay = dayButtons.filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.dataset.day);
    state.monthlyMode = modeNth.checked ? 'nth' : 'day';
    state.monthDay = Number(monthDay.value);
    state.nth = Number(nth.value);
    state.nthWeekday = nthDay.value;
    state.start = start.value;
    state.time = timeInput.value;
    state.end = endUntil.checked ? 'until' : endCount.checked ? 'count' : 'never';
    state.until = until.value;
    state.count = Number(count.value);
  }

  function render() {
    weeklyRow.hidden = state.freq !== 'WEEKLY';
    monthlyRow.hidden = state.freq !== 'MONTHLY';
    monthDay.disabled = state.monthlyMode !== 'day';
    nth.disabled = nthDay.disabled = state.monthlyMode !== 'nth';
    until.disabled = state.end !== 'until';
    count.disabled = state.end !== 'count';
    // Unit labels follow the interval's number ("1 week", "2 weeks").
    for (const opt of freq.options) opt.textContent = UNIT_LABELS[opt.value][state.interval === 1 ? 0 : 1];
    const errors = validateRecurrence(state);
    for (const [field, inputs] of Object.entries(fieldInputs)) {
      for (const input of inputs) {
        if (errors[field]) { input.setAttribute('aria-invalid', 'true'); input.setAttribute('aria-describedby', errorBox.id); }
        else { input.removeAttribute('aria-invalid'); input.removeAttribute('aria-describedby'); }
      }
    }
    const messages = Object.values(errors);
    errorBox.textContent = messages.join(' · ');
    errorBox.hidden = !messages.length;
    const valid = !messages.length;
    summary.textContent = valid ? describeRecurrence(state, { formatTime }) : '';
    summary.hidden = !valid;
    return { valid, rule: valid ? buildRule(state) : null };
  }

  function changed() {
    read();
    onChange({ ...state }, render());
  }

  root.addEventListener('input', changed);
  root.addEventListener('change', changed);
  for (const button of dayButtons) {
    button.addEventListener('click', () => {
      button.setAttribute('aria-pressed', String(button.getAttribute('aria-pressed') !== 'true'));
      changed();
    });
  }

  const initialResult = render();
  return {
    element: root,
    getState: () => ({ ...state }),
    getResult: () => render(),
    /** Fire onChange once with the current state (after mounting). */
    emit: () => onChange({ ...state }, initialResult),
  };
}
