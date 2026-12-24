import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildRule,
  defaultRecurrence,
  describeRecurrence,
  parseRule,
  validateRecurrence,
  weekdayCodeOf,
} from '../frontend/src/features/tasks/domain/recurrence.js';
import { describeCron, parseCron } from '../frontend/src/features/tasks/domain/cronDescription.js';
import {
  DEFAULT_URGENCY_COEFFICIENTS,
  ageFactor,
  chainTargets,
  dueFactor,
  normalizeCoefficients,
  sortByUrgency,
  taskUrgency,
} from '../frontend/src/features/tasks/domain/urgency.js';

// ---- recurrence -----------------------------------------------------------

test('weekday codes come from the calendar date alone', () => {
  assert.equal(weekdayCodeOf('2026-12-21'), 'MO');
  assert.equal(weekdayCodeOf('2026-12-20'), 'SU');
  assert.equal(weekdayCodeOf('2024-02-29'), 'TH');
});

test('default rule repeats weekly on the start weekday', () => {
  const s = defaultRecurrence('2026-12-23', '08:30');
  assert.deepEqual(s.byDay, ['WE']);
  assert.equal(buildRule(s), 'DTSTART:20261223T083000\nRRULE:FREQ=WEEKLY;BYDAY=WE');
  assert.equal(describeRecurrence(s), 'Every week on Wednesday at 08:30');
});

test('build and parse round-trip every editor shape', () => {
  const base = defaultRecurrence('2026-12-21', '07:05');
  const shapes = [
    { ...base, freq: 'WEEKLY', interval: 2, byDay: ['MO', 'WE', 'FR'], end: 'count', count: 6 },
    { ...base, freq: 'MONTHLY', monthlyMode: 'nth', nth: -1, nthWeekday: 'FR', end: 'until', until: '2027-06-30' },
    { ...base, freq: 'MONTHLY', monthlyMode: 'day', monthDay: -1 },
    { ...base, freq: 'DAILY', interval: 3 },
    { ...base, freq: 'HOURLY', interval: 4 },
    { ...base, freq: 'YEARLY' },
  ];
  for (const shape of shapes) {
    const rule = buildRule(shape);
    const back = parseRule(rule);
    assert.ok(back, rule);
    assert.equal(buildRule(back), rule);
  }
});

test('weekday order in BYDAY is canonical whatever order days were picked', () => {
  const s = { ...defaultRecurrence('2026-12-21'), byDay: ['FR', 'MO'] };
  assert.match(buildRule(s), /BYDAY=MO,FR$/);
});

test('rules the editor cannot show parse to null', () => {
  assert.equal(parseRule('RRULE:FREQ=DAILY'), null); // no DTSTART
  assert.equal(parseRule('DTSTART:20261221T090000\nRRULE:FREQ=DAILY;BYHOUR=9,17'), null);
  assert.equal(parseRule('DTSTART:20261221T090000\nRRULE:FREQ=MONTHLY;BYDAY=MO,TU'), null);
  assert.equal(parseRule('DTSTART:20261221T090000\nRRULE:FREQ=SECONDLY'), null);
  assert.equal(parseRule('DTSTART:20261221T090000\nEXDATE:20261222T090000\nRRULE:FREQ=DAILY'), null);
});

