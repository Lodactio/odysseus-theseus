import test from 'node:test';
import assert from 'node:assert/strict';
import {
  SERVER_SETTING_GROUPS,
  allServerSettingFields,
  describeRange,
  describeValue,
  formatDuration,
  groupDigits,
  parseInputValue,
  toInputValue,
} from '../frontend/src/features/settings/domain/serverSettingRows.js';
import { getSettingsSection, searchSettings } from '../static/js/settings/registry.js';

const spec = key => allServerSettingFields().find(f => f.key === key);

test('every setting appears once, with a label, help text and a default inside its range', () => {
  const keys = allServerSettingFields().map(f => f.key);
  assert.equal(new Set(keys).size, keys.length);
  for (const f of allServerSettingFields()) {
    assert.ok(f.label && f.help, f.key);
    if (f.kind === 'int' || f.kind === 'float') {
      assert.ok(f.min <= f.default && f.default <= f.max, f.key);
    }
    if (f.kind === 'choice') assert.ok(f.choices.some(c => c.value === f.default), f.key);
  }
});

test('typed values are clamped to the server range, blank means the default', () => {
  const grace = spec('task_misfire_grace_seconds');
  assert.deepEqual(parseInputValue(grace, '86400'), { ok: true, value: 86400, note: '' });
  assert.deepEqual(parseInputValue(grace, '1,000'), { ok: true, value: 1000, note: '' });
  assert.equal(parseInputValue(grace, '99999999999').value, 31536000);
  assert.match(parseInputValue(grace, '99999999999').note, /maximum/);
  assert.equal(parseInputValue(grace, '-4').value, 0);
  assert.equal(parseInputValue(grace, '').value, 604800);
  assert.deepEqual(parseInputValue(grace, '1.5'), { ok: false, error: 'Enter a whole number.' });
  assert.equal(parseInputValue(grace, 'soon').ok, false);

  const read = spec('carddav_read_timeout_seconds');
  assert.equal(parseInputValue(read, '7.5').value, 7.5);
  assert.equal(parseInputValue(read, '0.1').value, 0.5);
});

test('switches and choices store their own values', () => {
  assert.equal(parseInputValue(spec('email_triage_combined'), 'false').value, false);
  assert.equal(parseInputValue(spec('contacts_shared_book_for_users'), 'true').value, true);
  assert.equal(parseInputValue(spec('task_misfire_coalesce'), 'all').value, 'all');
  assert.equal(parseInputValue(spec('task_misfire_coalesce'), 'bogus').value, 'latest');
  assert.equal(toInputValue(spec('email_triage_combined'), true), 'true');
  assert.equal(toInputValue(spec('task_misfire_coalesce'), 'other'), 'latest');
});

test('long times read in friendly units and 0 says what it means', () => {
  assert.equal(formatDuration(604800), '1 week');
  assert.equal(formatDuration(5400), '1 hour 30 minutes');
  assert.equal(formatDuration(31536000), '1 year');
  assert.equal(formatDuration(36500 * 86400), '100 years');
  assert.equal(formatDuration(400 * 86400), 'about 1.1 years');
  assert.equal(describeValue(spec('task_misfire_grace_seconds'), '604800'), '= 1 week');
  assert.equal(describeValue(spec('task_misfire_grace_seconds'), '0'), 'No limit');
  assert.equal(describeValue(spec('reminder_catchup_minutes'), '10080'), '= 1 week');
  assert.equal(describeValue(spec('reminder_catchup_minutes'), '60'), '');
  assert.equal(describeValue(spec('task_retry_max_seconds'), '3600'), '= 1 hour');
  assert.equal(describeValue(spec('reminder_scan_interval_seconds'), '60'), '');
  assert.equal(describeValue(spec('task_run_retention_days'), '365'), '= 1 year');
  assert.equal(describeValue(spec('task_run_retention_days'), '90'), '');
  assert.equal(describeValue(spec('note_versions_max_chars'), '10000000'), '= 10,000,000');
  assert.equal(groupDigits(1234567.5), '1,234,567.5');
  assert.equal(describeRange(spec('reminder_catchup_minutes')), '0 to 10,080 minutes, default 60.');
  assert.equal(describeRange(spec('email_triage_combined')), 'Default on.');
});

test('each row group has an admin-only registry section that only admins can find', () => {
  const groupSection = {
    'email-ai-admin': ['email', 'email-ai'],
    'email-processing': ['email', 'email-processing'],
    'reminder-service': ['reminders', 'reminder-service'],
    'contacts-limits': ['integrations', 'contacts-limits'],
    'calendar-limits': ['integrations', 'calendar-limits'],
    'webhook-delivery': ['integrations', 'webhook-delivery'],
    'tls-compatibility': ['integrations', 'tls-compatibility'],
    'scheduled-tasks': ['tools', 'scheduled-tasks'],
    'deep-research': ['search', 'deep-research'],
    'notes-documents': ['system', 'notes-documents'],
    'worker-processes': ['system', 'worker-processes'],
  };
  assert.deepEqual(Object.keys(SERVER_SETTING_GROUPS).sort(), Object.keys(groupSection).sort());
  for (const [group, [panel, section]] of Object.entries(groupSection)) {
    const entry = getSettingsSection(panel, section);
    assert.ok(entry, group);
    if (!['email-ai-admin', 'deep-research'].includes(group)) assert.equal(entry.adminOnly, true, group);
    for (const f of SERVER_SETTING_GROUPS[group]) {
      assert.ok(entry.keywords.includes(f.key), `${f.key} missing from ${panel}/${section} search keywords`);
    }
  }
  const hit = (query, options) => searchSettings(query, options)
    .some(r => r.section && r.section.id === 'reminder-service');
  assert.equal(hit('missed reminders', { isAdmin: true }), true);
  assert.equal(hit('missed reminders', { isAdmin: false }), false);
  assert.equal(searchSettings('task_misfire_grace_seconds', { isAdmin: true })[0].section.id, 'scheduled-tasks');
});
