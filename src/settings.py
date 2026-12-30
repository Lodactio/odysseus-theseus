# src/settings.py
"""Centralized settings and features management.

Single source of truth for reading/writing data/settings.json and data/features.json.
All modules should import from here instead of accessing files directly.
"""

import json
import time
import logging
from typing import Any

from src.agent_runtime.budgets import DEFAULT_AGENT_ROUNDS
from src.constants import DEFAULT_MAX_TOKENS, SETTINGS_FILE, FEATURES_FILE, MEMORY_RECALL_COUNT

logger = logging.getLogger(__name__)

# Keys retained in the raw settings store for compatibility and rollback, but
# deliberately unavailable through generic settings APIs or agent tools.  They
# must stay in ``DEFAULT_SETTINGS`` so old files continue to load without data
# loss; callers that present or mutate settings should use this set as a
# tombstone boundary.
RETIRED_SETTING_KEYS = frozenset({"default_model_fallbacks"})

# Tiny TTL cache for settings/features. get_setting() is called on hot paths
# (every chat, every preprocess); without this it re-parses the JSON each call.
# Picks up edits within _CACHE_TTL seconds, which is fine for human-edited config.
_CACHE_TTL = 2.0
_settings_cache: tuple[float, dict] | None = None
_features_cache: tuple[float, dict] | None = None

def _invalidate_caches():
    global _settings_cache, _features_cache
    _settings_cache = None
    _features_cache = None

# ── Default values ──

