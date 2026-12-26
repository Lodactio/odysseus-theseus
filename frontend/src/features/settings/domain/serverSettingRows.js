// Server-wide settings that had no Settings row: what each row shows, and how
// a typed value becomes the value the server stores.
//
// Each spec mirrors the server's validation in POST /api/auth/settings
// (routes/auth_routes.py): `min`/`max` are its clamp range, `default` is the
// value in src/settings.py DEFAULT_SETTINGS. Labels and help text follow
// docs/theseus/CONFIGURATION.md. The server still clamps and authorizes every
// write; these bounds only let the row say what will be stored.
//
// Pure: no DOM, no fetch, no clock.

/** Units whose values are lengths of time, as seconds per unit. */
const TIME_UNITS = Object.freeze({ seconds: 1, minutes: 60, days: 86400 });

const UNIT_LABELS = Object.freeze({
  seconds: ['second', 'seconds'],
  minutes: ['minute', 'minutes'],
  days: ['day', 'days'],
  tokens: ['token', 'tokens'],
  characters: ['character', 'characters'],
  megabytes: ['MB', 'MB'],
});

function field(spec) {
  return Object.freeze({ kind: 'int', unit: '', zeroMeans: '', ...spec });
}

function choices(list) {
  return Object.freeze(list.map(item => Object.freeze({ ...item })));
}

const BOOL_CHOICES = choices([
  { value: 'true', label: 'On' },
  { value: 'false', label: 'Off' },
]);

/**
 * Rows per card. The key is the `data-server-setting-rows` value of the
 * container the rows are rendered into.
 */
