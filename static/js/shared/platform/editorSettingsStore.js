/**
 * Device-local storage for the editor engine settings (see
 * shared/domain/editorSettings.js). Changes are announced with a
 * `odysseus:editor-settings` window event so open editors can switch engine
 * or limits without a reload.
 */
import { normalizeEditorSettings } from '../domain/editorSettings.js';

export const EDITOR_SETTINGS_KEY = 'odysseus-editor-settings';
export const EDITOR_SETTINGS_EVENT = 'odysseus:editor-settings';

let cached = null;

export function readEditorSettings() {
  if (cached) return cached;
  let raw = null;
  try { raw = JSON.parse(localStorage.getItem(EDITOR_SETTINGS_KEY) || 'null'); } catch { raw = null; }
  cached = normalizeEditorSettings(raw);
  return cached;
}

export function writeEditorSettings(patch) {
  const next = normalizeEditorSettings({ ...readEditorSettings(), ...(patch || {}) });
  cached = next;
  try { localStorage.setItem(EDITOR_SETTINGS_KEY, JSON.stringify(next)); } catch { /* private mode: keep in memory */ }
  try { window.dispatchEvent(new CustomEvent(EDITOR_SETTINGS_EVENT, { detail: next })); } catch { /* no window */ }
  return next;
}

export function resetEditorSettings() {
  try { localStorage.removeItem(EDITOR_SETTINGS_KEY); } catch { /* ignore */ }
  cached = null;
  return writeEditorSettings({});
}

/** Call `listener(settings)` on every change; returns an unsubscribe function. */
export function onEditorSettingsChange(listener, { signal } = {}) {
  const handler = event => listener(event.detail || readEditorSettings());
  window.addEventListener(EDITOR_SETTINGS_EVENT, handler, { signal });
  // Another tab changed the setting.
  const storage = event => {
    if (event.key !== EDITOR_SETTINGS_KEY) return;
    cached = null;
    listener(readEditorSettings());
  };
  window.addEventListener('storage', storage, { signal });
  return () => {
    window.removeEventListener(EDITOR_SETTINGS_EVENT, handler);
    window.removeEventListener('storage', storage);
  };
}
