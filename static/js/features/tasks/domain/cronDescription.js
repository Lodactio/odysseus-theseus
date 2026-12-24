// Plain-language descriptions and field-level validation for standard
// 5-field cron expressions (minute hour day-of-month month day-of-week).
// The server (croniter, src/task_recurrence.py::cron_error) stays the
// authority; this gives instant inline feedback while typing.

const FIELDS = [
  { key: 'minute', label: 'Minute', min: 0, max: 59 },
  { key: 'hour', label: 'Hour', min: 0, max: 23 },
  { key: 'dom', label: 'Day of month', min: 1, max: 31 },
  { key: 'month', label: 'Month', min: 1, max: 12, names: ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'], nameBase: 1 },
  { key: 'dow', label: 'Weekday', min: 0, max: 7, names: ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT'], nameBase: 0 },
];
const DAY_NAMES = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const MONTH_NAMES = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
const MACROS = {
  '@yearly': '0 0 1 1 *', '@annually': '0 0 1 1 *', '@monthly': '0 0 1 * *',
  '@weekly': '0 0 * * 0', '@daily': '0 0 * * *', '@midnight': '0 0 * * *', '@hourly': '0 * * * *',
};

const pad = n => String(n).padStart(2, '0');

function joinList(items) {
  if (items.length <= 1) return items.join('');
  return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

function ordinal(n) {
  const v = n % 100;
  if (v >= 11 && v <= 13) return `${n}th`;
  return `${n}${({ 1: 'st', 2: 'nd', 3: 'rd' })[n % 10] || 'th'}`;
}

function value(token, field) {
  const up = token.toUpperCase();
  if (field.names) {
    const i = field.names.indexOf(up);
    if (i >= 0) return i + field.nameBase;
  }
  if (!/^\d+$/.test(token)) return NaN;
  return Number(token);
}

// One field -> { any, step, values (sorted unique), ranges: [{from,to,step}] } or { error }.
function parseField(text, field) {
  const parts = text.split(',');
  const items = [];
  for (const part of parts) {
    if (!part) return { error: `${field.label}: empty list item` };
    const [rangeText, stepText, extra] = part.split('/');
    if (extra !== undefined) return { error: `${field.label}: "${part}" has more than one "/"` };
    let step = 1;
    if (stepText !== undefined) {
      if (!/^\d+$/.test(stepText) || Number(stepText) < 1) return { error: `${field.label}: step "/${stepText}" must be a whole number of at least 1` };
      step = Number(stepText);
    }
    let from, to, star = false;
    if (rangeText === '*') { from = field.min; to = field.key === 'dow' ? 6 : field.max; star = true; }
    else if (rangeText.includes('-')) {
      const [a, b] = rangeText.split('-');
      from = value(a, field); to = value(b, field);
      if (Number.isNaN(from) || Number.isNaN(to)) return { error: `${field.label}: "${rangeText}" is not a range like 1-5` };
      if (from > to) return { error: `${field.label}: range ${rangeText} runs backwards` };
    } else {
      from = value(rangeText, field);
      if (Number.isNaN(from)) return { error: `${field.label}: "${rangeText}" is not a number` };
      to = stepText !== undefined ? field.max : from;
    }
    if (from < field.min || to > field.max) return { error: `${field.label}: ${from < field.min ? from : to} is outside ${field.min}-${field.max}` };
    items.push({ from, to, step, star });
  }
  const any = items.length === 1 && items[0].star && items[0].step === 1;
  const set = new Set();
  for (const it of items) for (let v = it.from; v <= it.to; v += it.step) set.add(field.key === 'dow' && v === 7 ? 0 : v);
  return { any, items, values: [...set].sort((a, b) => a - b) };
}

/** { ok: true, fields } or { ok: false, error, field } for an expression. */
export function parseCron(expression) {
  const raw = String(expression || '').trim();
  if (!raw) return { ok: false, error: 'Cron expression is required', field: null };
  const text = MACROS[raw.toLowerCase()] || raw;
  if (text.startsWith('@')) return { ok: false, error: `Unknown shortcut ${raw}`, field: null };
  const tokens = text.split(/\s+/);
  if (tokens.length !== 5) return { ok: false, error: `Cron needs 5 fields (minute hour day month weekday); got ${tokens.length}`, field: null };
  const fields = {};
  for (let i = 0; i < 5; i++) {
    const parsed = parseField(tokens[i], FIELDS[i]);
    if (parsed.error) return { ok: false, error: parsed.error, field: FIELDS[i].key };
    fields[FIELDS[i].key] = parsed;
  }
  return { ok: true, fields };
}

const singleStep = f => f.items.length === 1 && f.items[0].star && f.items[0].step > 1 ? f.items[0].step : 0;
const isSingle = f => f.values.length === 1 && !f.any;

function timePart(minute, hour, formatTime) {
  const mStep = singleStep(minute), hStep = singleStep(hour);
  if (minute.any && hour.any) return 'every minute';
  if (mStep && hour.any) return `every ${mStep} minutes`;
  if (isSingle(minute) && hour.any) return minute.values[0] === 0 ? 'every hour' : `every hour at ${minute.values[0]} minutes past`;
  if (isSingle(minute) && hStep) {
    const m = minute.values[0];
    return `every ${hStep} hours${m ? ` at ${m} minutes past` : ''}`;
  }
  if (isSingle(minute) && !hour.any && hour.values.length <= 6) {
    return `at ${joinList(hour.values.map(h => formatTime(`${pad(h)}:${pad(minute.values[0])}`)))}`;
  }
  if (minute.any && isSingle(hour)) return `every minute from ${formatTime(`${pad(hour.values[0])}:00`)} to ${formatTime(`${pad(hour.values[0])}:59`)}`;
  if (mStep && !hour.any && hour.items.length === 1 && hour.items[0].step === 1) {
    return `every ${mStep} minutes from ${formatTime(`${pad(hour.items[0].from)}:00`)} to ${formatTime(`${pad(hour.items[0].to)}:59`)}`;
  }
  const mins = minute.any ? 'every minute' : `at minute ${joinList(minute.values.map(String))}`;
  const hrs = hour.any ? 'of every hour' : `past hour ${joinList(hour.values.map(String))}`;
  return `${mins} ${hrs}`;
}

function dowPart(dow) {
  const v = dow.values.join(',');
  if (v === '1,2,3,4,5') return 'every weekday';
  if (v === '0,6') return 'every weekend';
  const step = singleStep(dow);
  if (step) return `every ${ordinal(step)} day of the week`;
  // Show a range like "Monday through Thursday" when it is one plain range.
  if (dow.items.length === 1 && dow.items[0].step === 1 && dow.items[0].to - dow.items[0].from >= 2) {
    return `${DAY_NAMES[dow.items[0].from % 7]} through ${DAY_NAMES[dow.items[0].to % 7]}`;
  }
  return `on ${joinList(dow.values.map(d => DAY_NAMES[d]))}`;
}

function domPart(dom) {
  const step = singleStep(dom);
  if (step) return `every ${step} days`;
  return `on the ${joinList(dom.values.map(ordinal))} of the month`;
}

/**
 * { ok: true, text } with a sentence such as "Every weekday at 08:30", or
 * { ok: false, error, field } with the first problem found.
 */
export function describeCron(expression, { formatTime = t => t } = {}) {
  const parsed = parseCron(expression);
  if (!parsed.ok) return parsed;
  const { minute, hour, dom, month, dow } = parsed.fields;
  const time = timePart(minute, hour, formatTime);
  let days = '';
  if (!dom.any && !dow.any) days = `${domPart(dom)} or ${dowPart(dow).replace(/^every /, 'on every ')}`;
  else if (!dom.any) days = domPart(dom);
  else if (!dow.any) days = dowPart(dow);
  const months = month.any ? '' : (singleStep(month) ? `every ${singleStep(month)} months` : `in ${joinList(month.values.map(m => MONTH_NAMES[m - 1]))}`);

  // "Every weekday at 08:30" reads best with the day part first; minute-level
  // schedules read best with the frequency first.
  let sentence;
  const timeFirst = /^every (minute|\d+ minutes|hour|\d+ hours)/.test(time);
  if (!days && !months) sentence = time.startsWith('at ') ? `every day ${time}` : time;
  else if (timeFirst) sentence = [time, days, months].filter(Boolean).join(', ');
  else sentence = [days || 'every day', time, months].filter(Boolean).join(' ');
  return { ok: true, text: sentence.charAt(0).toUpperCase() + sentence.slice(1) };
}
