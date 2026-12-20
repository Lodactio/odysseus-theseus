// Client side of the scoped "photo_editor" agent path.
//
// The editor Quick Edit popup sends {prompt, session, state, screenshot} to the
// app's editor-agent endpoint. That agent turn is offered ONLY the editor tool
// family (plan_edit / run_editor_command / get_editor_screenshot / list_layers)
// plus ask_user; the model's run_editor_command calls are executed in-process by
// the owner-scoped bridge (/api/editor/bridge/*), which delivers each command to
// this browser subscriber. We stream those executed steps into the popup and
// fold the whole run into a single undo group.
//
// The endpoint is HARNESS-owned; if it is not present yet (404/405) `run()`
// resolves {unavailable:true} so the caller can fall back to the local planner.
//
// Payload: { prompt, session, editor_session, state, screenshot }
//   - session / editor_session : the editor bridge session id (scopes commands)
//   - state                   : document.info + layers.list (+ imageId/name)
//   - screenshot              : data:image/png;base64,... of the canvas
// Response: { ok?, reply?, tools_offered?[], steps?[], trace?[] } (any subset).

export const EDITOR_AGENT_VERSION = '1.0';
export const DEFAULT_AGENT_ENDPOINT = '/api/editor/agent';

import { waitForImagePreferences } from '../settings/imagePreferences.js';

export function createEditorAgent({
  control,
  endpoint = DEFAULT_AGENT_ENDPOINT,
  fetchImpl = null,
  getSession = null,
  getModel = null,
  getGenerationModel = null,
  getAgentModel = null,
  onStep = null,
} = {}) {
  if (!control || typeof control.invoke !== 'function') {
    throw new Error('createEditorAgent requires a control with invoke()');
  }
  const doFetch = fetchImpl || (typeof fetch !== 'undefined' ? fetch : null);
  let activeStep = null;
  let running = false;
  let executed = null;

  // Called by the editor bridge for every queued command it executes. While an
  // agent run is in flight this streams the step into the popup.
  function reportStep(payload, cmd) {
    const op = (cmd && cmd.op) || (payload && payload.op) || '';
    const entry = {
      op,
      ok: !!(payload && payload.ok),
      error: payload && payload.error ? payload.error : null,
      ms: payload && payload.ms != null ? payload.ms : null,
      params: cmd && cmd.params ? JSON.stringify(cmd.params).slice(0, 400) : null,
      screenshot: payload && payload.screenshot ? payload.screenshot : null,
    };
    if (executed) executed.push(entry);
    if (activeStep) { try { activeStep(entry); } catch (_) {} }
    return entry;
  }

  function isRunning() { return running; }

  async function collectState() {
    const state = {};
    try { Object.assign(state, (await control.invoke('document.info')).result || {}); } catch (_) {}
    try {
      const ls = await control.invoke('layers.list');
      if (ls && ls.ok) state.layers = ls.result;
    } catch (_) {}
    return state;
  }

  async function run(prompt, { onStep: stepCb = null, signal = null } = {}) {
    if (!prompt || !String(prompt).trim()) throw new Error('empty prompt');
    if (!doFetch || !endpoint) return { unavailable: true, ok: false };
    const session = getSession ? getSession() : 'default';
    let modelInfo = null;
    try { modelInfo = getModel ? getModel() : null; } catch (_) { modelInfo = null; }
    let agentInfo = null;
    try { agentInfo = getAgentModel ? getAgentModel() : null; } catch (_) { agentInfo = null; }
    const report = stepCb || onStep || null;
    activeStep = report;
    executed = [];
    running = true;
    await waitForImagePreferences();

    let mark = 0;
    try { mark = (await control.invoke('history.mark')).result; } catch (_) {}

    const state = await collectState();
    let screenshot = null;
    try {
      const shot = await control.invoke('screenshot');
      screenshot = shot && shot.result ? shot.result.dataUrl : null;
    } catch (_) {}

    let res = null;
    try {
      res = await doFetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: signal || undefined,
        body: JSON.stringify({
          prompt, session, editor_session: session, state, screenshot,
          _use_image_settings: true,
          generation_model: getGenerationModel ? getGenerationModel() : '',
          model: (modelInfo && modelInfo.model) || '',
          endpoint: (modelInfo && modelInfo.endpoint) || '',
          model_label: (modelInfo && modelInfo.label) || '',
          agent_model: (agentInfo && agentInfo.agent) || '',
          agent_endpoint: (agentInfo && agentInfo.endpoint) || '',
          agent_label: (agentInfo && agentInfo.label) || '',
        }),
      });
    } catch (e) {
      activeStep = null; running = false;
      return { unavailable: true, ok: false, error: String(e && e.message ? e.message : e) };
    }

    // No agent endpoint yet -> let the caller fall back to the local planner.
    if (!res || res.status === 404 || res.status === 405) {
      activeStep = null; running = false;
      return { unavailable: true, ok: false };
    }

    let data = null;
    try { data = await res.json(); } catch (_) {}

    const trace = executed;

    // How many history entries did the agent's bridge commands add?
    let applied = 0;
    try {
      const nowMark = (await control.invoke('history.mark')).result;
      applied = Math.max(0, Number(nowMark || 0) - Number(mark || 0));
    } catch (_) {}

    const needsProvider = !!(data && (data.needs_provider || data.requires_provider || data.needsProvider));
    const blocked = !res.ok || !data || data.ok === false || needsProvider || !!(data && data.blocked);
    // A clarification: the planner returned no steps but asked a question. Do NOT
    // run any post-guard (especially the imperceptible-edit tone strengthen),
    // which would silently tweak the image for a prompt the model did not understand.
    const planSteps = Array.isArray(data && data.steps) ? data.steps : [];
    const asked = !blocked && planSteps.length === 0 && !!((data && (data.reply || data.message)));
    activeStep = null; running = false;

    // Safety net: if the agent could not fulfil the request, roll back every
    // partial/substitute edit it applied instead of leaving a wrong edit behind.
    if (blocked && applied > 0) {
      for (let i = 0; i < applied; i++) {
        try { await control.invoke('history.undo'); } catch (_) { break; }
      }
    } else if (!blocked && !asked) {
      // Fold every op the agent ran (via the bridge) into one undo group.
      try { await control.invoke('history.collapse', { mark, label: `AI edit: ${String(prompt).slice(0, 60)}` }); } catch (_) {}
    }

    if (blocked || asked) {
      const message = (asked ? (data && (data.reply || data.message)) : null)
        || (data && (data.message || data.reply)) || (needsProvider
        ? 'Removing or adding objects needs an image generation provider. Enable one in Settings > Models.'
        : ((data && data.error) || `Agent error (${res ? res.status : 'no response'})`));

      return {
        unavailable: false, ok: false, blocked: true, needsProvider, message,
        asked,
        error: (data && data.error) || null,
        reply: (data && (data.reply || data.message)) || '',
        toolsOffered: (data && (data.tools_offered || data.tools)) || null,
        steps: [], trace, session, applied, rolledBack: applied,
      };
    }
    return {
      unavailable: false,
      ok: true,
      reply: data.reply || data.message || '',
      toolsOffered: data.tools_offered || data.tools || null,
      steps: Array.isArray(data.steps) ? data.steps : [],
      trace,
      session,
      applied,
    };
  }

  return { version: EDITOR_AGENT_VERSION, endpoint, run, reportStep, isRunning };
}

export default createEditorAgent;
