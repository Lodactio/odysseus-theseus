// Agent settings panel.
// Extracted verbatim from static/js/settings.js. Behaviour is unchanged: the
// functions moved, their bodies did not. settings.js imports them and calls
// them from the same places, so load order and init sequence are untouched.

import { byId as el } from './dom.js';
import { postSettings as _postSettings } from './api.js';

export async function initAgentSettings() {
  initTimeoutSettings();
  var toolsInput = el('set-agentMaxTools');
  var roundsInput = el('set-agentMaxRounds');
  var supInput = el('set-agentSupervisorLadder');
  var approvalModeInput = el('set-toolApprovalMode');
  var confirmEveryCallInput = el('set-toolConfirmEveryCall');
  var nudgesInput = el('set-agentArtifactNudges');
  var maxOutputInput = el('set-defaultMaxOutputTokens');
  var reserveInput = el('set-reasoningTokenReserve');
  var toolOutputInput = el('set-toolOutputMaxChars');
  var unknownCtxInput = el('set-unknownContextWindow');
  // Slider in powers of two (2^11 = 2,048 to 2^21 = 2,097,152 tokens); the
  // number box beside it holds the exact value.
  var unknownCtxRange = el('set-unknownContextWindowRange');
  function syncUnknownCtxRange() {
    if (!unknownCtxRange || !unknownCtxInput) return;
    var n = parseInt(unknownCtxInput.value || unknownCtxInput.placeholder, 10);
    if (!(n > 0)) return;
    unknownCtxRange.value = String(Math.round(Math.log2(n)));
  }
  var msg = el('set-agentMsg');
  if (!toolsInput) return;

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    if (settings.agent_max_tool_calls) toolsInput.value = settings.agent_max_tool_calls;
    if (roundsInput && settings.agent_max_rounds) roundsInput.value = settings.agent_max_rounds;
    if (nudgesInput && settings.agent_artifact_completion_nudges != null) nudgesInput.value = settings.agent_artifact_completion_nudges;
    if (maxOutputInput && settings.default_max_output_tokens != null) maxOutputInput.value = settings.default_max_output_tokens;
    if (reserveInput && settings.reasoning_token_reserve != null) reserveInput.value = settings.reasoning_token_reserve;
    // 0 (scale with the model) shows as the placeholder.
    if (toolOutputInput && settings.tool_output_max_chars) toolOutputInput.value = settings.tool_output_max_chars;
    if (unknownCtxInput && settings.unknown_context_window) unknownCtxInput.value = settings.unknown_context_window;
    syncUnknownCtxRange();
    if (supInput) supInput.checked = !!settings.agent_supervisor_ladder;
    if (approvalModeInput) {
      approvalModeInput.value =
        settings.tool_approval_mode === 'off' ? 'off' : 'ask';
    }
    if (confirmEveryCallInput && Array.isArray(settings.tool_confirm_every_call)) {
      confirmEveryCallInput.value = settings.tool_confirm_every_call.join(', ');
    }
    var approvalEnvNote = el('set-toolApprovalEnvNote');
    if (approvalEnvNote) {
      if (settings.tool_approval_gate_env_disabled) {
        approvalEnvNote.textContent =
          'Forced by deployment: ODYSSEUS_TOOL_APPROVAL_GATE is set to a falsy value on this server, so the approval gate is off for every run regardless of this setting. Tools of external servers that you set to ask still ask.';
        approvalEnvNote.style.display = 'block';
      } else {
        approvalEnvNote.textContent = '';
        approvalEnvNote.style.display = 'none';
      }
    }
  } catch (e) {}

  // Clamp + coerce a raw input to an int in [lo, hi]; falls back to `dflt`
  // when blank/non-numeric. Mirrors the server-side validation.
  function clampInt(raw, lo, hi, dflt) {
    var n = parseInt(raw, 10);
    if (isNaN(n)) return dflt;
    return Math.max(lo, Math.min(n, hi));
  }

  async function save() {
    var tools = clampInt(toolsInput.value, 0, 1000, 0);
    var rounds = roundsInput ? clampInt(roundsInput.value, 1, 200, 20) : null;
    toolsInput.value = tools;                       // reflect the clamped value
    if (roundsInput) roundsInput.value = rounds;
    var payload = { agent_max_tool_calls: tools };
    if (rounds != null) payload.agent_max_rounds = rounds;
    if (nudgesInput) {
      var nudges = clampInt(nudgesInput.value, 0, Number.MAX_SAFE_INTEGER, 3);
      nudgesInput.value = nudges;
      payload.agent_artifact_completion_nudges = nudges;
    }
    if (maxOutputInput) {
      var maxOut = clampInt(maxOutputInput.value, 1, Number.MAX_SAFE_INTEGER, 32768);
      maxOutputInput.value = maxOut;
      payload.default_max_output_tokens = maxOut;
    }
    if (reserveInput) {
      var reserve = clampInt(reserveInput.value, 0, Number.MAX_SAFE_INTEGER, 8192);
      reserveInput.value = reserve;
      payload.reasoning_token_reserve = reserve;
    }
    if (toolOutputInput) {
      // 0 scales with the model; the server raises small explicit values to 1000.
      var outChars = clampInt(toolOutputInput.value, 0, Number.MAX_SAFE_INTEGER, 0);
      toolOutputInput.value = outChars;
      payload.tool_output_max_chars = outChars;
    }
    if (unknownCtxInput && unknownCtxInput.value.trim()) {
      // Blank keeps the saved value; below 1024 is raised to 1024.
      var unknownCtx = clampInt(unknownCtxInput.value, 1024, Number.MAX_SAFE_INTEGER, 32768);
      unknownCtxInput.value = unknownCtx;
      syncUnknownCtxRange();
      payload.unknown_context_window = unknownCtx;
    }
    if (supInput) payload.agent_supervisor_ladder = !!supInput.checked;
    if (approvalModeInput) {
      payload.tool_approval_mode =
        approvalModeInput.value === 'off' ? 'off' : 'ask';
    }
    if (confirmEveryCallInput) {
      payload.tool_confirm_every_call = confirmEveryCallInput.value
        .split(/[,\n]/).map(function (t) { return t.trim(); }).filter(Boolean);
    }
    try {
      await _postSettings(payload);
      msg.textContent = (tools > 0 ? 'Limit: ' + tools + ' tool calls' : 'Unlimited tool calls') +
        (rounds != null ? ' · ' + rounds + ' steps/message' : '') +
        (supInput && supInput.checked ? ' · supervisor on' : '');
      msg.style.color = 'var(--fg)';
    } catch (e) { msg.textContent = e.status === 403 ? 'Admin access is required to change these settings.' : 'Failed to save'; msg.style.color = 'var(--red)'; }
  }

  toolsInput.addEventListener('change', save);
  if (roundsInput) roundsInput.addEventListener('change', save);
  if (supInput) supInput.addEventListener('change', save);
  if (approvalModeInput) approvalModeInput.addEventListener('change', save);
  if (confirmEveryCallInput) confirmEveryCallInput.addEventListener('change', save);
  if (nudgesInput) nudgesInput.addEventListener('change', save);
  if (maxOutputInput) maxOutputInput.addEventListener('change', save);
  if (reserveInput) reserveInput.addEventListener('change', save);
  if (toolOutputInput) toolOutputInput.addEventListener('change', save);
  if (unknownCtxInput) unknownCtxInput.addEventListener('change', save);
  if (unknownCtxRange && unknownCtxInput) {
    unknownCtxRange.addEventListener('input', function () {
      unknownCtxInput.value = String(Math.pow(2, parseInt(unknownCtxRange.value, 10) || 15));
    });
    unknownCtxRange.addEventListener('change', save);
  }
  var cur = parseInt(toolsInput.value, 10) || 0;
  var curR = roundsInput ? (parseInt(roundsInput.value, 10) || 20) : null;
  msg.textContent = (cur > 0 ? 'Limit: ' + cur + ' tool calls' : 'Unlimited tool calls') +
    (curR != null ? ' · ' + curR + ' steps/message' : '') +
    (supInput && supInput.checked ? ' · supervisor on' : '');

}