test('summaries read as plain language', () => {
  const base = defaultRecurrence('2026-12-21', '08:30');
  assert.equal(describeRecurrence({ ...base, byDay: ['MO', 'TU', 'WE', 'TH', 'FR'] }), 'Every weekday at 08:30');
  assert.equal(describeRecurrence({ ...base, byDay: ['SA', 'SU'] }), 'Every weekend at 08:30');
  assert.equal(describeRecurrence({ ...base, interval: 2, byDay: ['MO', 'WE'], end: 'count', count: 6 }),
    'Every 2 weeks on Monday and Wednesday at 08:30, 6 times');
  assert.equal(describeRecurrence({ ...base, freq: 'MONTHLY', monthlyMode: 'nth', nth: 2, nthWeekday: 'TU', end: 'until', until: '2027-03-31' }),
    'Every month on the second Tuesday at 08:30, until 31 March 2027');
  assert.equal(describeRecurrence({ ...base, freq: 'MONTHLY', monthDay: 31 }),
    'Every month on the 31st at 08:30 (months without a 31st are skipped)');
  assert.equal(describeRecurrence({ ...base, freq: 'MONTHLY', monthDay: -1 }), 'Every month on the last day at 08:30');
  assert.equal(describeRecurrence({ ...base, freq: 'DAILY' }), 'Every day at 08:30');
  assert.equal(describeRecurrence({ ...base, freq: 'YEARLY' }), 'Every year on 21 December at 08:30');
  assert.equal(describeRecurrence({ ...base, freq: 'HOURLY', interval: 3 }), 'Every 3 hours at 30 minutes past');
  assert.equal(describeRecurrence({ ...base, freq: 'DAILY', end: 'count', count: 1 }), 'Every day at 08:30, once');
  assert.equal(describeRecurrence({ ...base, freq: 'DAILY' }, { formatTime: () => '8:30 AM' }), 'Every day at 8:30 AM');
});

test('validation names each bad field', () => {
  const base = defaultRecurrence('2026-12-21', '08:30');
  assert.deepEqual(validateRecurrence(base), {});
  assert.ok(validateRecurrence({ ...base, interval: 0 }).interval);
  assert.ok(validateRecurrence({ ...base, byDay: [] }).byDay);
  assert.ok(validateRecurrence({ ...base, time: '25:00' }).time);
  assert.ok(validateRecurrence({ ...base, end: 'until', until: '2026-01-01' }).until);
  assert.ok(validateRecurrence({ ...base, end: 'count', count: 0 }).count);
  assert.ok(validateRecurrence({ ...base, freq: 'MONTHLY', monthDay: 32 }).monthDay);
});

// ---- cron -----------------------------------------------------------------

test('common cron expressions get readable descriptions', () => {
  const cases = {
    '30 8 * * 1-5': 'Every weekday at 08:30',
    '0 9 * * *': 'Every day at 09:00',
    '*/15 * * * *': 'Every 15 minutes',
    '* * * * *': 'Every minute',
    '0 * * * *': 'Every hour',
    '0 */2 * * *': 'Every 2 hours',
    '15 */6 * * *': 'Every 6 hours at 15 minutes past',
    '0 9,17 * * *': 'Every day at 09:00 and 17:00',
    '0 0 1 * *': 'On the 1st of the month at 00:00',
    '0 10 * * 0,6': 'Every weekend at 10:00',
    '0 7 * * MON,WED,FRI': 'On Monday, Wednesday and Friday at 07:00',
    '0 8 * * 1-4': 'Monday through Thursday at 08:00',
    '0 12 1 1 *': 'On the 1st of the month at 12:00 in January',
    '*/10 9-17 * * 1-5': 'Every 10 minutes from 09:00 to 17:59, every weekday',
    '0 9 * * 7': 'On Sunday at 09:00',
    '@daily': 'Every day at 00:00',
  };
  for (const [expr, text] of Object.entries(cases)) {
    const result = describeCron(expr);
    assert.ok(result.ok, `${expr}: ${result.error}`);
    assert.equal(result.text, text, expr);
  }
});

test('cron errors point at the field that is wrong', () => {
  assert.match(describeCron('* * * *').error, /5 fields/);
  assert.equal(describeCron('').error, 'Cron expression is required');
  const bad = parseCron('60 * * * *');
  assert.equal(bad.field, 'minute');
  assert.match(bad.error, /Minute: 60 is outside 0-59/);
  assert.equal(parseCron('0 24 * * *').field, 'hour');
  assert.equal(parseCron('0 0 0 * *').field, 'dom');
  assert.equal(parseCron('0 0 * 13 *').field, 'month');
  assert.match(parseCron('0 0 * * 5-1').error, /backwards/);
  assert.match(parseCron('*/0 * * * *').error, /step/);
  assert.match(parseCron('a * * * *').error, /not a number/);
  assert.match(describeCron('@sometimes').error, /Unknown shortcut/);
});