export const SERVER_SETTING_GROUPS = Object.freeze({
  'tls-compatibility': Object.freeze([
    field({
      key: 'tls_legacy_certificate_servers', label: 'Servers with older certificates', kind: 'list', default: Object.freeze([]),
      placeholder: 'mail.home.lan:993, mail.home.lan:465',
      help: 'Only for your own servers whose certificate is refused for lacking modern fields, typically one signed by a hand-made private CA. Enter host:port, separated by commas. Signature, trusted CA, expiry and host name are still checked. Mail needs one entry for each port it uses.',
    }),
  ]),
  'email-ai-admin': Object.freeze([
    field({
      key: 'email_reply_max_tokens', label: 'Reply output tokens', unit: 'tokens',
      min: 256, max: 1000000, default: 6144,
      help: 'Most tokens an AI reply draft may use: manual, automatic and agent drafts. Fast replies get a quarter of it. Lowered to the model\'s reported maximum output.',
    }),
    field({
      key: 'email_style_max_tokens', label: 'Writing style output tokens', unit: 'tokens',
      min: 64, max: 1000000, default: 2048,
      help: 'Most tokens the description of your writing style may use when it is extracted from sent mail. Lowered to the model\'s reported maximum output.',
    }),
  ]),
  'email-processing': Object.freeze([
    field({
      key: 'agent_email_confirm', label: 'Approve mail the agent sends', kind: 'bool', default: true,
      help: 'Mail that the agent writes, and results that scheduled tasks send by mail, wait in the Scheduled folder until you approve them, instead of going out at once. The agent cannot approve them or turn this off.',
    }),
    field({
      key: 'email_triage_combined', label: 'Combined triage call', kind: 'bool', default: true,
      help: 'Background mail scans ask the model for tags, spam and calendar events in one call per message instead of one call each. Anything the combined answer leaves out falls back to its own call.',
    }),
    field({
      key: 'email_classification_max_tokens', label: 'Tags and spam output tokens', unit: 'tokens',
      min: 64, max: 1000000, default: 512,
      help: 'Answer budget for tagging one message and checking it for spam. The combined triage call uses this or the calendar budget, whichever is larger.',
    }),
    field({
      key: 'email_calendar_max_tokens', label: 'Calendar events output tokens', unit: 'tokens',
      min: 64, max: 1000000, default: 16384,
      help: 'Answer budget for finding calendar events in one message.',
    }),
    field({
      key: 'email_urgency_max_tokens', label: 'Urgency check output tokens', unit: 'tokens',
      min: 64, max: 1000000, default: 220,
      help: 'Answer budget for judging how urgent one message is.',
    }),
    field({
      key: 'email_signature_max_tokens', label: 'Signature output tokens', unit: 'tokens',
      min: 64, max: 1000000, default: 600,
      help: 'Answer budget for learning one sender\'s signature.',
    }),
    field({
      key: 'mail_worker_threads', label: 'Mail requests at the same time',
      min: 1, max: 256, default: 16,
      help: 'How many requests to mail servers, from the app and the agent, may wait at the same time. Further ones queue. Raise it if several slow mailboxes hold up the others.',
    }),
    field({
      key: 'email_connections_per_account', label: 'Connections per mail account',
      min: 1, max: 50, default: 4,
      help: 'How many requests one mail account may have running at once, each with its own connection. Further ones wait without holding up other accounts. Gmail allows 15 connections per account, shared with your phone and other mail apps.',
    }),
    field({
      key: 'email_list_cache_seconds', label: 'Reuse a mail list for', unit: 'seconds',
      min: 0, max: 3600, default: 45, zeroMeans: 'Always ask the mail server',
      help: 'How long opening a folder shows the list fetched last instead of asking the mail server again. The refresh button and the agent always ask it. The environment variable EMAIL_LIST_CACHE_TTL_SECONDS, when set, wins.',
    }),
    field({
      key: 'email_thread_max_references', label: 'References read per message',
      min: 1, max: 10000, default: 50,
      help: 'Most References IDs read from one message when grouping mail into conversations. The nearest ancestors are kept. Guards against huge or hostile headers.',
    }),
    field({
      key: 'email_thread_subject_window_days', label: 'Join by subject within', unit: 'days',
      min: 0, max: 3650, default: 0, zeroMeans: 'Off',
      help: 'Join a message with no References or In-Reply-To to a conversation with the same subject (after removing Re: and Fwd:) sent within this many days. Only when one side has such a prefix.',
    }),
  ]),
  'reminder-service': Object.freeze([
    field({
      key: 'reminder_catchup_minutes', label: 'Send missed note reminders up to', unit: 'minutes',
      min: 0, max: 10080, default: 60, zeroMeans: 'Only within 90 seconds',
      help: 'How late the server still sends a note reminder it missed, for example because it was down at the due time. A repeating reminder later than this skips to its next time without being sent.',
    }),
    field({
      key: 'reminder_scan_interval_seconds', label: 'Check for due reminders every', unit: 'seconds',
      min: 10, max: 3600, default: 60,
      help: 'How often the reminder service looks for due note, calendar and email reply reminders. A reminder due between two checks goes out on the earlier one.',
    }),
    field({
      key: 'reminder_receipt_retention_days', label: 'Keep delivery receipts for', unit: 'days',
      min: 1, max: 36500, default: 30,
      help: 'How long a delivered calendar or email reminder is remembered. The receipt is what stops the same reminder going out twice.',
    }),
    field({
      key: 'reminder_claim_timeout_seconds', label: 'Retry an unconfirmed send after', unit: 'seconds',
      min: 30, max: 86400, default: 900,
      help: 'A reminder that started sending but never confirmed (the server stopped mid-send) waits this long before another check may send it.',
    }),
    field({
      key: 'reminder_synthesis_max_tokens', label: 'AI rewrite output tokens', unit: 'tokens',
      min: 16, max: 1000000, default: 200,
      help: 'Output budget of the optional AI rewrite of a reminder. Raise it for reasoning models that spend tokens before they answer.',
    }),
    field({
      key: 'reminder_request_timeout_seconds', label: 'ntfy and webhook timeout', unit: 'seconds',
      min: 1, max: 600, default: 10,
      help: 'How long sending one reminder to ntfy or a webhook may take.',
    }),
  ]),
  'contacts-limits': Object.freeze([
    field({
      key: 'contacts_shared_book_for_users', label: 'Shared address book for users', kind: 'bool', default: false,
      help: 'Let non-admin users see the shared address book in compose autocomplete. Off: they see only addresses they have sent mail to and contacts that belong to them. Admins always see it.',
    }),
    field({
      key: 'contacts_autocomplete_limit', label: 'Autocomplete suggestions',
      min: 1, max: 100, default: 10,
      help: 'Suggestions compose autocomplete shows when the request does not ask for a number.',
    }),
    field({
      key: 'contacts_cache_ttl_seconds', label: 'Reuse a fetched address book for', unit: 'seconds',
      min: 0, max: 86400, default: 60, zeroMeans: 'Fetch every time',
      help: 'How long an address book fetched from CardDAV is served from memory before it is fetched again.',
    }),
    field({
      key: 'contacts_failure_backoff_seconds', label: 'Wait after a failed fetch', unit: 'seconds',
      min: 0, max: 86400, default: 120, zeroMeans: 'Retry at once',
      help: 'After a failed CardDAV fetch, the last known contacts are served this long without trying again.',
    }),
    field({
      key: 'carddav_read_timeout_seconds', label: 'Address book read timeout', kind: 'float', unit: 'seconds',
      min: 0.5, max: 600, default: 5,
      help: 'Read timeout for fetching the address book that backs compose autocomplete.',
    }),
    field({
      key: 'carddav_connect_timeout_seconds', label: 'Address book connect timeout', kind: 'float', unit: 'seconds',
      min: 0.5, max: 600, default: 2,
      help: 'Connect timeout for that fetch.',
    }),
    field({
      key: 'carddav_timeout_seconds', label: 'Contact change timeout', unit: 'seconds',
      min: 1, max: 600, default: 10,
      help: 'Timeout for one CardDAV request that adds, edits or deletes a contact.',
    }),
    field({
      key: 'carddav_discovery_timeout_seconds', label: 'Contact import timeout', unit: 'seconds',
      min: 1, max: 600, default: 15,
      help: 'Timeout for the CardDAV requests made while importing contacts.',
    }),
  ]),
  'calendar-limits': Object.freeze([
    field({
      key: 'caldav_sync_lookback_days', label: 'Sync past events from', unit: 'days',
      min: 0, max: 3650, default: 90,
      help: 'How many days before today a CalDAV sync asks the server for. Events already pulled that are older are kept.',
    }),
    field({
      key: 'caldav_sync_lookahead_days', label: 'Sync future events up to', unit: 'days',
      min: 1, max: 3650, default: 365,
      help: 'How many days after today a CalDAV sync asks the server for.',
    }),
    field({
      key: 'calendar_rrule_expansion_limit', label: 'Occurrences per repeating event',
      min: 1, max: 100000, default: 1000,
      help: 'Most occurrences one repeating event is expanded to in one listed range. Later ones are marked as cut off.',
    }),
    field({
      key: 'caldav_timeout_seconds', label: 'Connection test timeout', unit: 'seconds',
      min: 1, max: 300, default: 8,
      help: 'Timeout of the request that tests a CalDAV connection.',
    }),
    field({
      key: 'calendar_event_parse_timeout_seconds', label: 'Quick-add model timeout', unit: 'seconds',
      min: 1, max: 3600, default: 20,
      help: 'Timeout of the model call that turns quick-add text into an event. Scaled for local models like other quick calls.',
    }),
    field({
      key: 'calendar_event_parse_max_tokens', label: 'Quick-add output tokens', unit: 'tokens',
      min: 64, max: 1000000, default: 512,
      help: 'Answer budget of that call. Lowered to the model\'s reported maximum output; the reasoning reserve is added on top.',
    }),
  ]),
  'webhook-delivery': Object.freeze([
    field({
      key: 'webhook_delivery_timeout_seconds', label: 'Delivery timeout', unit: 'seconds',
      min: 1, max: 300, default: 10,
      help: 'How long one delivery attempt may take.',
    }),
    field({
      key: 'webhook_retry_max_attempts', label: 'Retries after a failure',
      min: 0, max: 10, default: 3, zeroMeans: 'No retries',
      help: 'How many times a failed delivery is tried again. Only server errors (5xx), rate limits (429), timeouts and dropped connections are retried. Test pings are never retried.',
    }),
    field({
      key: 'webhook_retry_base_seconds', label: 'First retry after', unit: 'seconds',
      min: 1, max: 3600, default: 5,
      help: 'Wait before the first retry. Each further retry waits twice as long, give or take 25%. A longer Retry-After from the receiver is honoured.',
    }),
    field({
      key: 'webhook_retry_max_seconds', label: 'Longest retry wait', unit: 'seconds',
      min: 1, max: 86400, default: 300,
      help: 'Longest wait before one retry.',
    }),
    field({
      key: 'webhook_delivery_log_max', label: 'Deliveries kept in each log',
      min: 0, max: 1000, default: 20, zeroMeans: 'Keep none',
      help: 'How many delivery attempts each hook keeps in its log, newest first.',
    }),
  ]),
  'scheduled-tasks': Object.freeze([
    field({
      key: 'task_misfire_grace_seconds', label: 'Run a missed slot up to', unit: 'seconds',
      min: 0, max: 31536000, default: 604800, zeroMeans: 'No limit',
      help: 'How late a scheduled run may still start, for example after the server was down or asleep. A later slot is recorded as missed and the task moves on to its next time.',
    }),
    field({
      key: 'task_misfire_coalesce', label: 'Several missed slots', kind: 'choice', default: 'latest',
      choices: choices([
        { value: 'latest', label: 'Run once to catch up' },
        { value: 'all', label: 'Run each slot still in time' },
      ]),
      help: 'What to do when several runs of a repeating task were missed. Each slot: oldest first, one after another; older slots are recorded as missed.',
    }),
    field({
      key: 'pause_background_while_active', label: 'Pause while you use Theseus', kind: 'bool', default: false,
      help: 'Stop background tasks when someone opens or uses Theseus and push them back. Off: they keep running, and only a chat that needs the same local model goes first. The BACKGROUND_TASK_FOREGROUND_GATE environment variable overrides this.',
    }),
    field({
      key: 'task_defer_minutes', label: 'Push back paused tasks', unit: 'minutes',
      min: 1, max: 1440, default: 15,
      help: 'How far a task is pushed back when it is paused because you are using Theseus, or when its queued run is cancelled.',
    }),
    field({
      key: 'background_model_restarts_max', label: 'Interruptions by chats',
      min: 0, max: 1000, default: 3, zeroMeans: 'Never interrupt',
      help: 'How often chats may interrupt one background request to a local model. The request is made again each time, which uses its tokens again. After this many it may finish, and a chat waits for it.',
    }),
    field({
      key: 'background_model_idle_seconds', label: 'Wait after a chat', kind: 'float', unit: 'seconds',
      min: 0, max: 3600, default: 1.5,
      help: 'How long a local model must be free of chats before a background request starts. A longer time keeps background work from slipping in between the steps of one agent reply.',
    }),
    field({
      key: 'scheduled_research_max_rounds', label: 'Scheduled research rounds',
      min: 1, max: 20, default: 8,
      help: 'Most research rounds a scheduled Deep Research task runs. Its time limit is still the Deep Research run timeout.',
    }),
    field({
      key: 'task_retry_max_attempts', label: 'Retries after a failed run',
      min: 0, max: 10, default: 0, zeroMeans: 'Off',
      help: 'How many times a failed scheduled LLM or research run is tried again, for timeouts, lost connections, server errors and rate limits only. Off by default: a task may already have used tools (for example sent an email) before the error, and a retry would do that again.',
    }),
    field({
      key: 'task_retry_base_seconds', label: 'First retry after', unit: 'seconds',
      min: 1, max: 86400, default: 60,
      help: 'Wait before the first retry. Each further retry waits twice as long, give or take 25%. A retry that would reach the next scheduled time is not made.',
    }),
    field({
      key: 'task_retry_max_seconds', label: 'Longest retry wait', unit: 'seconds',
      min: 1, max: 86400, default: 3600,
      help: 'Longest wait before one retry.',
    }),
    field({
      key: 'task_run_retention_days', label: 'Keep run history for', unit: 'days',
      min: 0, max: 36500, default: 90, zeroMeans: 'Forever',
      help: 'Finished runs older than this are deleted, checked once an hour. Each task\'s latest run and queued or running runs are always kept.',
    }),
  ]),
  'deep-research': Object.freeze([
    field({
      key: 'job_recovery_attempts', label: 'Resume attempts',
      min: 0, max: 100, default: 5, zeroMeans: 'Off',
      help: 'After a restart: how many times in a row interrupted research is tried again without finishing another round. If its model does not answer, the waits between tries grow from 30 seconds to 10 minutes. After the last try it ends with what it had found.',
    }),
    field({
      key: 'job_claim_seconds', label: 'Notice a crash after', unit: 'seconds',
      min: 10, max: 3600, default: 60,
      help: 'Research whose app has not reported for this long is resumed. After a normal restart it resumes at once.',
    }),
    field({
      key: 'job_claim_renew_seconds', label: 'Report every', unit: 'seconds',
      min: 1, max: 1800, default: 15,
      help: 'How often running research reports that it is alive. At most a third of the time above is used.',
    }),
    field({
      key: 'job_history_retention_days', label: 'Keep records for', unit: 'days',
      min: 0, max: 36500, default: 90, zeroMeans: 'Forever',
      help: 'Progress and token counts of finished research. Reports are kept until you delete them.',
    }),
  ]),
  'worker-processes': Object.freeze([
    field({
      key: 'local_image_tool_timeout_seconds', label: 'Time limit for a local image tool', unit: 'seconds',
      min: 0, max: 86400, default: 600, zeroMeans: 'No limit',
      help: 'An image tool that runs on this computer in a separate process is stopped after this long. Used by Sharpen so far. Waiting for its turn does not count.',
    }),
    field({
      key: 'compute_worker_processes', label: 'Pieces of work at the same time',
      min: 1, max: 64, default: 1,
      help: 'How many separate processes may do heavy work at once. More finish sooner on a computer with free processor cores, and use more memory.',
    }),
    field({
      key: 'compute_queue_max', label: 'Pieces of work that may wait',
      min: 0, max: 10000, default: 16, zeroMeans: 'None',
      help: 'When this many are waiting, a new one is refused at once with a message instead of waiting too.',
    }),
    field({
      key: 'compute_queue_max_mb', label: 'Size of waiting work', unit: 'megabytes',
      min: 0, max: 1048576, default: 1024, zeroMeans: 'No limit',
      help: 'Most disk space all accepted work may reserve together, counting results until they are sent. Anything more is refused before its content is read.',
    }),
    field({
      key: 'compute_input_max_mb', label: 'Largest single upload', unit: 'megabytes',
      min: 1, max: 1048576, default: 512,
      help: 'A picture larger than this is refused. It is sent as text, which is about a third larger than the picture file. The limit above also applies to a single upload.',
    }),
    field({
      key: 'compute_output_max_mb', label: 'Largest result', unit: 'megabytes',
      min: 1, max: 1048576, default: 1024,
      help: 'Work whose result would be larger than this is stopped with a message.',
    }),
    field({
      key: 'compute_transfer_stall_seconds', label: 'Give up a stalled transfer after', unit: 'seconds',
      min: 1, max: 3600, default: 60,
      help: 'When a browser sends or reads nothing for this long, its place is given to other work.',
    }),
    field({
      key: 'compute_worker_idle_seconds', label: 'Keep an idle process for', unit: 'seconds',
      min: 0, max: 86400, default: 60, zeroMeans: 'End it after each piece of work',
      help: 'A process without work ends after this long and gives its memory back. The next piece of work then waits for a new one to start.',
    }),
    field({
      key: 'worker_start_timeout_seconds', label: 'Time a process may take to start', unit: 'seconds',
      min: 1, max: 3600, default: 60,
      help: 'A process that is not ready after this long is ended, and the work fails with a message.',
    }),
    field({
      key: 'worker_stop_grace_seconds', label: 'Time a process may take to stop', unit: 'seconds',
      min: 0, max: 600, default: 5, zeroMeans: 'End it at once',
      help: 'A process that was asked to stop, by you, by a time limit or by a restart, is ended by force after this long.',
    }),
  ]),
  'notes-documents': Object.freeze([
    field({
      key: 'note_versions_max', label: 'Versions kept per note',
      min: 1, max: 10000, default: 50,
      help: 'Most earlier versions one note keeps. The oldest go first. The newest version and each collaborator\'s latest save are always kept.',
    }),
    field({
      key: 'note_versions_max_chars', label: 'Version text kept per note', unit: 'characters',
      min: 1, max: 1000000000, default: 10000000,
      help: 'Most characters of stored versions one note keeps. The oldest go first.',
    }),
    field({
      key: 'note_version_max_age_days', label: 'Drop versions older than', unit: 'days',
      min: 0, max: 36500, default: 0, zeroMeans: 'Keep however old',
      help: 'Versions older than this are dropped the next time the note keeps a new version.',
    }),
    field({
      key: 'note_completion_history_max', label: 'Completed rounds kept',
      min: 0, max: 100000, default: 100, zeroMeans: 'Keep every round',
      help: 'Finished rounds a repeat-from-completion note keeps in its completion history. The oldest go first.',
    }),
    field({
      key: 'note_trash_retention_days', label: 'Keep deleted notes for', unit: 'days',
      min: 0, max: 36500, default: 30, zeroMeans: 'Delete at once',
      help: 'Days a deleted note stays in the Trash, with its versions and shares, before it is removed for good. Checked at startup and every hour.',
    }),
    field({
      key: 'paste_to_document_chars', label: 'Attach pasted text longer than', unit: 'characters',
      min: 0, max: 100000000, default: 5000, zeroMeans: 'Off',
      help: 'Longer text pasted into the chat box is attached as a text document instead of filling the message. The model still gets all of it. Click the document to put the text back in the message.',
    }),
    field({
      key: 'document_conversion_timeout_seconds', label: 'Document conversion timeout', unit: 'seconds',
      min: 5, max: 3600, default: 120,
      help: 'How long LibreOffice may take to convert a document\'s original upload (DOCX to PDF, PDF to DOCX). Slow hosts and large files may need more.',
    }),
  ]),
});

