// RFC 5545 recurrence rules for scheduled tasks: editor state <-> rule text,
// validation and a plain-language summary. The server evaluates the rule
// (src/task_recurrence.py); this module never computes run times itself.
//
// Rule text is a floating DTSTART (wall clock in the task's zone) and one
// RRULE line, e.g. "DTSTART:20261221T083000\nRRULE:FREQ=WEEKLY;BYDAY=MO,WE".

export const FREQUENCIES = ['HOURLY', 'DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY'];
// Monday first, matching the rest of the Tasks form.
export const WEEKDAYS = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'];
export const WEEKDAY_NAMES = { MO: 'Monday', TU: 'Tuesday', WE: 'Wednesday', TH: 'Thursday', FR: 'Friday', SA: 'Saturday', SU: 'Sunday' };
export const MONTH_NAMES = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
const UNIT = { HOURLY: 'hour', DAILY: 'day', WEEKLY: 'week', MONTHLY: 'month', YEARLY: 'year' };
const NTH_WORDS = { 1: 'first', 2: 'second', 3: 'third', 4: 'fourth', '-1': 'last' };

const pad = (n, w = 2) => String(n).padStart(w, '0');

function ordinal(n) {
  const v = n % 100;
  if (v >= 11 && v <= 13) return `${n}th`;
  return `${n}${({ 1: 'st', 2: 'nd', 3: 'rd' })[n % 10] || 'th'}`;
}