DEFAULT_SETTINGS = {
    # Agent email safety: when True, the MCP send_email / reply_to_email
    # tools don't SMTP directly. They stage the composed message into the
    # scheduled_emails table with status='agent_draft' and return a
    # pending_id + the rendered email so the user can review and approve
    # (or cancel) before it actually goes out. Default ON because models
    # have been observed inventing signatures and sending to real
    # recipients without confirmation.
    "agent_email_confirm": True,
    "image_gen_enabled": False,
    "image_model": "",
    "image_edit_model": "",
    "image_quality": "medium",
    # Optional editor planner/caption endpoints. Empty uses configured chat
    # fallback without probing a developer-specific host.
    "editor_agent_base_url": "",
    "editor_agent_model": "",
    "editor_caption_base_url": "",
    "editor_caption_model": "",
    "vision_model": "",
    "vision_enabled": True,
    # Ordered fallback chain for the Vision model (image analysis, OCR, tagging).
    "vision_model_fallbacks": [],
    # Public base URL used to build clickable deep-links in outgoing alerts
    # (e.g., urgency alert email). Example: "https://chat.example.com"
    "app_public_url": "",
    "tts_enabled": True,
    "tts_provider": "disabled",
    "tts_model": "tts-1",
    "tts_voice": "alloy",
    "tts_speed": "1",
    "stt_enabled": False,
    "stt_provider": "disabled",
    "stt_model": "base",
    "stt_language": "",
    "search_provider": "searxng",
    # Default fallback chain — when the primary provider fails or
    # rate-limits, we try DuckDuckGo next. Free, no API key required, so
    # safe to ship on by default for every user.
    "search_fallback_chain": ["duckduckgo"],
    "search_url": "",
    "search_result_count": 5,
    # SafeSearch level applied to every provider that exposes one.
    # "strict"   — apply the provider's strongest filtering level (default;
    #              keeps unrelated low-quality/spam recommendations out)
    # "moderate" — provider-default filtering behavior
    # "off"      — disable filtering entirely (advanced users only)
    #
    # Providers that honor this setting (translated to each provider's native
    # param in src/search/providers.py:_safesearch_for):
    #     SearXNG       safesearch=0/1/2 (JSON API, HTML scrape, news fallback)
    #     Brave Search  safesearch=off/moderate/strict
    #     DuckDuckGo    safesearch=off/moderate/on (library + HTML kp param)
    #     Google PSE    safe=active (omitted for "off"; PSE has no middle tier)
    #     Serper.dev    safe=active (omitted for "off"; proxies Google's `safe`)
    #     You.com       safesearch=off/moderate/strict
    # Providers NOT touched: Tavily (no SafeSearch knob; filters at index time)
    # and any custom backend reached via search_url — they keep whatever the
    # backend itself decides, so operators stay in control of self-hosted /
    # niche search instances.
    # You.com honors safesearch=off|moderate|strict on both free and keyed paths.
    "search_safesearch": "strict",
    "brave_api_key": "",
    "google_pse_key": "",
    "google_pse_cx": "",
    "tavily_api_key": "",
    "serper_api_key": "",
    "ydc_api_key": "",
    "research_endpoint_id": "",
    "research_model": "",
    "research_search_provider": "",
    "research_max_tokens": 16384,
    "research_extraction_timeout_seconds": 90,
    # Lightweight planning/query LLM calls happen before any search starts.
    # Keep them separately tunable so slow local backends are not capped by
    # the old 30s/60s per-call defaults.
    "research_planning_timeout_seconds": 90,
    "research_query_timeout_seconds": 90,
    "research_extraction_concurrency": 3,
    # Hard wall-clock cap on a single deep-research run. The previous 600s
    # (10 min) default cut off slow local / edge LLMs mid-synthesis; 1800s
    # (30 min) is comfortable for most local setups while still bounding
    # runaway jobs. Set to 0 to disable the cap entirely (unlimited) — only
    # for very long deep-research runs, since a stalled job then runs an
    # unbounded model/API bill. Other values are bounded to [60, 86400].
    # Tune via Settings or by editing data/settings.json.
    "research_run_timeout_seconds": 1800,
    # Work that survives a restart (src/job_store.py). A runner renews its claim
    # on a job; when a claim runs out, the job is picked up again.
    "job_claim_seconds": 60,
    "job_claim_renew_seconds": 15,
    "job_recovery_attempts": 5,  # in a row without progress; 0 = never resume
    "job_history_retention_days": 90,  # 0 = keep forever
    # Heavy work in separate processes (src/worker_supervisor.py). None of these
    # defaults comes from a measurement of what a machine can take.
    "compute_worker_processes": 1,
    "compute_queue_max": 16,
    "compute_queue_max_mb": 1024,  # 0 = no limit
    # About the longest text a browser can hold, which is how the editor sends a
    # picture.
    "compute_input_max_mb": 512,
    "compute_output_max_mb": 1024,
    "compute_transfer_stall_seconds": 60,
    "compute_worker_idle_seconds": 60,  # 0 = end it after each piece of work
    "worker_start_timeout_seconds": 60,
    "worker_stop_grace_seconds": 5,
    "local_image_tool_timeout_seconds": 600,  # 0 = no limit
    "agent_max_tool_calls": 0,
    "tool_approval_mode": "ask",
    "agent_max_rounds": DEFAULT_AGENT_ROUNDS,  # per-message agent step cap
    # Soft input-token budget for the agent loop. The DEFAULT value (6000) is the
    # "auto" sentinel: it means "scale the budget to the model's context window"
    # (#1230) — so long-context models aren't capped at 6000. Set ANY OTHER value
    # to enforce an explicit cap (clamped to the window only — hard_max does not
    # apply to explicit budgets, #1230); set 0 to disable soft-trimming. The
    # default is treated as auto because the settings-save path materializes
    # defaults, so a persisted 6000 can't be told apart from a deliberate 6000 —
    # to pin a budget near the default, use a nearby value (e.g. 5999).
    "agent_input_token_budget": 6000,
    # Ceiling on the *auto-derived* input budget; a configurable setting since #1273
    # (the merged #1230 left it a module constant). No effect on an explicit budget
    # — a deliberate value is honoured (#1230). Default matches
    # `src.context_budget.DEFAULT_HARD_MAX`; lower this for
    # cost-paranoid setups, raise it on premium APIs with very large windows you
    # want to actually use (e.g. 900_000 to fill a 1M-context model). See
    # `compute_input_token_budget`.
    "agent_input_token_hard_max": 200_000,
    "agent_stream_timeout_seconds": 300,
    # Timeouts that depend on model and machine speed (src/llm_timeouts.py).
    # Hard limit on one non-streaming request; REQUEST_HARD_TIMEOUT overrides.
    # Routes that wait on a longer LLM call get that call's timeout instead.
    "request_timeout_seconds": 45,
    # Wait for the first streamed token from a local endpoint; 0 turns the
    # watchdog off. ODYSSEUS_FIRST_TOKEN_TIMEOUT overrides.
    "first_token_timeout_seconds": 60,
    # Short LLM calls (titles, classifiers, queries) and longer ones
    # (summaries, drafts, merges). A call never gets less than its old value.
    "quick_llm_timeout_seconds": 30,
    "background_llm_timeout_seconds": 180,
    # Calls to other servers (search, speech, vision, model details) that may
    # wait at the same time; more of them queue (src/provider_wait.py).
    "provider_wait_threads": 40,
    # Both LLM timeouts are multiplied by this for local endpoints.
    "local_llm_timeout_multiplier": 2.0,
    # Wall clock for one agent bash command (python keeps at least 1 hour).
    "agent_command_timeout_seconds": 120,
    "auto_compact_threshold_percent": 85,
    # Model request retries (src/llm_retry.py). Attempts include the first
    # one. Overload, 5xx and connection errors wait base * 2^n (capped, with
    # jitter); HTTP 429 waits the rate-limit delay (at most 2 attempts); quota
    # and billing errors are never retried. A longer Retry-After fails at once.
    "llm_retry_max_attempts": 3,
    "llm_retry_base_delay_seconds": 2.0,
    "llm_retry_max_delay_seconds": 30.0,
    "llm_rate_limit_retry_delay_seconds": 15.0,
    # Longest one MCP tool call may run (src/mcp_manager.py); 0 = no limit.
    # Failed or timed-out MCP calls are never repeated automatically.
    "mcp_call_timeout_seconds": 1800,
    # Utility model health (src/utility_model_health.py): failures among the
    # last N background calls that mark a utility model degraded (notify) or
    # isolated (tried last until the retry time).
    "utility_health_window": 10,
    "utility_health_warn_failures": 3,
    "utility_health_isolate_failures": 5,
    "utility_health_retry_seconds": 60,
    # Extra tool names that need approval on every call after untrusted
    # content, even with a task- or chat-wide grant (src/tool_capabilities.py).
    # Built-in destructive, admin and email-sending actions always do.
    "tool_confirm_every_call": [],
    # Stream events each running chat turn keeps so a reconnecting tab can
    # replay them (src/agent_runs.py). 0 = unlimited; older events are dropped
    # and the replay is flagged as incomplete.
    "agent_run_event_buffer_max": 200000,
    # Full text of tool results that were cut for the model, readable back
    # with read_tool_output (src/tool_output_store.py). 0 MB turns it off.
    "tool_output_store_max_mb": 256,
    "tool_output_store_ttl_minutes": 1440,
    # A record of what each model request held and what was left out
    # (src/context_records.py): references, sizes and hashes. Full text,
    # which includes search queries, is saved only when its own setting is on.
    # The step-by-step details take more room and go first.
    "context_record_enabled": True,
    "context_record_full_text": False,
    "context_record_days": 30,
    "context_record_trace_days": 7,
    "context_record_max_mb": 256,
    # Try the next fallback model on a plain invalid-request error (HTTP
    # 400/422) instead of showing it (src/llm_failover.py).
    "failover_on_invalid_request": False,
    # Log the size of each prompt part at INFO, never the text
    # (src/prompt_footprint.py). Off: DEBUG only.
    "log_prompt_part_sizes": False,
    # Where per-turn recalled memory, documents, web results and notes go:
    # "before_history" (default) or "before_latest_user" (keeps the cached
    # prompt prefix stable). See routes/chat_helpers.py.
    "volatile_context_placement": "before_history",
    # Webhook triggers that arrive while their task runs are queued
    # (src/task_webhook_queue.py). 0 = refuse with 409 as before.
    "task_webhook_queue_max": 10,
    # Repeat deliveries (same delivery id or identical body) within this many
    # seconds are ignored. 0 = off.
    "task_webhook_debounce_seconds": 30,
    # Longest webhook body passed to a task that opted in (characters); 0 off.
    "task_webhook_payload_max_chars": 16000,
    # How long a task's pre-run check may run (src/task_precheck.py).
    "task_precheck_timeout_seconds": 60,
    # Handoff notes between harnesses (src/harness/handoff.py): share of the
    # target window, hard token cap, and share kept free for the next turn.
    "handoff_window_fraction": 0.30,
    "handoff_max_tokens": 100000,
    "handoff_reserve_fraction": 0.35,
    # Fixed limits per model id, used instead of what the provider reports:
    # {"model": {"context_window": int, "max_output_tokens": int}} or a bare
    # number for the context window (src/model_context.py).
    "model_limit_overrides": {},
    # Let a per-model context window exceed the limit the provider reports.
    "context_window_unlocked": False,
    # Per-turn git savepoints of the agent workspace (src/agent_runtime/
    # savepoints.py). Off by default: the refs live in the user's repository.
    "workspace_savepoints_enabled": False,
    "savepoint_max_file_mb": 5,
    "savepoint_max_total_mb": 200,
    "savepoint_keep_per_session": 50,
    "savepoint_git_timeout_seconds": 30,
    # Text longer than this many characters, pasted into the chat box, is
    # attached as a text document instead of filling the message; 0 = off.
    # Applied in the browser (static/js/fileHandler.js).
    "paste_to_document_chars": 5000,
    # LibreOffice DOCX<->PDF conversion of a preserved original upload
    # (routes/document/document_routes.py); slow hosts need longer.
    "document_conversion_timeout_seconds": 120,
    # Database copies taken before a schema migration (core/migrations.py);
    # 0 turns backups off.
    "db_migration_backups_keep": 3,
    # A scheduled task slot found more than this many seconds late (server
    # down or asleep) is recorded as "missed" instead of run. 0 = no limit
    # (always run late). A week keeps every daily/weekly catch-up of today.
    "task_misfire_grace_seconds": 604800,
    # Several slots missed while down: "latest" runs once, "all" runs each
    # slot still within the grace time, oldest first (src/task_scheduler.py).
    "task_misfire_coalesce": "latest",
    # Stop background tasks while someone uses the app (src/interactive_gate.py).
    # Off: they keep running and only give way at a shared local model server,
    # as set by the next two (src/model_workload.py): how often one background
    # model call may be interrupted by a chat before it may finish, and how
    # long the server must be free of chats before a background call starts.
    "pause_background_while_active": False,
    "background_model_restarts_max": 3,
    "background_model_idle_seconds": 1.5,
    # Minutes a due task is pushed back when the pause above defers it or its
    # queued run is cancelled (src/task_scheduler.py).
    "task_defer_minutes": 15,
    # Retries of a scheduled LLM or research task run that failed with a
    # transient error (timeout, connection, 5xx, 429; src/task_retry.py):
    # retries after the first attempt (0 = off), the first delay in seconds
    # (doubling each retry, with jitter) and the cap on one delay.
    "task_retry_max_attempts": 0,
    "task_retry_base_seconds": 60,
    "task_retry_max_seconds": 3600,
    # Finished task runs older than this many days are deleted, except each
    # task's latest run (0 = keep forever).
    "task_run_retention_days": 90,
    # Outgoing webhooks (src/webhook_manager.py): seconds one delivery attempt
    # may take, retries after the first attempt for a 5xx, 429, timeout or
    # connection error (0 = off), the first retry delay in seconds (doubling
    # each retry, with jitter), the cap on one delay, and how many delivery
    # log rows each hook keeps (0 = no log).
    "webhook_delivery_timeout_seconds": 10,
    "webhook_retry_max_attempts": 3,
    "webhook_retry_base_seconds": 5,
    "webhook_retry_max_seconds": 300,
    "webhook_delivery_log_max": 20,
    # Research rounds of a scheduled research task (1 to 20).
    "scheduled_research_max_rounds": 8,
    # Note version history (core/note_versions.py): most versions and stored
    # characters per note, and the oldest age in days (0 = no age limit).
    "note_versions_max": 50,
    "note_versions_max_chars": 10_000_000,
    "note_version_max_age_days": 0,
    # Finished rounds one repeat-from-completion note keeps in its completion
    # history (core/note_completions.py); 0 keeps every round.
    "note_completion_history_max": 100,
    # Days a deleted note stays in the Trash before it is removed for good
    # (core/note_trash.py); 0 deletes at once, as before the Trash.
    "note_trash_retention_days": 30,
    # Calendar limits (src/calendar_limits.py): the CalDAV pull window in
    # days, the most occurrences one recurring event expands to, the CalDAV
    # connection-test timeout, and the quick-add parse call's timeout and
    # answer budget (llm_core adds the reasoning reserve to the budget).
    "caldav_sync_lookback_days": 90,
    "caldav_sync_lookahead_days": 365,
    "calendar_rrule_expansion_limit": 1000,
    "caldav_timeout_seconds": 8,
    "calendar_event_parse_timeout_seconds": 20,
    "calendar_event_parse_max_tokens": 512,
    # Extra directory roots that read_file / write_file may access, in
    # addition to the built-in project data/ and system temp dirs. Each
    # entry is an absolute path. Sensitive subpaths (.ssh, .gnupg, shell
    # rc files, SSH key files) are always blocked regardless of roots.
    "tool_path_extra_roots": [],
    "task_endpoint_id": "",
    "task_model": "",
    "default_endpoint_id": "",
    "default_model": "",
    # Optional prose style used only for normal document writing/editing.
    # Email replies use email_writing_style instead because greetings,
    # signatures, and mailbox identity rules are medium-specific.
    "document_writing_style": "",
    "email_writing_style": "",
    # Legacy ordered fallback chain for the default chat model. Values remain
    # stored for compatibility and rollback reference, but model routing no
    # longer reads this key.
    "default_model_fallbacks": [],
    # When True, non-admin users inherit the global default model/endpoint when
    # they have no personal defaults. When False, users only use their personal
    # defaults. Default is False.
    "share_defaults_with_users": False,
    "utility_endpoint_id": "",
    "utility_model": "",
    # Ordered fallback chain for the Utility model (summarization, naming,
    # tidy actions, etc.).
    "utility_model_fallbacks": [],
    # Opt-in reasoning effort for utility/background LLM calls. Empty keeps the
    # provider default; a value is sent only to utility-chain candidates whose
    # model advertises that level.
    "utility_reasoning_effort": "",
    "teacher_model": "",
    "teacher_enabled": False,
    "teacher_tier2_enabled": False,
    # Skills: minimum self-reported confidence for an auto-written (LLM-authored)
    # DRAFT skill to be injected into the agent prompt. Published skills always
    # qualify. Keeps low-confidence auto-skills out of context until they're
    # vetted/published. 0 disables the gate.
    "skill_autosave_min_confidence": 0.85,
    # Max relevant skills injected into the prompt for one request. The skills
    # library can grow beyond this; cleanup/retirement is an explicit review flow.
    "skill_max_injected": 3,
    # Memories recalled into one chat turn. A user's Memory-panel preference
    # overrides this server default (src/chat_processor.memory_recall_count).
    "memory_recall_count": MEMORY_RECALL_COUNT,
    # Earlier versions of memories, and memories put away by tidying, kept for
    # each account, and for how many days. 0 keeps everything. A user's
    # Memory-panel preference overrides these (src/memory.py).
    "memory_history_keep": 0,
    "memory_history_days": 0,
    # Hours between full comparisons of the memory search index with the
    # memories. Edits reach it at once; this catches what went wrong otherwise.
    "memory_index_compare_hours": 24,
    # Times the agent is told to finish a promised file it has not written.
    "agent_artifact_completion_nudges": 3,
    # Reply size when nothing else sets one and the model doesn't report its
    # own maximum output (src/model_output_limit.py). A reported maximum
    # always wins and also lowers larger budgets.
    "default_max_output_tokens": DEFAULT_MAX_TOKENS,
    # Extra output tokens added to every positive budget so a reasoning model
    # can think and still answer (src/reasoning_reserve.py). 0 turns it off.
    "reasoning_token_reserve": 8192,
    # Characters of one tool result sent back to the model. 0 scales with the
    # model's context window (src/tool_output_limit.py).
    "tool_output_max_chars": 0,
    # Context window (tokens) assumed for a model when neither its endpoint nor
    # the known-model table reports one (src/model_context.py). Budgets built on
    # it are marked "unknown"; a per-model num_ctx override beats it.
    "unknown_context_window": 32768,
    # AI email replies (0..2) and inbox summaries (output tokens, at least 256).
    "email_reply_temperature": 0.7,
    "email_summary_max_tokens": 8192,
    # Output tokens for an AI email reply draft (manual, automatic and agent).
    # Fast replies get a quarter of it. Lowered to the model's maximum output.
    "email_reply_max_tokens": 6144,
    # Output tokens of the other mail model calls (src/email_limits.py):
    # writing style, tags and spam, calendar events, urgency check, signature.
    "email_style_max_tokens": 2048,
    "email_classification_max_tokens": 512,
    "email_calendar_max_tokens": 16384,
    "email_urgency_max_tokens": 220,
    "email_signature_max_tokens": 600,
    # Threads for blocking mail work (src/mail_workers.py): how many requests to
    # mail servers, from the web app and the agent, may wait at the same time.
    "mail_worker_threads": 16,
    # How many requests one mailbox may have running at once, each with its own
    # connection to the mail server (src/mail/server/connections.py).
    "email_connections_per_account": 4,
    # "host:port" of servers whose older certificates are accepted without the
    # strict extension checks (src/tls_policy.py). Only an administrator sets it.
    "tls_legacy_certificate_servers": [],
    # How long a mail list may be reused before the mail server is asked again
    # (src/mail/server/recent.py). The environment variable
    # EMAIL_LIST_CACHE_TTL_SECONDS, when set, wins.
    "email_list_cache_seconds": 45,
    # Folders that Delete and Archive move mail to. Empty: TRASH_FOLDER and
    # ARCHIVE_FOLDER, then "Trash" and "Archive"; an account without a folder
    # of that name uses the one its server marks (src/mail/server/folders.py).
    "trash_folder": "",
    "archive_folder": "",
    # Background mail triage: one model call returns classification and
    # calendar labels together (routes/email/email_triage.py). False makes
    # one call per feature.
    "email_triage_combined": True,
    # Conversation threading of the email header index (src/email_threading.py).
    # Most References IDs read from one message; at least 1.
    "email_thread_max_references": 50,
    # Join a message with no References/In-Reply-To to a thread by subject
    # within this many days. 0 (default) turns subject joining off.
    "email_thread_subject_window_days": 0,
    # Contacts (routes/contacts/contacts_routes.py). CardDAV request and
    # discovery timeouts (seconds); the address-book read uses its own read and
    # connect timeouts so compose autocomplete never hangs on a slow server.
    "carddav_timeout_seconds": 10,
    "carddav_discovery_timeout_seconds": 15,
    "carddav_read_timeout_seconds": 5.0,
    "carddav_connect_timeout_seconds": 2.0,
    # How long a fetched address book is served from memory, and how long a
    # failed CardDAV fetch is not retried (seconds).
    "contacts_cache_ttl_seconds": 60,
    "contacts_failure_backoff_seconds": 120,
    # Default number of compose autocomplete suggestions (a request may ask
    # for fewer or more, up to 100).
    "contacts_autocomplete_limit": 10,
    # Let non-admin users see the shared (instance-wide) address book in
    # compose autocomplete. Off: they see only addresses they sent mail to.
    "contacts_shared_book_for_users": False,
    # Reminders
    "reminder_channel": "browser",   # "browser" | "email" | "ntfy" | "webhook"
    "reminder_llm_synthesis": False,
    "reminder_llm_persona": "",
    "reminder_ntfy_topic": "Reminders",
    "reminder_email_to": "",
    "reminder_email_account_id": "",   # sending account; "" = the default one
    # How many minutes late a missed note reminder may still be sent (the
    # server was down or busy at the due time). 0 keeps the 90-second window.
    # Each occurrence is sent once (src/builtin_actions.action_ping_notes).
    "reminder_catchup_minutes": 60,
    # The shared reminder service (src/reminders/): how often it scans, how
    # long delivery receipts are kept, how long an unconfirmed claim blocks a
    # retry, the AI rewrite's output budget, and the ntfy/webhook timeout.
    "reminder_scan_interval_seconds": 60,
    "reminder_receipt_retention_days": 30,
    "reminder_claim_timeout_seconds": 900,
    "reminder_synthesis_max_tokens": 200,
    "reminder_request_timeout_seconds": 10,
    # Generic outbound webhook channel: pick any saved Integration as the
    # target and supply a JSON payload template. Use {{title}} and {{message}}
    # as placeholders — they are JSON-escaped before substitution, so the
    # rendered string is always valid JSON. Works with Discord, Slack, Teams,
    # ntfy (JSON mode), or any service that accepts a POST with a JSON body.
    "reminder_webhook_integration_id": "",
    "reminder_webhook_payload_template": "",
    # Email triage scanner rules. Running/paused state and schedule live in
    # Tasks via the built-in `check_email_urgency` task.
    "urgent_email_prompt": (
        "Flag as urgent: explicit deadlines, time-sensitive requests, "
        "work-blocking issues, messages from people I report to, or anything "
        "where a delayed reply costs money/trust. Someone waiting outside, "
        "at the door, locked out, or unable to get in is urgent now. "
        "Newsletters, marketing, automated digests, and FYI-only updates are "
        "NOT urgent."
    ),
    # Keyboard shortcuts (action: key combination)
    "keybinds": {
        "search": "ctrl+k",
        "new_session": "ctrl+alt+n",
        "star_session": "ctrl+alt+s",
        "delete_session": "ctrl+alt+d",
        "admin_panel": "ctrl+shift+u",
        "cancel": "escape",
    },
}