/** Every spec, in group order. */
export function allServerSettingFields() {
  return Object.values(SERVER_SETTING_GROUPS).flat();
}

export function choicesFor(spec) {
  if (spec.kind === 'bool') return BOOL_CHOICES;
  if (spec.kind === 'choice') return spec.choices;
  return null;
}

/** Group digits with thin commas: 10000000 -> "10,000,000". */
export function groupDigits(value) {
  const text = String(value);
  const [whole, fraction] = text.split('.');
  const sign = whole.startsWith('-') ? '-' : '';
  const digits = sign ? whole.slice(1) : whole;
  const grouped = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  return sign + grouped + (fraction != null ? '.' + fraction : '');
}

export function unitLabel(spec, value) {
  const labels = UNIT_LABELS[spec.unit];
  if (!labels) return spec.unit || '';
  return Number(value) === 1 ? labels[0] : labels[1];
}

const DURATION_STEPS = [
  ['year', 365 * 86400],
  ['week', 7 * 86400],
  ['day', 86400],
  ['hour', 3600],
  ['minute', 60],
  ['second', 1],
];

/**
 * A length of time in words, at most two parts: 5400 -> "1 hour 30 minutes".
 * Years are approximate (365 days), so a value that is not a whole number of
 * years is prefixed with "about".
 */