export function joinList(items) {
  if (items.length <= 1) return items.join('');
  return `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}

/** JS weekday (0 = Sunday) of a YYYY-MM-DD date, computed without a clock. */
export function weekdayOf(isoDate) {
  const [y, m, d] = isoDate.split('-').map(Number);
  // Zeller-style via UTC epoch days: 1970-01-01 was a Thursday (4).
  const days = Math.floor(Date.UTC(y, m - 1, d) / 86400000);
  return ((days % 7) + 7 + 4) % 7;
}

/** RRULE weekday code (MO..SU) of a YYYY-MM-DD date. */
export function weekdayCodeOf(isoDate) {
  return WEEKDAYS[(weekdayOf(isoDate) + 6) % 7];
}

/** Default editor state for a start date ("YYYY-MM-DD") and time ("HH:MM"). */
export function defaultRecurrence(start, time = '09:00') {
  const day = Number(start.slice(8, 10));
  const nth = Math.min(Math.ceil(day / 7), 4);
  return {
    freq: 'WEEKLY',
    interval: 1,
    byDay: [weekdayCodeOf(start)],
    monthlyMode: 'day',
    monthDay: day,
    nth,
    nthWeekday: weekdayCodeOf(start),
    end: 'never',
    until: '',
    count: 10,
    start,
    time,
  };
}

/** Field-keyed validation messages; an empty object means valid. */
export function validateRecurrence(state) {
  const errors = {};
  if (!FREQUENCIES.includes(state.freq)) errors.freq = 'Choose how often it repeats';
  if (!Number.isInteger(state.interval) || state.interval < 1 || state.interval > 999) errors.interval = 'Enter a whole number from 1 to 999';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(state.start || '')) errors.start = 'Pick a start date';
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(state.time || '')) errors.time = 'Pick a time';
  if (state.freq === 'WEEKLY' && !(state.byDay || []).length) errors.byDay = 'Pick at least one day';
  if (state.freq === 'MONTHLY') {
    if (state.monthlyMode === 'day' && !(state.monthDay === -1 || (Number.isInteger(state.monthDay) && state.monthDay >= 1 && state.monthDay <= 31))) errors.monthDay = 'Pick a day from 1 to 31, or the last day';
    if (state.monthlyMode === 'nth' && (![1, 2, 3, 4, -1].includes(state.nth) || !WEEKDAYS.includes(state.nthWeekday))) errors.nth = 'Pick which weekday of the month';
  }
  if (state.end === 'until') {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(state.until || '')) errors.until = 'Pick an end date';
    else if (state.start && state.until < state.start) errors.until = 'The end date is before the start date';
  }
  if (state.end === 'count' && (!Number.isInteger(state.count) || state.count < 1 || state.count > 9999)) errors.count = 'Enter a number of runs from 1 to 9999';
  return errors;
}

/** Rule text (DTSTART + RRULE) for a valid editor state. */
export function buildRule(state) {
  const [y, mo, d] = state.start.split('-');
  const [hh, mm] = state.time.split(':');
  const parts = [`FREQ=${state.freq}`];
  if (state.interval > 1) parts.push(`INTERVAL=${state.interval}`);
  if (state.freq === 'WEEKLY') parts.push(`BYDAY=${WEEKDAYS.filter(code => state.byDay.includes(code)).join(',')}`);
  if (state.freq === 'MONTHLY') {
    if (state.monthlyMode === 'nth') parts.push(`BYDAY=${state.nth}${state.nthWeekday}`);
    else parts.push(`BYMONTHDAY=${state.monthDay}`);
  }
  if (state.end === 'until') parts.push(`UNTIL=${state.until.replace(/-/g, '')}T235959`);
  if (state.end === 'count') parts.push(`COUNT=${state.count}`);
  return `DTSTART:${y}${mo}${d}T${hh}${mm}00\nRRULE:${parts.join(';')}`;
}

/**
 * Editor state for rule text, or null when the rule uses parts the editor
 * cannot show (the form then keeps the text as-is in an advanced field).
 */
export function parseRule(text) {
  const lines = String(text || '').replace(/\r/g, '').split('\n').map(l => l.trim()).filter(Boolean);
  let start = null, time = null, rule = null;
  for (const line of lines) {
    const up = line.toUpperCase();
    const dt = /^DTSTART:(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})$/.exec(up);
    if (dt) { start = `${dt[1]}-${dt[2]}-${dt[3]}`; time = `${dt[4]}:${dt[5]}`; continue; }
    if (up.startsWith('RRULE:')) { rule = up.slice(6); continue; }
    return null;
  }
  if (!rule || !start) return null;
  const kv = {};
  for (const piece of rule.split(';').filter(Boolean)) {
    const [k, v = ''] = piece.split('=');
    kv[k] = v;
  }
  const state = defaultRecurrence(start, time);
  state.freq = kv.FREQ;
  if (!FREQUENCIES.includes(state.freq)) return null;
  state.interval = kv.INTERVAL ? Number(kv.INTERVAL) : 1;
  const known = new Set(['FREQ', 'INTERVAL', 'BYDAY', 'BYMONTHDAY', 'UNTIL', 'COUNT']);
  if (Object.keys(kv).some(k => !known.has(k))) return null;
  if (kv.BYDAY !== undefined) {
    if (state.freq === 'WEEKLY') {
      const days = kv.BYDAY.split(',');
      if (!days.every(code => WEEKDAYS.includes(code))) return null;
      state.byDay = days;
    } else if (state.freq === 'MONTHLY') {
      const m = /^(-1|[1-4])(MO|TU|WE|TH|FR|SA|SU)$/.exec(kv.BYDAY);
      if (!m || kv.BYMONTHDAY !== undefined) return null;
      state.monthlyMode = 'nth';
      state.nth = Number(m[1]);
      state.nthWeekday = m[2];
    } else return null;
  } else if (state.freq === 'WEEKLY') {
    state.byDay = [weekdayCodeOf(start)];
  }
  if (kv.BYMONTHDAY !== undefined) {
    if (state.freq !== 'MONTHLY' || !/^(-1|[1-9]|[12]\d|3[01])$/.test(kv.BYMONTHDAY)) return null;
    state.monthlyMode = 'day';
    state.monthDay = Number(kv.BYMONTHDAY);
  }
  if (kv.UNTIL !== undefined) {
    const u = /^(\d{4})(\d{2})(\d{2})(T\d{6})?$/.exec(kv.UNTIL);
    if (!u) return null;
    state.end = 'until';
    state.until = `${u[1]}-${u[2]}-${u[3]}`;
  } else if (kv.COUNT !== undefined) {
    state.end = 'count';
    state.count = Number(kv.COUNT);
  } else {
    state.end = 'never';
  }
  return state;
}

function formatDate(isoDate) {
  const [y, m, d] = isoDate.split('-').map(Number);
  return `${d} ${MONTH_NAMES[m - 1]} ${y}`;
}

/**
 * Plain-language summary, e.g. "Every 2 weeks on Monday and Wednesday at
 * 08:30, 6 times". `formatTime(hhmm)` lets the UI use the viewer's locale.
 */
export function describeRecurrence(state, { formatTime = t => t } = {}) {
  const n = state.interval || 1;
  const unit = UNIT[state.freq] || 'day';
  let head;
  if (state.freq === 'DAILY' && n === 1) head = 'Every day';
  else if (state.freq === 'HOURLY' && n === 1) head = 'Every hour';
  else head = n === 1 ? `Every ${unit}` : `Every ${n} ${unit}s`;

  let on = '';
  if (state.freq === 'WEEKLY') {
    const days = WEEKDAYS.filter(code => (state.byDay || []).includes(code));
    if (n === 1 && days.join(',') === 'MO,TU,WE,TH,FR') { head = 'Every weekday'; }
    else if (n === 1 && days.join(',') === 'SA,SU') { head = 'Every weekend'; }
    else if (days.length === 7) { on = ' on every day of the week'; }
    else on = ` on ${joinList(days.map(code => WEEKDAY_NAMES[code]))}`;
  } else if (state.freq === 'MONTHLY') {
    if (state.monthlyMode === 'nth') on = ` on the ${NTH_WORDS[state.nth]} ${WEEKDAY_NAMES[state.nthWeekday]}`;
    else if (state.monthDay === -1) on = ' on the last day';
    else on = ` on the ${ordinal(state.monthDay)}`;
  } else if (state.freq === 'YEARLY' && state.start) {
    const [, m, d] = state.start.split('-').map(Number);
    on = ` on ${d} ${MONTH_NAMES[m - 1]}`;
  }

  const at = state.freq === 'HOURLY'
    ? ` at ${Number(state.time.slice(3, 5))} minute${Number(state.time.slice(3, 5)) === 1 ? '' : 's'} past`
    : ` at ${formatTime(state.time)}`;

  let tail = '';
  if (state.end === 'until' && state.until) tail = `, until ${formatDate(state.until)}`;
  else if (state.end === 'count') tail = state.count === 1 ? ', once' : `, ${state.count} times`;

  let note = '';
  if (state.freq === 'MONTHLY' && state.monthlyMode === 'day' && state.monthDay >= 29) {
    note = ` (months without a ${ordinal(state.monthDay)} are skipped)`;
  }
  return `${head}${on}${at}${tail}${note}`;
}
