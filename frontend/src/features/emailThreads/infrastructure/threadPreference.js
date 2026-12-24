/** Browser persistence for the threaded/flat list choice (same pattern as odysseus.email.showTags). */
import { parseThreadedPreference } from '../domain/threadGrouping.js';

export const THREADED_LIST_KEY = 'odysseus.email.threadedList';

export function loadThreadedPreference(storage = globalThis.localStorage) {
  try { return parseThreadedPreference(storage?.getItem(THREADED_LIST_KEY)); }
  catch { return parseThreadedPreference(null); }
}

export function saveThreadedPreference(enabled, storage = globalThis.localStorage) {
  try { storage?.setItem(THREADED_LIST_KEY, enabled ? '1' : '0'); } catch {}
}
