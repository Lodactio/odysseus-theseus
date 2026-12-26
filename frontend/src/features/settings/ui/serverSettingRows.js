// Settings rows for server-wide settings that had no row (see
// ../domain/serverSettingRows.js for what each row holds).
//
// Rows are built into `[data-server-setting-rows="<group>"]` containers that
// index.html places inside admin-only cards. Each input saves on change; the
// card's status line (role="status") says what was stored. Loading and saving
// are injected, so this module never fetches on its own.

import {
  SERVER_SETTING_GROUPS,
  choicesFor,
  describeRange,
  describeValue,
  parseInputValue,
  toInputValue,
  unitLabel,
} from '../domain/serverSettingRows.js';

const ROW_CLASS = 'ssr-row';

function inputIdFor(spec) {
  return 'set-ssr-' + spec.key.replace(/_/g, '-');
}

function buildControl(spec, id, describedBy) {
  const options = choicesFor(spec);
  let control;
  if (options) {
    control = document.createElement('select');
    for (const option of options) {
      const el = document.createElement('option');
      el.value = option.value;
      el.textContent = option.label;
      control.append(el);
    }
    control.value = toInputValue(spec, spec.default);
  } else {
    control = document.createElement('input');
    control.type = 'text';
    control.inputMode = spec.kind === 'list' ? 'text' : spec.kind === 'float' ? 'decimal' : 'numeric';
    control.autocomplete = 'off';
    control.spellcheck = false;
    control.placeholder = spec.placeholder || String(spec.default);
  }
  control.id = id;
  control.className = 'settings-select ssr-input';
  control.dataset.settingKey = spec.key;
  control.setAttribute('aria-describedby', describedBy);
  return control;
}

function buildRow(spec) {
  const id = inputIdFor(spec);
  const helpId = id + '-help';
  const hintId = id + '-hint';

  const row = document.createElement('div');
  row.className = ROW_CLASS;
  row.dataset.settingKey = spec.key;

  const line = document.createElement('div');
  line.className = 'settings-row ssr-line';

  const label = document.createElement('label');
  label.className = 'settings-label ssr-label';
  label.htmlFor = id;
  label.textContent = spec.label;

  const control = buildControl(spec, id, helpId + ' ' + hintId);

  const field = document.createElement('span');
  field.className = 'ssr-field';
  field.append(control);
  // Always present, so inputs line up whether or not a row has a unit.
  const unit = document.createElement('span');
  unit.className = 'ssr-unit';
  if (spec.unit) unit.textContent = unitLabel(spec, spec.default);
  else unit.setAttribute('aria-hidden', 'true');
  field.append(unit);
  line.append(label, field);

  const hint = document.createElement('div');
  hint.className = 'ssr-hint';
  hint.id = hintId;

  const help = document.createElement('div');
  help.className = 'ssr-help';
  help.id = helpId;
  help.textContent = spec.help + ' ' + describeRange(spec);

  row.append(line, hint, help);
  return { row, control, hint, unit: field.querySelector('.ssr-unit') };
}

function refreshHint(entry, spec) {
  const plain = choicesFor(spec) || spec.kind === 'list';
  const value = entry.control.value.trim() || (plain ? '' : String(spec.default));
  entry.hint.textContent = plain ? '' : describeValue(spec, value.replace(/[,_\s]/g, ''));
  entry.hint.hidden = !entry.hint.textContent;
  if (spec.unit && entry.unit) entry.unit.textContent = unitLabel(spec, value.replace(/[,_\s]/g, ''));
}

function statusFor(container) {
  const card = container.closest('[data-settings-section]') || container;
  let status = card.querySelector('.ssr-status');
  if (!status) {
    status = document.createElement('div');
    status.className = 'ssr-status';
    status.setAttribute('role', 'status');
    container.after(status);
  }
  return status;
}

function setStatus(status, text, isError) {
  status.textContent = text;
  status.classList.toggle('ssr-status-error', !!isError);
}

/**
 * Build the rows into every container under `root`, fill them from the
 * server's settings and save each change.
 *
 * @param {Element} root
 * @param {object} deps
 * @param {() => Promise<object>} deps.loadSettings   resolves to the settings object
 * @param {(patch: object) => Promise<unknown>} deps.saveSettings  rejects with `.status` on failure
 * @returns {Promise<{ fields: number }>}
 */
export async function mountServerSettingRows(root, deps) {
  const entries = [];
  root.querySelectorAll('[data-server-setting-rows]').forEach(container => {
    const specs = SERVER_SETTING_GROUPS[container.dataset.serverSettingRows];
    if (!specs || container.dataset.ssrMounted === 'true') return;
    container.dataset.ssrMounted = 'true';
    const status = statusFor(container);
    const rows = [];
    for (const spec of specs) {
      const entry = buildRow(spec);
      entry.spec = spec;
      entry.status = status;
      rows.push(entry.row);
      entries.push(entry);
    }
    container.replaceChildren(...rows);
  });
  if (!entries.length) return { fields: 0 };

  for (const entry of entries) {
    refreshHint(entry, entry.spec);
    entry.control.addEventListener('input', () => refreshHint(entry, entry.spec));
    entry.control.addEventListener('change', () => save(entry));
  }

  async function save(entry) {
    const { spec, control, status } = entry;
    const parsed = parseInputValue(spec, control.value);
    if (!parsed.ok) {
      control.setAttribute('aria-invalid', 'true');
      setStatus(status, spec.label + ': not saved. ' + parsed.error, true);
      return;
    }
    control.removeAttribute('aria-invalid');
    control.value = toInputValue(spec, parsed.value);
    refreshHint(entry, spec);
    try {
      await deps.saveSettings({ [spec.key]: parsed.value });
      setStatus(status, spec.label + ': saved.' + (parsed.note ? ' ' + parsed.note : ''), false);
    } catch (error) {
      setStatus(status, error && error.status === 403
        ? 'Admin access is required to change these settings.'
        : spec.label + ': failed to save.', true);
    }
  }

  let settings = null;
  try { settings = await deps.loadSettings(); } catch (error) { settings = null; }
  if (settings && typeof settings === 'object') {
    for (const entry of entries) {
      if (!(entry.spec.key in settings)) continue;
      entry.control.value = toInputValue(entry.spec, settings[entry.spec.key]);
      refreshHint(entry, entry.spec);
    }
  }
  return { fields: entries.length };
}