export function formatDuration(totalSeconds) {
  let rest = Math.round(Number(totalSeconds));
  if (!Number.isFinite(rest) || rest <= 0) return '';
  if (rest >= 365 * 86400) {
    const years = rest / (365 * 86400);
    const rounded = Math.round(years * 10) / 10;
    const exact = rest % (365 * 86400) === 0;
    return (exact ? '' : 'about ') + rounded + (rounded === 1 ? ' year' : ' years');
  }
  const parts = [];
  for (const [name, size] of DURATION_STEPS) {
    if (parts.length === 2) break;
    if (rest >= size) {
      const count = Math.floor(rest / size);
      rest -= count * size;
      parts.push(count + ' ' + name + (count === 1 ? '' : 's'));
    } else if (parts.length) {
      // Stop at the first empty unit so "1 week 3 hours" never appears.
      break;
    }
  }
  return parts.join(' ');
}

/**
 * The short note beside an input: what 0 means, or the value in friendlier
 * units when that reads better than the raw number ("604800 seconds" ->
 * "1 week"). Empty when the number already says it.
 */
export function describeValue(spec, value) {
  if (value === '' || value == null) return '';
  const n = Number(value);
  if (!Number.isFinite(n)) return '';
  if (n === 0 && spec.zeroMeans) return spec.zeroMeans;
  const perUnit = TIME_UNITS[spec.unit];
  if (perUnit) {
    const seconds = n * perUnit;
    // Only when the friendly form uses a larger unit than the field does.
    if (seconds < perUnit * 2 || (spec.unit === 'seconds' && seconds < 120)
      || (spec.unit === 'minutes' && seconds < 7200)
      // Days read fine until they reach a year ("90 days" beats "12 weeks 6 days").
      || (spec.unit === 'days' && seconds < 365 * 86400)) {
      return '';
    }
    const words = formatDuration(seconds);
    return words ? '= ' + words : '';
  }
  if (Math.abs(n) >= 10000) return '= ' + groupDigits(n);
  return '';
}

