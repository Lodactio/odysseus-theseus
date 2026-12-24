// Edit scope for one occurrence of a repeating event: "This event",
// "This and following events" or "All events" (Nextcloud calendar-js
// semantics; the server owns the recurrence data, see
// routes/calendar_routes.py update_event / delete_event `scope`).

export const SCOPE = Object.freeze({
  OCCURRENCE: 'occurrence',
  FOLLOWING: 'following',
  SERIES: 'series',
});

// Fields the server only accepts for a whole series (the occurrence scope
// rejects them with 400), mirrored from _SERIES_ONLY_FIELDS.
export const SERIES_ONLY_FIELDS = Object.freeze(['rrule', 'all_day', 'color', 'reminder_minutes', 'tzid']);

// Payload keys the event form sends that are not occurrence data.
const NON_OCCURRENCE_FIELDS = new Set([...SERIES_ONLY_FIELDS, 'calendar_href', 'event_type', 'scope']);

/** An expanded occurrence of a series: its uid is "{series_uid}::{key}". */
export function isRecurringOccurrence(ev) {
  return !!(ev && typeof ev.uid === 'string' && ev.uid.includes('::'));
}

function normRrule(value) {
  return String(value || '')
    .split(';')
    .map((part) => part.trim().toUpperCase())
    .filter(Boolean)
    .sort()
    .join(';');
}

function normColor(value) {
  return String(value || '').trim().toLowerCase();
}

/**
 * Names of the series-only fields the form payload changes compared with the
 * event as loaded. A change to any of them cannot apply to one occurrence.
 */
export function changedSeriesOnlyFields(existing, payload) {
  const ev = existing || {};
  const data = payload || {};
  const changed = [];
  if ('rrule' in data && normRrule(data.rrule) !== normRrule(ev.rrule)) changed.push('rrule');
  if ('all_day' in data && !!data.all_day !== !!ev.all_day) changed.push('all_day');
  if ('color' in data && data.color !== undefined && normColor(data.color) !== normColor(ev.color)) changed.push('color');
  if ('reminder_minutes' in data) {
    const before = ev.reminder_minutes ?? null;
    const after = data.reminder_minutes ?? null;
    if (before !== after) changed.push('reminder_minutes');
  }
  return changed;
}

/**
 * The choices to offer, in order. "This event" is left out when the edit
 * changes something only a series has (the repeat rule, all-day, colour or
 * reminder), as Nextcloud does for a changed rule.
 */
export function scopeChoices({ action = 'edit', seriesOnlyChanged = false } = {}) {
  const verb = { delete: 'Delete', move: 'Move' }[action] || 'Change';
  const choices = [];
  if (!seriesOnlyChanged) {
    choices.push({ scope: SCOPE.OCCURRENCE, label: 'This event', hint: `${verb} only this occurrence` });
  }
  choices.push(
    { scope: SCOPE.FOLLOWING, label: 'This and following events', hint: `${verb} this and every later occurrence` },
    { scope: SCOPE.SERIES, label: 'All events', hint: `${verb} every occurrence in the series` },
  );
  return choices;
}

const TITLES = Object.freeze({
  edit: 'Edit recurring event',
  move: 'Move recurring event',
  resize: 'Change recurring event',
  delete: 'Delete recurring event',
});

/** Title and question for the dialog. */
export function scopeDialogText(action, summary) {
  const name = String(summary || '').trim();
  const subject = name ? `"${name}" repeats.` : 'This event repeats.';
  const verbs = { edit: 'change', move: 'move', resize: 'change', delete: 'delete' };
  return {
    title: TITLES[action] || TITLES.edit,
    message: `${subject} Which events do you want to ${verbs[action] || verbs.edit}?`,
    danger: action === 'delete',
  };
}

/** The PUT body for ``payload`` under ``scope``. */
export function scopedUpdate(payload, scope) {
  const data = { ...(payload || {}) };
  if (scope === SCOPE.OCCURRENCE) {
    for (const key of Object.keys(data)) {
      if (NON_OCCURRENCE_FIELDS.has(key)) delete data[key];
    }
    data.scope = SCOPE.OCCURRENCE;
    return data;
  }
  data.scope = scope === SCOPE.FOLLOWING ? SCOPE.FOLLOWING : SCOPE.SERIES;
  return data;
}

/** The DELETE query string for ``scope``. */
export function deleteQuery(scope) {
  if (scope === SCOPE.OCCURRENCE) return '?scope=occurrence';
  if (scope === SCOPE.FOLLOWING) return '?scope=following';
  return '';
}

/**
 * Whether cached occurrences other than ``uid`` itself are stale after a
 * change with ``scope`` (any change but a single occurrence one).
 */
export function affectsOtherOccurrences(scope) {
  return scope !== SCOPE.OCCURRENCE;
}
