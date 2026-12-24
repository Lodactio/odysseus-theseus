// Tasks feature entry: the schedule form's recurrence editor, cron
// description and run preview, and the urgency sort for the task list.
// Composed here so UI modules never reach the HTTP adapters directly.
import { createRecurrenceEditor } from './ui/recurrenceEditor.js';
import { createSchedulePreview } from './ui/schedulePreview.js';
import { attachCronDescription } from './ui/cronField.js';
import { toggleUrgencyPanel } from './ui/urgencyPanel.js';
import { previewSchedule, loadPref, savePref, SORT_PREF_KEY, URGENCY_PREF_KEY } from './infrastructure/http.js';
import { parseRule, describeRecurrence } from './domain/recurrence.js';
import { describeCron } from './domain/cronDescription.js';
import { DEFAULT_URGENCY_COEFFICIENTS, URGENCY_TERMS, chainTargets, normalizeCoefficients, sortByUrgency, taskUrgency } from './domain/urgency.js';

export {
  createRecurrenceEditor,
  attachCronDescription,
  toggleUrgencyPanel,
  parseRule,
  describeRecurrence,
  describeCron,
  DEFAULT_URGENCY_COEFFICIENTS,
  URGENCY_TERMS,
  chainTargets,
  normalizeCoefficients,
  sortByUrgency,
  taskUrgency,
};

/** Run preview bound to the server's schedule-preview endpoint. */
export function createServerSchedulePreview(options) {
  return createSchedulePreview({ ...options, fetchPreview: previewSchedule });
}

/** The saved list sort and urgency weights for the signed-in user. */
export async function loadTaskListPrefs() {
  const [sort, coefficients] = await Promise.all([loadPref(SORT_PREF_KEY), loadPref(URGENCY_PREF_KEY)]);
  return {
    sort: typeof sort === 'string' ? sort : null,
    coefficients: normalizeCoefficients(coefficients),
  };
}

export const saveTaskListSort = sort => savePref(SORT_PREF_KEY, sort);
export const saveUrgencyCoefficients = coefficients => savePref(URGENCY_PREF_KEY, normalizeCoefficients(coefficients));
