// Public entry of the maintained Calendar feature code. The Calendar window
// itself is still static/js/calendar.js; it imports from here.
export {
  SCOPE, SERIES_ONLY_FIELDS, affectsOtherOccurrences, changedSeriesOnlyFields,
  deleteQuery, isRecurringOccurrence, scopeChoices, scopeDialogText, scopedUpdate,
} from './domain/recurrenceScope.js';
export { chooseRecurrenceScope } from './ui/recurrenceScopeDialog.js';
