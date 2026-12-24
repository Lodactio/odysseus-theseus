// HTTP adapters for the Tasks schedule form and list preferences.

export const SORT_PREF_KEY = 'tasks_list_sort';
export const URGENCY_PREF_KEY = 'tasks_urgency_coefficients';

/**
 * Validate a schedule and fetch its next run times without saving.
 * Resolves to { valid, error, next_runs, timezone }; network failures
 * resolve to { valid: null, error } so the form can stay usable offline.
 */
export async function previewSchedule(fields, { signal } = {}) {
  try {
    const res = await fetch('/api/tasks/schedule-preview', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(fields),
      signal,
    });
    if (!res.ok) return { valid: null, error: `Preview unavailable (HTTP ${res.status})`, next_runs: [] };
    return await res.json();
  } catch (error) {
    if (error && error.name === 'AbortError') throw error;
    return { valid: null, error: 'Preview unavailable (offline?)', next_runs: [] };
  }
}

/** Per-user preference value, or undefined when unset or unreachable. */
export async function loadPref(key) {
  try {
    const res = await fetch(`/api/prefs/${encodeURIComponent(key)}`, { credentials: 'same-origin' });
    if (!res.ok) return undefined;
    const data = await res.json();
    return data && data.value !== null ? data.value : undefined;
  } catch (_) {
    return undefined;
  }
}

/** Save a per-user preference; resolves to true on success. */
export async function savePref(key, value) {
  try {
    const res = await fetch(`/api/prefs/${encodeURIComponent(key)}`, {
      method: 'PUT',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ value }),
    });
    return res.ok;
  } catch (_) {
    return false;
  }
}