/** "1 to 10080 minutes, default 60". */
export function describeRange(spec) {
  if (spec.kind === 'list') return 'Default: none.';
  if (spec.kind === 'bool') return 'Default ' + (spec.default ? 'on' : 'off') + '.';
  if (spec.kind === 'choice') {
    const option = spec.choices.find(item => item.value === spec.default);
    return 'Default: ' + (option ? option.label : spec.default) + '.';
  }
  const unit = spec.unit ? ' ' + unitLabel(spec, spec.max) : '';
  return groupDigits(spec.min) + ' to ' + groupDigits(spec.max) + unit
    + ', default ' + groupDigits(spec.default) + '.';
}

/** What the input shows for a stored value. */
export function toInputValue(spec, stored) {
  if (stored == null) return '';
  if (spec.kind === 'list') return Array.isArray(stored) ? stored.join(', ') : '';
  if (spec.kind === 'bool') return stored === true || stored === 'true' ? 'true' : 'false';
  if (spec.kind === 'choice') {
    return spec.choices.some(item => item.value === stored) ? stored : spec.default;
  }
  return String(stored);
}

/**
 * Turn what was typed or picked into the value to store.
 *
 * Returns `{ ok: true, value, note }` where `note` says when the value was
 * changed to fit (blank means the default; out of range is clamped as the
 * server would), or `{ ok: false, error }` for text that is not a number.
 */
