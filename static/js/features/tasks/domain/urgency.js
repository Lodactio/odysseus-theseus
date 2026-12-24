// Taskwarrior-style urgency for the scheduled-task list (MIT; formula and
// default coefficients from Taskwarrior src/Context.cpp and src/Task.cpp,
// ported, not copied). Each term is a 0..1 factor times a user coefficient:
//
//   due       next run proximity: 0.2 two weeks or more ahead, rising
//             linearly to 1.0 at a week overdue (Taskwarrior's due ramp)
//   blocking  this task starts another task when it finishes (then_task_id)
//   active    a run is queued or running now
//   age       time since the task was created, capped at ageMaxDays
//   blocked   another task starts this one (it waits on that task)
//   waiting   paused
//   failed    last run failed (Theseus addition; 0 = off, as in Taskwarrior)
//
// Completed tasks score 0, as Taskwarrior does for done tasks.

export const DEFAULT_URGENCY_COEFFICIENTS = Object.freeze({
  due: 12.0,
  blocking: 8.0,
  active: 4.0,
  age: 2.0,
  blocked: -5.0,
  waiting: -3.0,
  failed: 0.0,
  ageMaxDays: 365,
});

export const URGENCY_TERMS = [
  { key: 'due', label: 'Next run is near', hint: 'Ramps from 0.2 (two weeks out) to 1.0 (a week overdue).' },
  { key: 'blocking', label: 'Starts another task', hint: 'The task chains into another one when it finishes.' },
  { key: 'active', label: 'Running now', hint: 'A run is queued or in progress.' },
  { key: 'age', label: 'Age', hint: 'Grows with time since the task was created.' },
  { key: 'blocked', label: 'Waits on another task', hint: 'Another task starts this one.' },
  { key: 'waiting', label: 'Paused', hint: 'The task is paused.' },
  { key: 'failed', label: 'Last run failed', hint: 'Not in Taskwarrior; 0 leaves it out.' },
];

const DAY = 86400000;
const COEFF_LIMIT = 100;

/** Coefficients merged over the defaults; junk values fall back. */
export function normalizeCoefficients(raw) {
  const out = { ...DEFAULT_URGENCY_COEFFICIENTS };
  if (!raw || typeof raw !== 'object') return out;
  for (const key of Object.keys(DEFAULT_URGENCY_COEFFICIENTS)) {
    const v = Number(raw[key]);
    if (raw[key] === null || raw[key] === '' || !Number.isFinite(v)) continue;
    out[key] = key === 'ageMaxDays'
      ? Math.max(1, Math.min(36500, Math.round(v)))
      : Math.max(-COEFF_LIMIT, Math.min(COEFF_LIMIT, v));
  }
  return out;
}

/** Taskwarrior's due ramp for a due instant and the current time (ms). */
export function dueFactor(dueMs, nowMs) {
  const daysOverdue = (nowMs - dueMs) / DAY;
  if (daysOverdue >= 7) return 1.0;
  if (daysOverdue >= -14) return ((daysOverdue + 14) * 0.8 / 21) + 0.2;
  return 0.2;
}

export function ageFactor(createdMs, nowMs, maxDays) {
  const age = (nowMs - createdMs) / DAY;
  if (!(age > 0)) return 0;
  return maxDays > 0 && age < maxDays ? age / maxDays : 1.0;
}

const ms = iso => {
  if (!iso) return NaN;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? NaN : t;
};

/**
 * Urgency breakdown for one task: { score, terms: [{key, factor, value}] }.
 * `chainedInto` is the set of task ids some other task starts.
 */
export function taskUrgency(task, { coefficients, nowMs, chainedInto = new Set() }) {
  const c = normalizeCoefficients(coefficients);
  if (task.status === 'completed') return { score: 0, terms: [] };
  const factors = {
    due: Number.isNaN(ms(task.next_run)) ? 0 : dueFactor(ms(task.next_run), nowMs),
    blocking: task.then_task_id ? 1 : 0,
    active: ['queued', 'running'].includes(task.last_run_status) ? 1 : 0,
    age: Number.isNaN(ms(task.created_at)) ? 0 : ageFactor(ms(task.created_at), nowMs, c.ageMaxDays),
    blocked: chainedInto.has(task.id) ? 1 : 0,
    waiting: task.status === 'paused' ? 1 : 0,
    failed: ['error', 'failed'].includes(task.last_run_status) ? 1 : 0,
  };
  const terms = [];
  let score = 0;
  for (const { key } of URGENCY_TERMS) {
    const value = factors[key] * c[key];
    if (factors[key] && value) terms.push({ key, factor: factors[key], value });
    score += value;
  }
  return { score: Math.round(score * 1000) / 1000, terms };
}

/** Ids of tasks that some task in `allTasks` starts when it finishes. */
export function chainTargets(allTasks) {
  return new Set(allTasks.map(t => t.then_task_id).filter(Boolean));
}

/**
 * Tasks sorted most urgent first (ties by name); returns a new array.
 * Pass `chainedInto` (chainTargets of the full list) when sorting a filtered
 * subset, so a hidden task still counts as blocking.
 */
export function sortByUrgency(tasks, { coefficients, nowMs, chainedInto = chainTargets(tasks) }) {
  const scored = tasks.map(task => ({ task, score: taskUrgency(task, { coefficients, nowMs, chainedInto }).score }));
  scored.sort((a, b) => (b.score - a.score) || String(a.task.name || '').localeCompare(String(b.task.name || '')));
  return scored.map(s => s.task);
}