// Timeouts card (Agent Tools panel). Each field saves on change; a blank or
// non-numeric value falls back to the default. Ranges mirror the server-side
// validation in routes/auth_routes.py.
var TIMEOUT_FIELDS = [
  { id: 'set-requestTimeout', key: 'request_timeout_seconds', lo: 10, hi: 86400, dflt: 45 },
  { id: 'set-firstTokenTimeout', key: 'first_token_timeout_seconds', lo: 0, hi: 86400, dflt: 60 },
  { id: 'set-streamTimeout', key: 'agent_stream_timeout_seconds', lo: 5, hi: 86400, dflt: 300 },
  { id: 'set-quickLlmTimeout', key: 'quick_llm_timeout_seconds', lo: 5, hi: 86400, dflt: 30 },
  { id: 'set-backgroundLlmTimeout', key: 'background_llm_timeout_seconds', lo: 5, hi: 86400, dflt: 180 },
  { id: 'set-providerWaitThreads', key: 'provider_wait_threads', lo: 1, hi: 1000, dflt: 40 },
  { id: 'set-localLlmMultiplier', key: 'local_llm_timeout_multiplier', lo: 1, hi: 10, dflt: 2, decimal: true },
  { id: 'set-agentCommandTimeout', key: 'agent_command_timeout_seconds', lo: 5, hi: 86400, dflt: 120 },
  { id: 'set-mcpCallTimeout', key: 'mcp_call_timeout_seconds', lo: 0, hi: 86400, dflt: 1800 },
  { id: 'set-llmRetryAttempts', key: 'llm_retry_max_attempts', lo: 1, hi: 10, dflt: 3 },
  { id: 'set-llmRetryBase', key: 'llm_retry_base_delay_seconds', lo: 0, hi: 600, dflt: 2, decimal: true },
  { id: 'set-llmRetryMax', key: 'llm_retry_max_delay_seconds', lo: 0, hi: 600, dflt: 30, decimal: true },
  { id: 'set-llmRateLimitDelay', key: 'llm_rate_limit_retry_delay_seconds', lo: 0, hi: 600, dflt: 15, decimal: true },
  { id: 'set-utilityHealthWindow', key: 'utility_health_window', lo: 1, hi: 100, dflt: 10 },
  { id: 'set-utilityHealthWarn', key: 'utility_health_warn_failures', lo: 1, hi: 100, dflt: 3 },
  { id: 'set-utilityHealthIsolate', key: 'utility_health_isolate_failures', lo: 1, hi: 100, dflt: 5 },
  { id: 'set-utilityHealthRetry', key: 'utility_health_retry_seconds', lo: 1, hi: 86400, dflt: 60 },
  { id: 'set-agentRunBufferMax', key: 'agent_run_event_buffer_max', lo: 0, hi: 10000000, dflt: 200000 },
  { id: 'set-toolOutputStoreMb', key: 'tool_output_store_max_mb', lo: 0, hi: 8192, dflt: 256 },
  { id: 'set-toolOutputStoreTtl', key: 'tool_output_store_ttl_minutes', lo: 5, hi: 10080, dflt: 1440 },
  { id: 'set-contextRecordEnabled', key: 'context_record_enabled', kind: 'bool', dflt: true },
  { id: 'set-contextRecordText', key: 'context_record_full_text', kind: 'bool', dflt: false },
  { id: 'set-contextRecordDays', key: 'context_record_days', lo: 1, hi: 3650, dflt: 30 },
  { id: 'set-contextRecordTraceDays', key: 'context_record_trace_days', lo: 1, hi: 3650, dflt: 7 },
  { id: 'set-contextRecordMb', key: 'context_record_max_mb', lo: 1, hi: 102400, dflt: 256 },
  { id: 'set-webhookQueueMax', key: 'task_webhook_queue_max', lo: 0, hi: 100, dflt: 10 },
  { id: 'set-webhookDebounce', key: 'task_webhook_debounce_seconds', lo: 0, hi: 3600, dflt: 30 },
  { id: 'set-failoverInvalid', key: 'failover_on_invalid_request', kind: 'bool', dflt: false },
  { id: 'set-logPromptParts', key: 'log_prompt_part_sizes', kind: 'bool', dflt: false },
  { id: 'set-volatilePlacement', key: 'volatile_context_placement', kind: 'choice',
    choices: ['before_history', 'before_latest_user'], dflt: 'before_history' },
  { id: 'set-webhookPayloadMax', key: 'task_webhook_payload_max_chars', lo: 0, hi: 1048576, dflt: 16000 },
  { id: 'set-precheckTimeout', key: 'task_precheck_timeout_seconds', lo: 1, hi: 3600, dflt: 60 },
  { id: 'set-handoffFraction', key: 'handoff_window_fraction', lo: 0.05, hi: 0.9, dflt: 0.3, decimal: true },
  { id: 'set-handoffMax', key: 'handoff_max_tokens', lo: 1000, hi: 1000000, dflt: 100000 },
  { id: 'set-handoffReserve', key: 'handoff_reserve_fraction', lo: 0, hi: 0.9, dflt: 0.35, decimal: true },
  { id: 'set-modelLimitOverrides', key: 'model_limit_overrides', kind: 'json', dflt: {} },
  { id: 'set-contextUnlocked', key: 'context_window_unlocked', kind: 'bool', dflt: false },
  { id: 'set-savepointsEnabled', key: 'workspace_savepoints_enabled', kind: 'bool', dflt: false },
  { id: 'set-savepointFileMb', key: 'savepoint_max_file_mb', lo: 0.01, hi: 2048, dflt: 5, decimal: true },
  { id: 'set-savepointTotalMb', key: 'savepoint_max_total_mb', lo: 1, hi: 102400, dflt: 200, decimal: true },
  { id: 'set-savepointKeep', key: 'savepoint_keep_per_session', lo: 1, hi: 10000, dflt: 50 },
  { id: 'set-savepointGitTimeout', key: 'savepoint_git_timeout_seconds', lo: 1, hi: 3600, dflt: 30 },
  { id: 'set-dbBackupsKeep', key: 'db_migration_backups_keep', lo: 0, hi: 100, dflt: 3 },
];