def without_retired_settings(settings: dict) -> dict:
    """Return a shallow copy suitable for generic settings interfaces."""
    if not isinstance(settings, dict):
        return {}
    return {
        key: value
        for key, value in settings.items()
        if key not in RETIRED_SETTING_KEYS
    }

DEFAULT_FEATURES = {
    "web_search": True,
    "web_fetch": True,
    "deep_research": False,
    "memory": True,
    "document_editor": True,
    "rag": True,
    "sensitive_filter": True,
    "gallery": True,
}


# ── Settings (data/settings.json) ──

def load_settings() -> dict:
    """Untrusted requests must never mutate the shared cache before a refused save."""
    from core.settings_authority import settings_restricted
    settings = _cached_settings()
    if settings_restricted():
        from copy import deepcopy
        return deepcopy(settings)
    return settings


def _cached_settings() -> dict:
    """Load settings merged with defaults. Always returns a complete dict."""
    global _settings_cache
    now = time.monotonic()
    if _settings_cache and (now - _settings_cache[0]) < _CACHE_TTL:
        return _settings_cache[1]
    from core.optional_json import read_optional_json

    saved = read_optional_json(SETTINGS_FILE, store="settings")
    merged = {**DEFAULT_SETTINGS, **saved}
    _settings_cache = (now, merged)
    return merged