test('custom time formatting is used in cron descriptions', () => {
  assert.equal(describeCron('30 8 * * 1-5', { formatTime: t => `[${t}]` }).text, 'Every weekday at [08:30]');
});

// ---- urgency --------------------------------------------------------------

const DAY = 86400000;
const NOW = Date.UTC(2026, 11, 20, 12);

test('due ramp matches Taskwarrior', () => {
  assert.equal(dueFactor(NOW - 7 * DAY, NOW), 1);
  assert.equal(dueFactor(NOW - 30 * DAY, NOW), 1);
  assert.equal(dueFactor(NOW + 30 * DAY, NOW), 0.2);
  assert.equal(dueFactor(NOW + 14 * DAY, NOW), 0.2);
  assert.ok(Math.abs(dueFactor(NOW, NOW) - (14 * 0.8 / 21 + 0.2)) < 1e-12);
});

test('age factor grows to 1 at the max age', () => {
  assert.equal(ageFactor(NOW - 365 * DAY, NOW, 365), 1);
  assert.ok(Math.abs(ageFactor(NOW - 73 * DAY, NOW, 365) - 0.2) < 1e-12);
  assert.equal(ageFactor(NOW + DAY, NOW, 365), 0);
});

test('urgency combines terms with the user coefficients', () => {
  const tasks = [
    { id: 'a', name: 'A', status: 'active', next_run: new Date(NOW - 7 * DAY).toISOString(), created_at: new Date(NOW - 365 * DAY).toISOString(), then_task_id: 'b' },
    { id: 'b', name: 'B', status: 'active', next_run: new Date(NOW + 30 * DAY).toISOString() },
    { id: 'c', name: 'C', status: 'paused' },
    { id: 'd', name: 'D', status: 'completed', next_run: new Date(NOW).toISOString() },
    { id: 'e', name: 'E', status: 'active', last_run_status: 'running' },
  ];
  const chainedInto = chainTargets(tasks);
  const c = DEFAULT_URGENCY_COEFFICIENTS;
  assert.equal(taskUrgency(tasks[0], { coefficients: c, nowMs: NOW, chainedInto }).score, 12 + 8 + 2);
  assert.equal(taskUrgency(tasks[1], { coefficients: c, nowMs: NOW, chainedInto }).score, -2.6);
  assert.equal(taskUrgency(tasks[2], { coefficients: c, nowMs: NOW, chainedInto }).score, -3);
  assert.equal(taskUrgency(tasks[3], { coefficients: c, nowMs: NOW, chainedInto }).score, 0);
  assert.equal(taskUrgency(tasks[4], { coefficients: c, nowMs: NOW, chainedInto }).score, 4);
  assert.deepEqual(sortByUrgency(tasks, { coefficients: c, nowMs: NOW }).map(t => t.id), ['a', 'e', 'd', 'b', 'c']);
  // Weights are user settings: flip "paused" to a boost and it moves up.
  assert.equal(sortByUrgency(tasks, { coefficients: { ...c, waiting: 30 }, nowMs: NOW })[0].id, 'c');
});

test('failed-run term is off by default and opt-in', () => {
  const task = { id: 'x', status: 'active', last_run_status: 'error' };
  assert.equal(taskUrgency(task, { coefficients: DEFAULT_URGENCY_COEFFICIENTS, nowMs: NOW }).score, 0);
  assert.equal(taskUrgency(task, { coefficients: { failed: 6 }, nowMs: NOW }).score, 6);
});

test('coefficients are clamped and junk falls back to defaults', () => {
  const n = normalizeCoefficients({ due: '7.5', age: 'nope', blocked: -1e9, ageMaxDays: 0, extra: 3 });
  assert.equal(n.due, 7.5);
  assert.equal(n.age, DEFAULT_URGENCY_COEFFICIENTS.age);
  assert.equal(n.blocked, -100);
  assert.equal(n.ageMaxDays, 1);
  assert.equal(n.extra, undefined);
  assert.deepEqual(normalizeCoefficients(null), { ...DEFAULT_URGENCY_COEFFICIENTS });
});