export async function initTimeoutSettings() {
  var msg = el('set-timeoutsMsg');
  var firstRuntime = TIMEOUT_FIELDS.findIndex(function (f) { return f.id === 'set-agentRunBufferMax'; });
  var fields = TIMEOUT_FIELDS.map(function (f, i) {
    return Object.assign({ input: el(f.id), top: firstRuntime < 0 || i < firstRuntime }, f);
  })
    .filter(function (f) { return !!f.input; });
  if (!fields.length) return;

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    fields.forEach(function (f) {
      if (settings[f.key] == null) return;
      if (f.kind === 'bool') f.input.value = settings[f.key] ? 'true' : 'false';
      else if (f.kind === 'json') f.input.value = JSON.stringify(settings[f.key]);
      else f.input.value = settings[f.key];
    });
  } catch (e) {}

  function clamp(f) {
    if (f.kind === 'bool') return f.input.value === 'true';
    if (f.kind === 'json') {
      var raw = f.input.value.trim();
      if (!raw) return {};
      var parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('JSON object expected');
      return parsed;
    }
    if (f.kind === 'choice') return f.choices.indexOf(f.input.value) >= 0 ? f.input.value : f.dflt;
    var n = f.decimal ? parseFloat(f.input.value) : parseInt(f.input.value, 10);
    if (isNaN(n)) n = f.dflt;
    return Math.max(f.lo, Math.min(n, f.hi));
  }

  async function save(f) {
    var value;
    try { value = clamp(f); } catch (err) {
      var jm = (f.top && el('set-timeoutsMsgTop')) || msg;
      if (jm) { jm.textContent = 'Not saved: enter a JSON object, for example {"model-id": {"context_window": 131072}}'; jm.style.color = 'var(--red)'; }
      return;
    }
    f.input.value = f.kind === 'json' ? JSON.stringify(value) : String(value);
    var payload = {};
    payload[f.key] = value;
    try {
      await _postSettings(payload);
      var m = (f.top && el('set-timeoutsMsgTop')) || msg;
      if (m) { m.textContent = 'Saved'; m.style.color = 'var(--fg)'; }
    } catch (e) {
      var em = (f.top && el('set-timeoutsMsgTop')) || msg;
      if (em) {
        em.textContent = e.status === 403 ? 'Admin access is required to change these settings.' : 'Failed to save';
        em.style.color = 'var(--red)';
      }
    }
  }

  fields.forEach(function (f) {
    f.input.addEventListener('change', function () { save(f); });
  });
}