def save_settings(settings: dict):
    """Persist settings to disk (atomic; see core.atomic_io)."""
    from core.optional_json import write_optional_json
    write_optional_json(SETTINGS_FILE, settings, store="settings", indent=2)
    _invalidate_caches()


def get_setting(key: str, default: Any = None) -> Any:
    """Read a single setting value."""
    return load_settings().get(key, default)


def is_setting_overridden(key: str) -> bool:
    """True if ``key`` is explicitly present in the saved settings file.

    ``load_settings`` merges DEFAULT_SETTINGS with the saved file, so a value
    equal to its default is indistinguishable from "never set" via get_setting.
    Callers that must distinguish an explicit user choice from a default read
    the raw saved file via this. (Note: a materialized default is also "present",
    so value-sensitive callers should compare against the default — see
    ``context_budget.budget_is_explicit``.)
    """
    from core.optional_json import read_optional_json
    return key in read_optional_json(SETTINGS_FILE, store="settings")


# Per-user settings (user prefs override the global admin default). Used for
# keys that a user is allowed to choose individually — currently the vision
# model + image-generation model. The owner argument is the authed username
# resolved by FastAPI deps; an empty/None owner falls through to the global.
_PER_USER_KEYS = {
    "vision_model", "vision_enabled", "vision_model_fallbacks",
    "image_model", "image_edit_model", "image_gen_enabled", "image_quality",
    # Default chat endpoint / model — without per-user resolution every new
    # account inherited whatever the most-recent admin picked, which then
    # got injected into the chat composer on first open.
    "default_endpoint_id", "default_model",
    "utility_endpoint_id", "utility_model", "utility_model_fallbacks",
    "utility_reasoning_effort",
    "research_endpoint_id", "research_model",
}


