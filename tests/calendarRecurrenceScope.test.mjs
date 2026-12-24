import test from 'node:test';
import assert from 'node:assert/strict';
import {
  SCOPE, affectsOtherOccurrences, changedSeriesOnlyFields, deleteQuery,
  isRecurringOccurrence, scopeChoices, scopeDialogText, scopedUpdate,
} from '../frontend/src/features/calendar/domain/recurrenceScope.js';

test('only expanded occurrences ask for a scope', () => {
  assert.equal(isRecurringOccurrence({ uid: 'abc::2026-03-18T08:00' }), true);
  assert.equal(isRecurringOccurrence({ uid: 'abc', rrule: 'FREQ=WEEKLY' }), false);
  assert.equal(isRecurringOccurrence(null), false);
});

test('choices are this, following and all, in that order', () => {
  assert.deepEqual(scopeChoices().map((c) => c.scope), [SCOPE.OCCURRENCE, SCOPE.FOLLOWING, SCOPE.SERIES]);
  assert.deepEqual(scopeChoices().map((c) => c.label), ['This event', 'This and following events', 'All events']);
  assert.match(scopeChoices({ action: 'delete' })[0].hint, /^Delete/);
});

test('a series-only change hides "This event"', () => {
  assert.deepEqual(
    scopeChoices({ seriesOnlyChanged: true }).map((c) => c.scope),
    [SCOPE.FOLLOWING, SCOPE.SERIES],
  );
});

test('series-only changes are detected against the loaded event', () => {
  const ev = { rrule: 'FREQ=WEEKLY;BYDAY=MO', all_day: false, color: '#AABBCC', reminder_minutes: 10 };
  assert.deepEqual(changedSeriesOnlyFields(ev, {
    rrule: 'BYDAY=MO;FREQ=WEEKLY', all_day: false, color: '#aabbcc', reminder_minutes: 10, tzid: 'Europe/Berlin',
  }), []);
  assert.deepEqual(changedSeriesOnlyFields(ev, { rrule: 'FREQ=DAILY' }), ['rrule']);
  assert.deepEqual(changedSeriesOnlyFields(ev, { all_day: true, reminder_minutes: null }), ['all_day', 'reminder_minutes']);
  assert.deepEqual(changedSeriesOnlyFields(ev, { color: undefined }), []);
});

test('an occurrence update drops series fields the server rejects', () => {
  const payload = {
    summary: 'S', dtstart: 'a', dtend: 'b', description: '', location: '',
    rrule: 'FREQ=WEEKLY', all_day: false, tzid: 'Europe/Berlin', color: '#fff',
    reminder_minutes: 5, calendar_href: 'c', event_type: 'work',
  };
  assert.deepEqual(scopedUpdate(payload, SCOPE.OCCURRENCE), {
    summary: 'S', dtstart: 'a', dtend: 'b', description: '', location: '', scope: 'occurrence',
  });
  assert.equal(scopedUpdate(payload, SCOPE.FOLLOWING).scope, 'following');
  assert.equal(scopedUpdate(payload, SCOPE.FOLLOWING).rrule, 'FREQ=WEEKLY');
  assert.equal(scopedUpdate({ dtend: 'x' }, SCOPE.SERIES).scope, 'series');
  assert.equal(payload.scope, undefined, 'the caller payload is not mutated');
});

test('delete query and cache invalidation follow the scope', () => {
  assert.equal(deleteQuery(SCOPE.OCCURRENCE), '?scope=occurrence');
  assert.equal(deleteQuery(SCOPE.FOLLOWING), '?scope=following');
  assert.equal(deleteQuery(SCOPE.SERIES), '');
  assert.equal(affectsOtherOccurrences(SCOPE.OCCURRENCE), false);
  assert.equal(affectsOtherOccurrences(SCOPE.FOLLOWING), true);
});

test('dialog text names the event and the action', () => {
  const t = scopeDialogText('move', 'Standup');
  assert.equal(t.title, 'Move recurring event');
  assert.equal(t.message, '"Standup" repeats. Which events do you want to move?');
  assert.equal(t.danger, false);
  assert.equal(scopeDialogText('delete', '').danger, true);
  assert.match(scopeDialogText('delete', '').message, /^This event repeats\./);
});
