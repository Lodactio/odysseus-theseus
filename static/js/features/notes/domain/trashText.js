/** The words behind the Notes Trash: what a deleted note is called, a line of what it said, when it was deleted, and when the sweep removes it for good (`deleted_at` plus the server's `note_trash_retention_days`, never a number of our own). Pure, so it is tested without a page. */
import { asDate, relativeTime } from './historyText.js';
import { reminderText } from './noteRules.js';

const HOUR = 60 * 60 * 1000;
const DAY = 24 * HOUR;
// A preview, not the note: the row shows one or two lines of it.
const SNIPPET_CHARS = 160;
const TASK_MARK_RE = /^[ \t]*[-*+][ \t]+\[[ xX]\][ \t]*/gm;
const LIST_MARK_RE = /^[ \t]*(?:[-*+]|\d+[.)])[ \t]+/gm;
const EMPHASIS_RE = /(\*\*|__|~~|`)/g;

const firstChars = (text, n) => {
  const chars = Array.from(text);
  return chars.length > n ? `${chars.slice(0, n).join('').trimEnd()}…` : text;
};

/** The note's text as one line of plain words: no task boxes, images or markdown marks. */
function plainLine(content) {
  return reminderText(String(content || '').replace(TASK_MARK_RE, '').replace(LIST_MARK_RE, ''))
    .replace(EMPHASIS_RE, '')
    .replace(/\s+/g, ' ')
    .trim();
}

/** What the row calls the note: its title, else its first words, else what kind of note it is. */
export function trashTitle(note) {
  const title = String(note?.title || '').trim();
  if (title) return title;
  const text = plainLine(note?.content);
  if (text) return firstChars(text, 60);
  if (note?.note_type === 'drawing' || note?.image_url) return 'Drawing';
  return 'Untitled note';
}

/** A line of what the note said, '' when the title already says all of it. */
export function trashSnippet(note, limit = SNIPPET_CHARS) {
  const text = plainLine(note?.content);
  if (!text) return '';
  const title = String(note?.title || '').trim();
  // An untitled note shows its first words as the title: do not repeat them.
  if (!title) return Array.from(text).length > 60 ? firstChars(text, limit) : '';
  return firstChars(text, limit);
}

/** When the sweep may remove the note: `deleted_at` + `retentionDays`. null when either is unknown. */
export function purgeTime(deletedAt, retentionDays) {
  if (!deletedAt || typeof retentionDays !== 'number' || !Number.isFinite(retentionDays) || retentionDays < 0) return null;
  const deleted = asDate(deletedAt);
  if (Number.isNaN(deleted.getTime())) return null;
  return new Date(deleted.getTime() + retentionDays * DAY);
}

/** "Deleted 2 min ago", "Deleted at 18:04", "Deleted yesterday 18:04", "Deleted 3 Nov 18:04". */
export function deletedText(deletedAt, now, locale = []) {
  const when = relativeTime(deletedAt, now, locale);
  if (!when) return 'Deleted';
  // Today's bare clock ("18:04") takes "at"; "5 min ago", "yesterday 18:04" and dates read on their own.
  return /^\d{1,2}[:.]\d{2}(\s?[ap]\.?m\.?)?$/i.test(when) ? `Deleted at ${when}` : `Deleted ${when}`;
}

/**
 * When the note goes for good, as a person says it: "Removed for good in
 * 29 days", "… in about 5 hours", "… within the hour", or
 * "… at the next sweep" once its time has passed (the server sweeps hourly).
 * '' when the retention is unknown.
 */
export function removalText(deletedAt, retentionDays, now) {
  const at = purgeTime(deletedAt, retentionDays);
  if (!at) return '';
  const left = at.getTime() - now.getTime();
  if (left <= 0) return 'Removed for good at the next sweep';
  if (left <= HOUR) return 'Removed for good within the hour';
  if (left < DAY) {
    const hours = Math.ceil(left / HOUR);
    return `Removed for good in about ${hours} hours`;
  }
  // Counted up, so a note deleted a moment ago with 30 days says 30, not 29.
  return `Removed for good in ${Math.ceil(left / DAY)} days`;
}

/** The line above the list: how long the Trash keeps a note. */
export function retentionText(retentionDays) {
  if (typeof retentionDays !== 'number' || !Number.isFinite(retentionDays)) return 'Deleted notes stay here until they are removed for good.';
  if (retentionDays === 0) return 'The Trash keeps nothing: a deleted note is removed at once. Raise note_trash_retention_days to keep deleted notes here.';
  return `Deleted notes stay here for ${retentionDays === 1 ? '1 day' : `${retentionDays} days`}, then they are removed for good with their history.`;
}

/** "Delete 3 notes forever?" and friends. */
export function countText(count, one, many) {
  return count === 1 ? one : many.replace('{n}', String(count));
}