def get_user_setting(key: str, owner: str = "", default: Any = None) -> Any:
    """Resolve `key` from the caller's per-user prefs first, falling back to
    the global setting. Only the small whitelist in `_PER_USER_KEYS` is
    eligible — for any other key this is equivalent to `get_setting(key)`.

    Falls back gracefully if the prefs module can't be imported (cycle/early
    boot) — admin-global settings keep working.
    """
    if key == "image_gen_enabled":
        global_val = get_setting("image_gen_enabled", default if default is not None else False)
        if not global_val:
            return False
        if owner:
            try:
                from routes.prefs_routes import _load_for_user
                prefs = _load_for_user(owner) or {}
                if "image_gen_enabled" in prefs and prefs["image_gen_enabled"] is not None:
                    return bool(prefs["image_gen_enabled"])
            except Exception:
                pass
        return bool(global_val)

    if owner and key in _PER_USER_KEYS:
        try:
            from routes.prefs_routes import _load_for_user
            prefs = _load_for_user(owner) or {}
            if key in prefs and prefs[key] not in (None, ""):
                return prefs[key]
        except Exception:
            pass
    return get_setting(key, default)


# ── Features (data/features.json) ──

def load_features() -> dict:
    """Load feature flags merged with defaults."""
    global _features_cache
    now = time.monotonic()
    if _features_cache and (now - _features_cache[0]) < _CACHE_TTL:
        return _features_cache[1]
    try:
        with open(FEATURES_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if not isinstance(saved, dict):
            raise ValueError("features must be an object")
        merged = {**DEFAULT_FEATURES, **saved}
    except (FileNotFoundError, PermissionError, json.JSONDecodeError, ValueError):
        merged = dict(DEFAULT_FEATURES)
    _features_cache = (now, merged)
    return merged


def save_features(features: dict):
    """Persist feature flags to disk (atomic)."""
    from core.atomic_io import atomic_write_json
    atomic_write_json(FEATURES_FILE, features, indent=2)
    _invalidate_caches()