export function parseInputValue(spec, raw) {
  const text = String(raw == null ? '' : raw).trim();
  if (spec.kind === 'bool') {
    if (text === 'true' || text === 'false') return { ok: true, value: text === 'true', note: '' };
    return { ok: true, value: !!spec.default, note: 'Set to the default.' };
  }
  if (spec.kind === 'choice') {
    if (spec.choices.some(item => item.value === text)) return { ok: true, value: text, note: '' };
    return { ok: true, value: spec.default, note: 'Set to the default.' };
  }
  if (spec.kind === 'list') {
    // The server checks each entry and refuses the whole list if one is wrong.
    return { ok: true, value: text.split(/[,\s]+/).filter(Boolean), note: '' };
  }
  if (!text) return { ok: true, value: spec.default, note: 'Blank: set to the default, ' + groupDigits(spec.default) + '.' };
  const normalized = text.replace(/[,_\s]/g, '');
  const pattern = spec.kind === 'float' ? /^-?(\d+\.?\d*|\.\d+)$/ : /^-?\d+$/;
  if (!pattern.test(normalized)) {
    return {
      ok: false,
      error: spec.kind === 'float' ? 'Enter a number.' : 'Enter a whole number.',
    };
  }
  const n = Number(normalized);
  if (n < spec.min) return { ok: true, value: spec.min, note: 'Raised to the minimum, ' + groupDigits(spec.min) + '.' };
  if (n > spec.max) return { ok: true, value: spec.max, note: 'Lowered to the maximum, ' + groupDigits(spec.max) + '.' };
  return { ok: true, value: n, note: '' };
}
