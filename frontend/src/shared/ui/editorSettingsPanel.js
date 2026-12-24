/**
 * Settings -> Appearance -> Editors: the editor engine and its size limits
 * (shared/domain/editorSettings.js). Values apply immediately to open
 * Documents and Notes editors through the settings change event.
 */
import { EDITOR_SETTING_DEFAULTS } from '../domain/editorSettings.js';
import { onEditorSettingsChange, readEditorSettings, writeEditorSettings } from '../platform/editorSettingsStore.js';

const FIELDS = {
  engine: 'set-editor-engine',
  visualEngine: 'set-editor-visual-engine',
  highlightMaxChars: 'set-editor-highlight-max',
  modernMaxChars: 'set-editor-modern-max',
  lineNumbers: 'set-editor-line-numbers',
  activeLine: 'set-editor-active-line',
};

function render(root, settings) {
  for (const [key, id] of Object.entries(FIELDS)) {
    const el = root.querySelector(`#${id}`);
    if (!el || el === document.activeElement) continue;
    if (el.type === 'checkbox') el.checked = !!settings[key];
    else el.value = String(settings[key]);
  }
}

/** Bind the Editors settings card inside `root` (the settings modal). Safe to call once. */
export function initEditorSettingsPanel(root = document) {
  const card = root.querySelector('[data-settings-section="editors"]');
  if (!card || card.dataset.bound === '1') return;
  card.dataset.bound = '1';
  for (const [key, id] of Object.entries(FIELDS)) {
    const el = card.querySelector(`#${id}`);
    if (!el) continue;
    const commit = () => {
      let value;
      if (el.type === 'checkbox') value = el.checked;
      else if (el.tagName === 'SELECT') value = el.value;
      else value = el.value.trim() === '' ? EDITOR_SETTING_DEFAULTS[key] : el.value.replace(/[\s,_]/g, '');
      const next = writeEditorSettings({ [key]: value });
      render(card, next);
    };
    el.addEventListener('change', commit);
    if (el.tagName === 'INPUT' && el.type !== 'checkbox') el.addEventListener('blur', commit);
  }
  render(card, readEditorSettings());
  onEditorSettingsChange(settings => render(card, settings));
}
