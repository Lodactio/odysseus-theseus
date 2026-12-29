// static/js/group.js
// Group Chat — multi-model conversations (parallel or round-robin)

import uiModule from './ui.js?v=20260916largetoolscroll1';
import markdownModule from './markdown.js';
import chatRenderer from './chatRenderer.js?v=20260914metricssummary1';
import spinnerModule from './spinner.js';
import { providerLogo } from './providers.js';
import { PROMPT_TEMPLATES, getUserTemplates } from './presets.js?v=20260908personaname1';
import { sortModelObjects } from './modelSort.js';
import Storage from './storage.js';

let API_BASE = '';
let _active = false;
let _models = [];          // [{mid, display, url, endpointId}]
let _participantSessions = [];  // session IDs for each model
const _groupParticipants = [];  // module-level participants list
let _abortControllers = [];
let _mode = 'round-robin';    // 'parallel' or 'round-robin'
let _roundRobinIdx = 0;
let _parentSessionId = null;
let _activeTurnId = null;
let _lastEventId = 0;
let _streaming = false;
let _subscriberEpoch = 0;
let _activeBubbles = new Map();
const GROUP_STATE_KEY = 'odysseus-group-state';
const GROUP_SESSIONS_STATE_KEY = 'odysseus-group-state-by-session';
const _MAX_STORED_GROUP_STATES = 20;

export function init(apiBase) {
  API_BASE = apiBase;
  // Initialize Group tab inside Characters modal
  setTimeout(_initGroupTab, 500);
}

function _initGroupTab() {
  const participantsEl = document.getElementById('group-participants');
  const addBtn = document.getElementById('group-add-btn');
  const startBtn = document.getElementById('save-custom-preset'); // main footer "Start" button
  const modeBtn = document.getElementById('group-mode-btn');
  if (!participantsEl || !addBtn) return;

  // _groupParticipants is at module scope
  let _modelsCache = null;

  async function _getModels() {
    if (_modelsCache) return _modelsCache;
    let items = (window.modelsModule && window.modelsModule.getCachedItems) ? window.modelsModule.getCachedItems() : [];
    if (!items || items.length === 0) {
      try {
        const res = await fetch(API_BASE + '/api/models', { credentials: 'same-origin' });
        items = (await res.json()).items || [];
      } catch (e) {}
    }
    const result = [];
    const seen = new Set();
    items.forEach(item => {
      if (item.offline) return;
      (item.models || []).concat(item.models_extra || []).forEach((mid, i) => {
        if (seen.has(mid)) return;
        seen.add(mid);
        const display = ((item.models_display || []).concat(item.models_extra_display || []))[i] || mid;
        result.push({ mid, display: display.split('/').pop(), url: item.url, endpointId: item.endpoint_id });
      });
    });
    _modelsCache = sortModelObjects(result);
    return _modelsCache;
  }

  function _render() {
    participantsEl.replaceChildren();
    _groupParticipants.forEach((p, idx) => {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex;align-items:center;gap:6px;padding:4px 6px;background:color-mix(in srgb, var(--fg) 3%, transparent);border-radius:6px;';
      const label = p.character ? p.character.name : (p.model ? p.model.display : '?');
      const sublabel = p.model ? p.model.display : '';
      row.innerHTML = `
        <span style="flex:1;min-width:0;">
          <span style="font-size:12px;font-weight:500;">${uiModule.esc(label)}</span>
          ${sublabel && sublabel !== label ? '<span style="font-size:10px;opacity:0.35;margin-left:4px;">' + uiModule.esc(sublabel) + '</span>' : ''}
        </span>
        <button style="background:none;border:none;color:var(--fg);opacity:0.5;cursor:pointer;font-size:16px;padding:0 4px;line-height:1;position:relative;top:-4px;" data-idx="${idx}" title="Remove">&times;</button>
      `;
      row.querySelector('button').addEventListener('click', () => { _groupParticipants.splice(idx, 1); _render(); });
      participantsEl.appendChild(row);
    });
    // startBtn is shared — don't disable it
  }

  addBtn.addEventListener('click', async () => {
    const [models, characters] = await Promise.all([_getModels(), _getCharacterList()]);

    const picker = document.createElement('div');
    picker.style.cssText = 'display:flex;gap:4px;align-items:center;';

    const charSel = document.createElement('select');
    charSel.className = 'preset-input';
    // add an identifier that this is a character selection
    charSel.dataset.selectionType = "character"
    charSel.style.cssText = 'font-size:11px;flex:1;height:26px;';
    charSel.innerHTML = '<option value="">Empty...</option>' +
      characters.map(c => '<option value="' + c.id + '">' + uiModule.esc(c.name) + '</option>').join('');

    const modelSel = document.createElement('select');
    modelSel.className = 'preset-input';
    // add an identifier that this is a model selection
    modelSel.dataset.selectionType = "model"
    modelSel.style.cssText = 'font-size:11px;flex:1;height:26px;';
    modelSel.innerHTML = '<option value="">Model…</option>' +
      models.map(m => '<option value="' + m.mid + '">' + uiModule.esc(m.display) + '</option>').join('');

    // Auto-add when model is selected
    modelSel.addEventListener('change', () => {
      if (!modelSel.value) return;
      if (_groupParticipants.length >= 8) { uiModule.showToast('Max 8'); return; }
      const entry = { character: null, model: null };
      entry.model = models.find(m => m.mid === modelSel.value) || null;
      if (charSel.value) entry.character = characters.find(c => c.id === charSel.value) || null;
      _groupParticipants.push(entry);
      picker.remove();
      _render();
    });

    picker.appendChild(charSel);
    picker.appendChild(modelSel);
    participantsEl.appendChild(picker);
  });

  // Mode toggle — same style as Compare's parallel button
  if (modeBtn) {
    const ICON_PAR = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="4" y1="6" x2="20" y2="6"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="18" x2="20" y2="18"/></svg>';
    const ICON_SEQ = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="8" y1="6" x2="20" y2="6"/><line x1="8" y1="12" x2="20" y2="12"/><line x1="8" y1="18" x2="20" y2="18"/><circle cx="4" cy="6" r="1.5" fill="currentColor"/><circle cx="4" cy="12" r="1.5" fill="currentColor"/><circle cx="4" cy="18" r="1.5" fill="currentColor"/></svg>';
    modeBtn.addEventListener('click', () => {
      _mode = _mode === 'parallel' ? 'round-robin' : 'parallel';
      modeBtn.classList.toggle('active', _mode === 'parallel');
      modeBtn.innerHTML = (_mode === 'parallel' ? ICON_PAR : ICON_SEQ) + '<span class="compare-toggle-label">' + (_mode === 'parallel' ? 'Parallel' : 'Sequential') + '</span>';
    });
  }

  // Hook into the main "Start" button — only act when Group tab is active
  if (startBtn) startBtn.addEventListener('click', async () => {
    const activeTab = document.querySelector('.preset-tab.active');
    if (!activeTab || activeTab.dataset.chartab !== 'group') return;
    // Get default model from current session as fallback
    const _defaultModel = (window.sessionModule && window.sessionModule.getSessions) ?
      (() => {
        const s = window.sessionModule.getSessions().find(x => x.id === window.sessionModule.getCurrentSessionId());
        if (s) return { mid: s.model, display: s.model.split('/').pop(), url: s.endpoint_url, endpointId: '' };
        return null;
      })() : null;

    const picked = _groupParticipants.map(p => {
      let m = p.model ? { ...p.model } : (_defaultModel ? { ..._defaultModel } : null);
      if (!m || !m.url) {
        console.warn('[group] Participant has no valid model:', p);
        return null;
      }
      if (p.character) m.character = { characterId: p.character.id, characterName: p.character.name, characterPrompt: p.character.prompt };
      return m;
    }).filter(Boolean);

    if (picked.length < 2) { uiModule.showToast('Need at least 2 participants — add models or characters'); return; }

    const modal = document.getElementById('custom-preset-modal');
    if (modal) modal.classList.add('hidden');

    setActive(true);
    if (window._syncGroupIndicator) window._syncGroupIndicator(true);
    if (window.sessionModule) window.sessionModule.setCurrentSessionId(null);
    const box = document.getElementById('chat-history');
    if (box) box.replaceChildren();

    await startGroup(picked, 'group-' + Date.now());

    // Auto-save as preset if 2+ participants
    if (picked.length >= 2) {
      const presetData = {
        id: 'grp-' + Date.now(),
        name: picked.map(p => p._groupName || p.character?.characterName || p.display).join(' & '),
        mode: _mode,
        participants: picked.map(p => ({
          modelId: p.mid,
          modelDisplay: p.display,
          characterId: p.character?.characterId || null,
          characterName: p.character?.characterName || null,
        })),
      };
      try {
        const existing = await fetch(API_BASE + '/api/presets/groups', { credentials: 'same-origin' }).then(r => r.json());
        const groups = existing.groups || [];
        // Don't duplicate if same participants
        const sig = presetData.participants.map(p => p.modelId + ':' + (p.characterId || '')).sort().join(',');
        const exists = groups.some(g => (g.participants || []).map(p => p.modelId + ':' + (p.characterId || '')).sort().join(',') === sig);
        if (!exists) {
          groups.push(presetData);
          await fetch(API_BASE + '/api/presets/groups', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ groups }),
          });
        }
      } catch (e) {}
    }

    uiModule.showToast('Group chat ready — ' + picked.length + ' participants');
  });

  const groupTab = document.querySelector('.preset-tab[data-chartab="group"]');
  // whenever a user navigates to the Group tab
  if (groupTab) groupTab.addEventListener('click', () => {
    _modelsCache = null;
    if (startBtn) startBtn.textContent = 'Start Group';
    _loadGroupPresets();

    const isGroupTabUnInitialized =
      _groupParticipants.length === 0 && participantsEl.children.length === 0;

    if (isGroupTabUnInitialized) {
      setTimeout(() => addBtn.click(), 100);
    } else {
      // queue this asynchronously since repopulating the selection drop-downs
      // do not need to be visible right away; it can be safely delayed before
      // the next event loop
      queueMicrotask(() => {
        repopulateExistingSelections();
      })
    }
  });

  async function repopulateExistingSelections() {
    const EMPTY = "";

    const characterSelections = participantsEl.querySelectorAll("select.preset-input[data-selection-type=character]");
    const modelSelections = participantsEl.querySelectorAll("select.preset-input[data-selection-type=model]");

    if (characterSelections.length !== 0) {
      const characters = await _getCharacterList();

      characterSelections.forEach((characterSelection) => {

        const chosenCharacter = characterSelection.value;
        const isChosenCharacterExisting = chosenCharacter !== EMPTY
          && characters.findIndex((char) => char.id === chosenCharacter) !== -1;

        characterSelection.innerHTML = '<option value="">Empty...</option>' +
          characters.map(c => '<option value="' + c.id + '">' + uiModule.esc(c.name) + '</option>').join('');
        if (isChosenCharacterExisting) {
          characterSelection.value = chosenCharacter;
        }
      });
    }

    if (modelSelections.length !== 0) {
      const models = await _getModels();

      modelSelections.forEach((modelSelection) => {
        const chosenModel = modelSelection.value;
        const isChosenModelExisting = chosenModel !== EMPTY
          && models.findIndex((model) => model.mid === chosenModel) !== -1;

        modelSelection.innerHTML = '<option value="">Model…</option>' +
          models.map(m => '<option value="' + m.mid + '">' + uiModule.esc(m.display) + '</option>').join('');
        if (isChosenModelExisting) {
          modelSelection.value = chosenModel;
        }
      });
    }
  }

  // Load and render saved group presets
  async function _loadGroupPresets() {
    try {
      const res = await fetch(API_BASE + '/api/presets/groups', { credentials: 'same-origin' });
      const data = await res.json();
      const groups = data.groups || [];
      // Render presets above participant list
      let presetsDiv = document.getElementById('group-presets-list');
      if (!presetsDiv) {
        presetsDiv = document.createElement('div');
        presetsDiv.id = 'group-presets-list';
        presetsDiv.style.cssText = 'display:flex;flex-wrap:wrap;gap:4px;margin-bottom:8px;';
        participantsEl.parentNode.insertBefore(presetsDiv, participantsEl);
      }
      presetsDiv.replaceChildren();
      if (groups.length === 0) return;
      groups.forEach((g, idx) => {
        const chip = document.createElement('button');
        chip.className = 'preset-save-btn';
        chip.style.cssText = 'padding:3px 10px;font-size:11px;background:color-mix(in srgb, var(--fg) 5%, transparent);border:1px solid var(--border);';
        const chipLabel = document.createElement('span');
        chipLabel.textContent = g.name || 'Group ' + (idx + 1);
        chip.appendChild(chipLabel);
        const chipX = document.createElement('span');
        chipX.textContent = ' \u00d7';
        chipX.style.cssText = 'opacity:0.4;margin-left:4px;cursor:pointer;';
        chipX.addEventListener('click', (ev) => {
          ev.stopPropagation();
          groups.splice(idx, 1);
          fetch(API_BASE + '/api/presets/groups', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ groups }),
          }).then(() => _loadGroupPresets());
        });
        chip.appendChild(chipX);
        chip.title = (g.participants || []).map(p => p.characterName || p.modelDisplay || '?').join(', ');
        chip.addEventListener('click', async () => {
          // Load preset participants
          const [models, chars] = await Promise.all([_getModels(), _getCharacterList()]);
          _groupParticipants.length = 0;
          (g.participants || []).forEach(p => {
            const model = models.find(m => m.mid === p.modelId) || models[0];
            const entry = { model: model || null, character: null };
            if (p.characterId) {
              entry.character = chars.find(c => c.id === p.characterId) || null;
            }
            if (entry.model) _groupParticipants.push(entry);
          });
          _mode = g.mode || 'parallel';
          _render();
        });
        // Long-press / right-click to delete
        chip.addEventListener('contextmenu', async (e) => {
          e.preventDefault();
          if (await window.styledConfirm('Delete preset "' + (g.name || 'Group') + '"?', { confirmText: 'Delete', danger: true })) {
            groups.splice(idx, 1);
            fetch(API_BASE + '/api/presets/groups', {
              method: 'POST', credentials: 'same-origin',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ groups }),
            }).then(() => _loadGroupPresets());
          }
        });
        presetsDiv.appendChild(chip);
      });
    } catch (e) { console.warn('[group] Failed to load presets:', e); }
  }
  // Restore button text when switching away from Group tab
  document.querySelectorAll('.preset-tab[data-chartab]').forEach(tab => {
    if (tab.dataset.chartab !== 'group') {
      tab.addEventListener('click', () => {
        if (startBtn) startBtn.textContent = 'Start';
      });
    }
  });
}

async function _getCharacterList() {
  // Built-in characters from PROMPT_TEMPLATES
  const chars = PROMPT_TEMPLATES.filter(t => t.isCharacter).map(t => ({
    id: t.id, name: t.name, prompt: t.prompt,
  }));
  // Load user templates and wait for them before returning.
  // The endpoint returns a JSON array directly (not {templates:[...]}).
  // All user templates are personas by definition — no isCharacter filter needed.
  try {
    const r = await fetch(API_BASE + '/api/presets/templates', { credentials: 'same-origin' });
    const data = await r.json();
    const templates = Array.isArray(data) ? data : (data.templates || []);

    templates.forEach(t => {
      if (t.id && t.name && !chars.find(c => c.id === t.id)) {
        chars.push({ id: t.id, name: t.name, prompt: t.system_prompt || t.prompt || '' });
      }
    });
  } catch (e) {}

  // Also merge in-memory templates from presets.js — these may include
  // newly created characters whose async save-to-API hasn't completed yet.
  const memTemplates = getUserTemplates();

  if (Array.isArray(memTemplates)) {
    memTemplates.forEach(t => {
      if (t.id && t.name && !chars.find(c => c.id === t.id)) {
        chars.push({ id: t.id, name: t.name, prompt: t.system_prompt || t.prompt || '' });
      }
    });
  }

  return chars;
}

export function isActive() { return _active; }
export function setActive(v) { _active = v; }
export function getMode() { return _mode; }
export function setMode(m) { _mode = m; }

// ── Model Picker ─────────────────────────────────────

export async function showModelPicker() {
  return new Promise((resolve) => {
    const overlay = document.createElement('div');
    overlay.className = 'modal';
    overlay.id = 'group-model-picker';

    const content = document.createElement('div');
    content.className = 'modal-content';
    content.style.width = 'min(480px, 92vw)';

    // Header
    const header = document.createElement('div');
    header.className = 'modal-header';
    header.innerHTML = '<h4>Group Chat — Select Models</h4>';
    const closeBtn = document.createElement('button');
    closeBtn.className = 'close-btn';
    closeBtn.innerHTML = '&#x2716;';
    closeBtn.addEventListener('click', () => { overlay.remove(); resolve(null); });
    header.appendChild(closeBtn);

    // Body
    const body = document.createElement('div');
    body.className = 'modal-body';

    // Mode toggle
    const modeRow = document.createElement('div');
    modeRow.style.cssText = 'display:flex;gap:8px;margin-bottom:10px;align-items:center;font-size:12px;';
    modeRow.innerHTML = `
      <label style="display:flex;align-items:center;gap:4px;cursor:pointer;">
        <input type="radio" name="group-mode" value="parallel" ${_mode === 'parallel' ? 'checked' : ''}> All respond
      </label>
      <label style="display:flex;align-items:center;gap:4px;cursor:pointer;">
        <input type="radio" name="group-mode" value="round-robin" ${_mode === 'round-robin' ? 'checked' : ''}> Round-robin
      </label>
    `;
    body.appendChild(modeRow);

    // Search
    const search = document.createElement('input');
    search.type = 'text';
    search.placeholder = 'Filter models…';
    search.className = 'memory-search-input';
    search.style.marginBottom = '8px';
    body.appendChild(search);

    // Model list
    const list = document.createElement('div');
    list.style.cssText = 'max-height:300px;overflow-y:auto;display:flex;flex-direction:column;gap:2px;';
    body.appendChild(list);

    // Selected count + start button
    const footer = document.createElement('div');
    footer.style.cssText = 'display:flex;align-items:center;justify-content:space-between;margin-top:10px;';
    footer.innerHTML = `
      <span id="group-selected-count" style="font-size:11px;opacity:0.5;">0 selected</span>
      <button id="group-start-btn" class="btn-primary" disabled style="padding:6px 16px;font-size:12px;">Start Group Chat</button>
    `;
    body.appendChild(footer);

    content.appendChild(header);
    content.appendChild(body);
    overlay.appendChild(content);
    overlay.style.display = 'flex';
    document.body.appendChild(overlay);

    // Get all available models — try cached first, fetch if empty
    const selected = new Set();
    let _cachedModels = null;
    async function getAllModels() {
      if (_cachedModels) return _cachedModels;
      let items = (window.modelsModule && window.modelsModule.getCachedItems) ? window.modelsModule.getCachedItems() : [];
      // Fallback: fetch from API if cache is empty
      if (!items || items.length === 0) {
        try {
          const res = await fetch(API_BASE + '/api/models', { credentials: 'same-origin' });
          const data = await res.json();
          items = data.items || [];
        } catch (e) { console.warn('[group] Failed to fetch models:', e); }
      }
      const result = [];
      const seen = new Set();
      items.forEach(item => {
        if (item.offline) return;
        (item.models || []).concat(item.models_extra || []).forEach((mid, i) => {
          if (seen.has(mid)) return;
          seen.add(mid);
          const display = ((item.models_display || []).concat(item.models_extra_display || []))[i] || mid;
          result.push({ mid, display: display.split('/').pop(), url: item.url, endpointId: item.endpoint_id, epName: item.endpoint_name || '' });
        });
      });
      _cachedModels = sortModelObjects(result);
      return _cachedModels;
    }

    async function render(filter) {
      list.innerHTML = '<div style="opacity:0.4;padding:8px;font-size:12px;">Loading models…</div>';
      const all = await getAllModels();
      const q = (filter || '').toLowerCase();
      all.forEach(m => {
        if (q && !m.mid.toLowerCase().includes(q) && !m.display.toLowerCase().includes(q) && !m.epName.toLowerCase().includes(q)) return;
        const row = document.createElement('div');
        row.className = 'memory-item';
        row.style.cssText = 'padding:6px 8px;cursor:pointer;' + (selected.has(m.mid) ? 'background:color-mix(in srgb, var(--accent, var(--red)) 12%, transparent);' : '');
        const logo = providerLogo(m.mid);
        row.innerHTML = `
          <input type="checkbox" ${selected.has(m.mid) ? 'checked' : ''} style="margin-right:6px;">
          ${logo ? '<span style="opacity:0.5;margin-right:4px;">' + logo + '</span>' : ''}
          <span style="flex:1;font-size:12px;">${uiModule.esc(m.display)}</span>
          <span style="font-size:10px;opacity:0.3;">${uiModule.esc(m.epName)}</span>
        `;
        row.addEventListener('click', (e) => {
          if (e.target.tagName === 'INPUT') return;
          const cb = row.querySelector('input[type=checkbox]');
          cb.checked = !cb.checked;
          cb.dispatchEvent(new Event('change'));
        });
        row.querySelector('input').addEventListener('change', (e) => {
          if (e.target.checked) {
            if (selected.size >= 8) { e.target.checked = false; uiModule.showToast('Max 8 models'); return; }
            selected.add(m.mid);
          } else {
            selected.delete(m.mid);
          }
          document.getElementById('group-selected-count').textContent = selected.size + ' selected';
          document.getElementById('group-start-btn').disabled = selected.size < 2;
          row.style.background = selected.has(m.mid) ? 'color-mix(in srgb, var(--accent, var(--red)) 12%, transparent)' : '';
        });
        list.appendChild(row);
      });
    }

    search.addEventListener('input', () => render(search.value));
    render();

    // Mode toggle
    modeRow.querySelectorAll('input[name=group-mode]').forEach(r => {
      r.addEventListener('change', () => { _mode = r.value; });
    });

    // Start button
    document.getElementById('group-start-btn').addEventListener('click', async () => {
      const all = await getAllModels();
      const picked = all.filter(m => selected.has(m.mid));

      // Step 2: Character assignment
      body.replaceChildren();
      const stepTitle = document.createElement('div');
      stepTitle.style.cssText = 'font-size:12px;opacity:0.5;margin-bottom:8px;';
      stepTitle.textContent = 'Assign characters (optional)';
      body.appendChild(stepTitle);

      // Build character options
      const characters = await _getCharacterList();
      const assignments = {}; // mid -> {characterId, characterName, characterPrompt}

      for (const m of picked) {
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid var(--border);';
        const logo = providerLogo(m.mid);
        row.innerHTML = `
          ${logo ? '<span style="opacity:0.5;">' + logo + '</span>' : ''}
          <span style="flex:1;font-size:12px;font-weight:500;">${uiModule.esc(m.display)}</span>
        `;
        const sel = document.createElement('select');
        sel.style.cssText = 'font-size:11px;padding:3px 6px;border-radius:4px;border:1px solid var(--border);background:var(--bg);color:var(--fg);max-width:140px;';
        let optsHtml = '<option value="">No character</option>';
        characters.forEach(c => {
          optsHtml += `<option value="${c.id}">${uiModule.esc(c.name)}</option>`;
        });
        sel.innerHTML = optsHtml;
        sel.addEventListener('change', () => {
          if (sel.value) {
            const ch = characters.find(c => c.id === sel.value);
            assignments[m.mid] = { characterId: ch.id, characterName: ch.name, characterPrompt: ch.prompt };
          } else {
            delete assignments[m.mid];
          }
        });
        row.appendChild(sel);
        body.appendChild(row);
      }

      // Go button
      const goBtn = document.createElement('button');
      goBtn.className = 'btn-primary';
      goBtn.style.cssText = 'margin-top:10px;padding:6px 16px;font-size:12px;width:100%;';
      goBtn.textContent = 'Start Group Chat';
      goBtn.addEventListener('click', () => {
        // Attach character info to picked models
        picked.forEach(m => {
          if (assignments[m.mid]) {
            m.character = assignments[m.mid];
          }
        });
        overlay.remove();
        resolve(picked);
      });
      body.appendChild(goBtn);
    });

    // Click outside to close
    overlay.addEventListener('click', (e) => { if (e.target === overlay) { overlay.remove(); resolve(null); } });
    search.focus();
  });
}

// ── Start / Stop ─────────────────────────────────────

export async function startGroup(models, parentSessionId) {
  _abortLocalSubscribers();
  _models = models;
  _active = true;
  _roundRobinIdx = 0;
  _activeTurnId = null;
  _lastEventId = 0;
  _streaming = false;
  _activeBubbles = new Map();
  _participantSessions = [];

  // Create a real parent session for persistence
  const groupName = '[GRP] ' + models.map(m => m._groupName || m.character?.characterName || m.display).join(', ');
  try {
    const pfd = new FormData();
    pfd.append('name', groupName);
    pfd.append('endpoint_url', models[0].url);
    pfd.append('model', models[0].mid);
    pfd.append('skip_validation', 'true');
    if (models[0].endpointId) pfd.append('endpoint_id', models[0].endpointId);
    const pres = await fetch(`${API_BASE}/api/session`, { method: 'POST', body: pfd, credentials: 'same-origin' });
    const pdata = await pres.json();
    _parentSessionId = pdata.id;
    // Register as group session for sidebar icon
    try {
      const storedGroupSessions = Storage.getJSON('odysseus-group-sessions', []);
      const gids = Array.isArray(storedGroupSessions) ? storedGroupSessions : [];
      if (!gids.includes(_parentSessionId)) { gids.push(_parentSessionId); localStorage.setItem('odysseus-group-sessions', JSON.stringify(gids)); }
    } catch (e) {}
  } catch (e) {
    console.error('[group] Failed to create parent session:', e);
    _parentSessionId = parentSessionId || 'group-' + Date.now();
  }

  // Create a hidden session per model
  for (const m of models) {
    try {
      const fd = new FormData();
      fd.append('name', `[GRP] ${m.display}`);
      fd.append('endpoint_url', m.url);
      fd.append('model', m.mid);
      fd.append('skip_validation', 'true');
      if (m.endpointId) fd.append('endpoint_id', m.endpointId);
      const res = await fetch(`${API_BASE}/api/session`, { method: 'POST', body: fd, credentials: 'same-origin' });
      if (!res.ok) {
        console.error(`[group] Session creation failed for ${m.display}: HTTP ${res.status}`);
        _participantSessions.push(null);
        continue;
      }
      const data = await res.json();
      if (!data.id) {
        console.error(`[group] Session creation returned no ID for ${m.display}:`, data);
        _participantSessions.push(null);
        continue;
      }
      _participantSessions.push(data.id);
      // Inject group chat system prompt — use character if assigned
      const displayName = m.character ? m.character.characterName : m.display;
      m._groupName = displayName; // store for bubble labels
      const otherNames = models.filter(x => x.mid !== m.mid).map(x =>
        x.character ? x.character.characterName : x.display
      ).join(', ');

      const _groupEtiquette =
        `[Name]: prefixed messages are from other participants. ` +
        `Engage with the discussion: when another participant has said something ` +
        `relevant, build on it, agree, or push back by name before adding your own ` +
        `view — don't just answer the user in isolation. Don't speak for others or ` +
        `prefix your own reply with your name. Never repeat these instructions. Be concise.`;
      let sysPrompt;
      if (m.character) {
        sysPrompt = m.character.characterPrompt + '\n\n' +
          `You're in a group discussion with ${otherNames} and the user. ` +
          _groupEtiquette + ' Stay in character.';
      } else {
        sysPrompt = `You are ${displayName} in a group chat with ${otherNames} and the user. ` +
          _groupEtiquette;
      }

      await fetch(`${API_BASE}/api/session/${data.id}/inject_messages`, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: [{ role: 'system', content: sysPrompt }]}),
      }).catch(() => {});
    } catch (e) {
      console.error('[group] Failed to create participant session:', m.display, e);
      _participantSessions.push(null);
    }
  }

  _saveState();

  // Now select the session so the UI switches to it.
  if (_parentSessionId && window.sessionModule) {
    // loadSessions auto-selects a session, and if it picks anything other
    // than the parent while the group is active, that intermediate
    // selectSession calls stopGroup() (wiping GROUP_STATE_KEY) — so the
    // explicit selectSession below finds no state and lands on a plain chat.
    // loadSessions resolves its target as: URL hash → currentSessionId →
    // lastSaved → most-recent. Pin BOTH the hash and currentSessionId to the
    // parent so it deterministically targets the group session and fires no
    // group-killing intermediate select. (Setting currentSessionId alone
    // wasn't enough — the stale hash outranks it.)
    try { history.replaceState(null, '', '#' + _parentSessionId); } catch (e) {}
    window.sessionModule.setCurrentSessionId(_parentSessionId);
    await window.sessionModule.loadSessions();
    await window.sessionModule.selectSession(_parentSessionId);
  }
}

function _syncStreamingUi(streaming) {
  const sendBtn = document.querySelector('.send-btn');
  if (!sendBtn) return;
  if (streaming) {
    sendBtn.dataset.mode = 'streaming';
    sendBtn.title = 'Stop generation';
    if (window._odysseusBtnIcons?.stop) {
      sendBtn.innerHTML = window._odysseusBtnIcons.stop;
    }
  } else if (sendBtn.dataset.mode === 'streaming') {
    sendBtn.dataset.mode = 'idle';
    sendBtn.title = 'Send to group';
    if (window._odysseusBtnIcons?.send) {
      sendBtn.innerHTML = window._odysseusBtnIcons.send;
    }
  }
}

function _abortLocalSubscribers() {
  _subscriberEpoch += 1;
  _abortControllers.forEach(ac => { if (ac) ac.abort(); });
  _abortControllers = [];
  _streaming = false;
  _syncStreamingUi(false);
}

/**
 * Detach browser SSE readers when navigating away or switching presets.
 * NEVER sends POST /cancel — server-owned execution continues running and can
 * be reconnected when returning to this group session.
 */
export function detachGroup() {
  const hadParent = _parentSessionId;
  const wasActive = _active;
  _abortLocalSubscribers();
  if (hadParent && wasActive) {
    _saveState();
  }
  _active = false;
  _activeTurnId = null;
  _lastEventId = 0;
  _activeBubbles = new Map();
}

/**
 * Deactivate group mode in this browser tab without cancelling any server-owned
 * group execution. Only cancelTurn() sends POST /api/group/turns/{id}/cancel.
 */
export function stopGroup() {
  const oldParent = _parentSessionId;
  _abortLocalSubscribers();
  _active = false;
  _models = [];
  _participantSessions = [];
  _activeTurnId = null;
  _lastEventId = 0;
  _activeBubbles = new Map();
  localStorage.removeItem(GROUP_STATE_KEY);
  if (oldParent) {
    _removeSessionState(oldParent);
  }
}

/**
 * Explicitly cancel the active server-owned group turn.
 * This is the ONLY function in group.js permitted to call POST /cancel.
 */
export async function cancelTurn(turnId = _activeTurnId) {
  const tid = turnId || _activeTurnId;
  _abortLocalSubscribers();
  _activeTurnId = null;
  _lastEventId = 0;
  if (_active) {
    _saveState();
  }
  if (!tid) return false;
  try {
    const resp = await fetch(`${API_BASE}/api/group/turns/${encodeURIComponent(tid)}/cancel`, {
      method: 'POST',
      credentials: 'same-origin',
    });
    return resp.ok;
  } catch (e) {
    return false;
  }
}

export function isStreaming() { return _streaming; }
export function getActiveTurnId() { return _activeTurnId; }

// ── Send Message ─────────────────────────────────────

export async function sendMessage(msg) {
  if (!_active || !_models.length) return;

  const box = document.getElementById('chat-history');
  if (!box) return;

  // Save user message to parent session for persistence
  if (_parentSessionId) {
    fetch(`${API_BASE}/api/session/${encodeURIComponent(_parentSessionId)}/inject_messages`, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ messages: [{ role: 'user', content: msg }] }),
    }).catch(() => {});
  }

  await _sendServerTurn(msg, box);
}

function _ensureParticipantBubble(participantId, bubbles, box, turnId = _activeTurnId) {
  let wrap = bubbles.get(participantId);
  if (wrap && wrap.isConnected && (!turnId || wrap.dataset.groupTurnId === String(turnId))) {
    return wrap;
  }
  if (box && turnId && participantId) {
    const existing = Array.from(box.querySelectorAll('.msg-group')).find(
      (el) => el.dataset.groupTurnId === String(turnId)
        && el.dataset.groupParticipantId === String(participantId),
    );
    if (existing) {
      bubbles.set(participantId, existing);
      return existing;
    }
  }
  const idx = Number(String(participantId || '').replace(/^p/, ''));
  const model = _models[idx];
  if (!model || !box) return null;
  wrap = _createGroupBubble(model, box);
  if (turnId) wrap.dataset.groupTurnId = String(turnId);
  if (participantId) wrap.dataset.groupParticipantId = String(participantId);
  bubbles.set(participantId, wrap);
  uiModule.scrollHistory();
  return wrap;
}

function _hasApprovalCard(box, approvalId) {
  if (!box || !approvalId) return false;
  const target = String(approvalId);
  return Array.from(box.querySelectorAll('.agent-tool-approval')).some(
    (el) => el.dataset.approvalId === target,
  );
}

function _hasUnresolvedApprovals(box, turnId = null) {
  if (!box) return false;
  if (!turnId) {
    return Boolean(box.querySelector('.agent-tool-approval button:not(:disabled)'));
  }
  const target = String(turnId);
  return Array.from(box.querySelectorAll('.msg-group')).some(
    (el) => el.dataset.groupTurnId === target
      && Boolean(el.querySelector('.agent-tool-approval button:not(:disabled)')),
  );
}

function _applyGroupEvent(ev, bubbles, box, { allowParentPersist = true, turnId = null } = {}) {
  if (!ev || typeof ev !== 'object') return;
  const bubbleTurnId = ev.turn_id || turnId || _activeTurnId;
  if (ev.event === 'participant_started') {
    _ensureParticipantBubble(ev.participant_id, bubbles, box, bubbleTurnId);
  } else if (ev.event === 'participant_completed') {
    const wrap = _ensureParticipantBubble(ev.participant_id, bubbles, box, bubbleTurnId);
    const idx = Number(String(ev.participant_id || '').replace(/^p/, ''));
    const model = _models[idx];
    if (wrap) {
      if (wrap._spinner) { wrap._spinner.destroy(); delete wrap._spinner; }
      if (wrap.dataset.groupCompleted === '1') return;
      wrap.dataset.groupCompleted = '1';
      const bodyEl = wrap.querySelector('.body');
      const text = String(ev.content || '');
      wrap.dataset.raw = text;
      if (model) wrap.dataset.groupModel = model.mid;
      if (bodyEl) {
        if (text) {
          const replyEl = document.createElement('div');
          replyEl.className = 'group-reply-text';
          replyEl.innerHTML = markdownModule.processWithThinking(
            markdownModule.squashOutsideCode(text)
          );
          const firstApproval = bodyEl.querySelector('.agent-tool-approval');
          if (firstApproval) {
            bodyEl.insertBefore(replyEl, firstApproval);
          } else {
            bodyEl.appendChild(replyEl);
          }
          if (window.hljs) wrap.querySelectorAll('pre code').forEach(b => window.hljs.highlightElement(b));
          if (markdownModule.renderMermaid) markdownModule.renderMermaid(wrap);
          wrap.appendChild(chatRenderer.createMsgFooter(wrap));
        } else if (!bodyEl.querySelector('.agent-tool-approval, .agent-tool-event, .agent-tool-output, img')) {
          const emptyEl = document.createElement('i');
          emptyEl.style.opacity = '0.5';
          emptyEl.textContent = '[No response]';
          bodyEl.appendChild(emptyEl);
        }
      }
      if (allowParentPersist && text && _parentSessionId && model) {
        const gName = model._groupName || model.display;
        fetch(`${API_BASE}/api/session/${encodeURIComponent(_parentSessionId)}/inject_messages`, {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ messages: [{
            role: 'assistant', content: text,
            metadata: { group_model: gName, model: model.mid }
          }]}),
        }).catch(() => {});
      }
      uiModule.scrollHistory();
    }
  } else if (ev.event === 'tool_start') {
    const wrap = _ensureParticipantBubble(ev.participant_id, bubbles, box, bubbleTurnId);
    const bodyEl = wrap?.querySelector('.body');
    if (bodyEl) {
      const toolDiv = document.createElement('div');
      toolDiv.className = 'agent-tool-event';
      toolDiv.style.cssText = 'font-size:11px;opacity:0.6;padding:2px 0;font-family:monospace;';
      const cmd = ev.command ? `: ${String(ev.command).substring(0, 60)}` : '';
      toolDiv.textContent = `[tool] ${ev.tool || 'tool'}${cmd}`;
      bodyEl.appendChild(toolDiv);
      uiModule.scrollHistory();
    }
  } else if (ev.event === 'tool_output') {
    const wrap = _ensureParticipantBubble(ev.participant_id, bubbles, box, bubbleTurnId);
    const bodyEl = wrap?.querySelector('.body');
    if (bodyEl) {
      const outDiv = document.createElement('div');
      outDiv.className = 'agent-tool-output';
      outDiv.style.cssText = 'font-size:10px;opacity:0.5;padding:2px 0;font-family:monospace;max-height:60px;overflow:hidden;';
      outDiv.textContent = String(ev.output || '').substring(0, 200);
      bodyEl.appendChild(outDiv);
      uiModule.scrollHistory();
    }
  } else if (ev.event === 'approval_required') {
    if (ev.approval_id && _hasApprovalCard(box, ev.approval_id)) return;
    const wrap = _ensureParticipantBubble(ev.participant_id, bubbles, box, bubbleTurnId);
    if (wrap) {
      const aprDiv = document.createElement('div');
      aprDiv.className = 'agent-tool-approval';
      if (ev.approval_id) aprDiv.dataset.approvalId = String(ev.approval_id);
      aprDiv.style.cssText = 'font-size:11px;color:var(--warn, var(--color-error));padding:6px 8px;margin:4px 0;border:1px solid var(--border);border-radius:6px;background:var(--card, transparent);';
      const labelEl = document.createElement('div');
      labelEl.style.cssText = 'font-style:italic;';
      labelEl.textContent = `[Approval required] ${ev.tool || 'tool'}${ev.reason ? ` — ${ev.reason}` : ''}`;
      aprDiv.appendChild(labelEl);
      if (ev.content) {
        const contentEl = document.createElement('div');
        contentEl.className = 'ask-user-option-desc';
        contentEl.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere;margin-top:4px;';
        contentEl.textContent = String(ev.content);
        aprDiv.appendChild(contentEl);
      }
      if (ev.approval_id && ev.session_id) {
        const actionsEl = document.createElement('div');
        actionsEl.style.cssText = 'display:flex;gap:8px;margin-top:6px;';
        const statusEl = document.createElement('div');
        statusEl.style.cssText = 'font-size:10px;opacity:0.8;margin-top:4px;';
        const approveBtn = document.createElement('button');
        approveBtn.type = 'button';
        approveBtn.textContent = 'Allow once';
        const denyBtn = document.createElement('button');
        denyBtn.type = 'button';
        denyBtn.textContent = 'Deny';
        const submitDecision = async (decision) => {
          approveBtn.disabled = true;
          denyBtn.disabled = true;
          statusEl.textContent = decision === 'deny' ? 'Denying...' : 'Approving...';
          try {
            const fd = new FormData();
            fd.append('message', '');
            fd.append('session', String(ev.session_id));
            fd.append('tool_approval_id', String(ev.approval_id));
            fd.append('tool_approval_decision', decision);
            const resp = await fetch(`${API_BASE}/api/chat_stream`, {
              method: 'POST',
              body: fd,
              credentials: 'same-origin',
            });
            if (!resp.ok) {
              const errText = await resp.text().catch(() => '');
              statusEl.textContent = `Decision failed (HTTP ${resp.status})${errText ? `: ${errText.substring(0, 120)}` : ''}`;
              if (resp.status >= 500) {
                approveBtn.disabled = false;
                denyBtn.disabled = false;
              }
              return;
            }
            statusEl.textContent = decision === 'deny' ? 'Denied.' : 'Approved (running)...';
            const reader = resp.body?.getReader?.();
            if (reader) {
              const decoder = new TextDecoder();
              let buf = '';
              let out = '';
              while (true) {
                const { value, done } = await reader.read();
                if (done) break;
                buf += decoder.decode(value, { stream: true });
                const lines = buf.split('\n');
                buf = lines.pop() || '';
                for (const line of lines) {
                  if (!line.startsWith('data: ') || line === 'data: [DONE]') continue;
                  try {
                    const data = JSON.parse(line.slice(6));
                    if (typeof data.delta === 'string') out += data.delta;
                    else if (typeof data.token === 'string') out += data.token;
                    else if (typeof data.content === 'string') out = data.content;
                  } catch { /* ignore malformed frame */ }
                }
              }
              if (out) {
                const resDiv = document.createElement('div');
                resDiv.style.cssText = 'color:var(--fg);font-style:normal;margin-top:4px;white-space:pre-wrap;';
                resDiv.textContent = out;
                aprDiv.appendChild(resDiv);
              }
              if (decision !== 'deny') statusEl.textContent = 'Approved.';
            }
          } catch (err) {
            statusEl.textContent = `Decision error: ${err?.message || 'network failure'}`;
            approveBtn.disabled = false;
            denyBtn.disabled = false;
          }
          uiModule.scrollHistory();
        };
        approveBtn.addEventListener('click', () => submitDecision('approve'));
        denyBtn.addEventListener('click', () => submitDecision('deny'));
        actionsEl.appendChild(approveBtn);
        actionsEl.appendChild(denyBtn);
        aprDiv.appendChild(actionsEl);
        aprDiv.appendChild(statusEl);
      }
      // Beside the message, because the finished answer replaces its body.
      wrap.appendChild(aprDiv);
      uiModule.scrollHistory();
    }
  } else if (ev.event === 'tools_undecided') {
    const chatBox = document.getElementById('chat-history');
    if (chatBox) {
      import('./settings/integrations/undecidedNotice.js').then((m) => m.showUndecidedNotice(chatBox, ev));
    }
  } else if (ev.event === 'generated_image' && ev.url) {
    const json = ev;
    const wrap = _ensureParticipantBubble(ev.participant_id, bubbles, box, bubbleTurnId);
    const bodyEl = wrap?.querySelector('.body');
    const safeImageUrl = chatRenderer.safeDisplayImageSrc(json.url);
    if (bodyEl && safeImageUrl) {
      const img = document.createElement('img');
      img.src = safeImageUrl;
      img.style.cssText = 'max-width:100%;border-radius:8px;margin:8px 0;';
      img.loading = 'lazy';
      bodyEl.appendChild(img);
      uiModule.scrollHistory();
    }
  } else if (ev.event === 'participant_failed') {
    const wrap = _ensureParticipantBubble(ev.participant_id, bubbles, box, bubbleTurnId);
    if (wrap) {
      if (wrap._spinner) { wrap._spinner.destroy(); delete wrap._spinner; }
      const bodyEl = wrap.querySelector('.body');
      if (bodyEl) {
        bodyEl.innerHTML = `<i style="opacity:0.6;">[Error: ${uiModule.esc(ev.error || 'failed')}]</i>`;
      }
      uiModule.scrollHistory();
    }
  } else if (ev.event === 'round_completed' || ev.event === 'round_cancelled' || ev.event === 'round_interrupted') {
    if (ev.event === 'round_interrupted') uiModule?.showError?.(ev.error);
    bubbles.forEach((wrap) => {
      if (wrap._spinner) { wrap._spinner.destroy(); delete wrap._spinner; }
    });
  }
}

async function _readSseStream(res, { ac, epoch, streamParentSessionId, bubbles, box, allowParentPersist, turnId = null }) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let currentEventId = 0;
  let sawTerminal = false;
  const isStale = () => (
    ac.signal.aborted
    || !_active
    || epoch !== _subscriberEpoch
    || _parentSessionId !== streamParentSessionId
  );
  while (true) {
    if (isStale()) {
      try { await reader.cancel(); } catch (_) {}
      break;
    }
    const { done, value } = await reader.read();
    if (done) break;
    if (isStale()) {
      try { await reader.cancel(); } catch (_) {}
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop();
    for (const line of lines) {
      if (isStale()) break;
      if (line.startsWith('id: ')) {
        const rawId = line.slice(4).trim();
        if (/^\d+$/.test(rawId)) {
          currentEventId = Number(rawId);
        }
        continue;
      }
      if (!line.startsWith('data: ')) continue;
      const frameEventId = currentEventId;
      currentEventId = 0;
      let ev;
      try { ev = JSON.parse(line.slice(6)); } catch { continue; }
      if (frameEventId > _lastEventId) {
        _lastEventId = frameEventId;
        _saveState();
      }
      if (ev.turn_id && !_activeTurnId && _parentSessionId === streamParentSessionId) {
        _activeTurnId = ev.turn_id;
        _saveState();
      }
      if (ev.event === 'round_completed' || ev.event === 'round_cancelled' || ev.event === 'round_interrupted') {
        sawTerminal = true;
      }
      _applyGroupEvent(ev, bubbles, box, {
        allowParentPersist,
        turnId: ev.turn_id || turnId || _activeTurnId,
      });
    }
  }
  return sawTerminal;
}

async function _sendServerTurn(msg, box) {
  const participants = _models.map((m, i) => ({
    participant_id: `p${i}`,
    session_id: _participantSessions[i] || '',
    display_name: m._groupName || (m.character ? m.character.characterName : chatRenderer.shortModel(m.mid)),
    model: m.mid || '',
  })).filter(p => p.session_id);
  if (!participants.length) return;

  // Detach any prior local subscriber without cancelling the server-owned turn.
  _abortLocalSubscribers();

  const ac = new AbortController();
  const epoch = _subscriberEpoch;
  const streamParentSessionId = _parentSessionId;
  _abortControllers = [ac];
  const bubbles = new Map();
  _activeBubbles = bubbles;
  _activeTurnId = null;
  _lastEventId = 0;
  _streaming = true;
  _syncStreamingUi(true);

  const isStale = () => (
    ac.signal.aborted
    || !_active
    || epoch !== _subscriberEpoch
    || _parentSessionId !== streamParentSessionId
  );

  try {
    const bashToggle = document.getElementById('bash-toggle');
    const webToggle = document.getElementById('web-toggle');
    const turnPayload = {
      participants,
      message: msg,
      mode: _mode === 'parallel' ? 'parallel' : 'round_robin',
      shuffle: _mode !== 'parallel',
    };
    if (bashToggle) turnPayload.allow_bash = !!bashToggle.checked;
    if (webToggle) {
      turnPayload.allow_web_search = !!webToggle.checked;
      if (webToggle.checked) turnPayload.use_web = true;
    }
    const res = await fetch(`${API_BASE}/api/group/turns`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(turnPayload),
      signal: ac.signal,
    });
    if (isStale()) return;
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const headerTurnId = res.headers.get('X-Group-Turn-Id');
    if (headerTurnId && !isStale()) {
      _activeTurnId = headerTurnId;
      _saveState();
    }
    const sawTerminal = await _readSseStream(res, {
      ac,
      epoch,
      streamParentSessionId,
      bubbles,
      box,
      allowParentPersist: true,
      turnId: _activeTurnId,
    });
    if (sawTerminal && !isStale()) {
      if (!_hasUnresolvedApprovals(box, _activeTurnId)) {
        _activeTurnId = null;
        _lastEventId = 0;
      }
      _saveState();
    }
  } catch (e) {
    if (e?.name !== 'AbortError' && !isStale()) {
      console.warn('[group] server turn failed:', e);
      uiModule?.showError?.(`Group turn failed: ${e?.message || e}`);
    }
  } finally {
    if (_abortControllers.includes(ac)) {
      _abortControllers = [];
      _streaming = false;
      _syncStreamingUi(false);
    }
  }
}

export async function reconnectTurn() {
  if (!_active || !_activeTurnId) return false;
  const turnId = _activeTurnId;
  const streamParentSessionId = _parentSessionId;
  const box = document.getElementById('chat-history');
  if (!box) return false;

  _abortLocalSubscribers();
  const ac = new AbortController();
  const epoch = _subscriberEpoch;
  _abortControllers = [ac];

  const isStale = () => (
    ac.signal.aborted
    || !_active
    || epoch !== _subscriberEpoch
    || _parentSessionId !== streamParentSessionId
    || _activeTurnId !== turnId
  );

  const hasRenderedTurn = Array.from(box.querySelectorAll('.msg-group')).some(
    (el) => el.dataset.groupTurnId === String(turnId),
  );
  const resumeCursor = hasRenderedTurn ? _lastEventId : 0;

  try {
    const res = await fetch(
      `${API_BASE}/api/group/turns/${encodeURIComponent(turnId)}/resume?last_event_id=${resumeCursor}`,
      { credentials: 'same-origin', signal: ac.signal },
    );
    if (isStale()) return false;
    if (!res.ok) {
      if (res.status === 404 || res.status === 410) {
        _activeTurnId = null;
        _lastEventId = 0;
        _saveState();
      }
      return false;
    }
    const snap = await res.json();
    if (isStale()) return false;

    const bubbles = hasRenderedTurn ? _activeBubbles : new Map();
    _activeBubbles = bubbles;
    for (const item of (snap.events || [])) {
      if (item && typeof item.id === 'number' && item.id > _lastEventId) {
        _lastEventId = item.id;
      }
      if (item && item.data) {
        _applyGroupEvent(item.data, bubbles, box, {
          allowParentPersist: false,
          turnId,
        });
      }
    }
    const pendingApprovals = Array.isArray(snap.pending_approvals) ? snap.pending_approvals : [];
    for (const apr of pendingApprovals) {
      _applyGroupEvent({ ...apr, event: 'approval_required' }, bubbles, box, {
        allowParentPersist: false,
        turnId,
      });
    }

    if (snap.finished) {
      if (pendingApprovals.length === 0) {
        _activeTurnId = null;
        _lastEventId = 0;
      }
      _saveState();
      return true;
    }

    _streaming = true;
    _syncStreamingUi(true);
    _saveState();
    const streamRes = await fetch(
      `${API_BASE}/api/group/turns/${encodeURIComponent(turnId)}/stream?last_event_id=${_lastEventId}`,
      { credentials: 'same-origin', signal: ac.signal },
    );
    if (isStale()) return false;
    if (!streamRes.ok) return false;
    const sawTerminal = await _readSseStream(streamRes, {
      ac,
      epoch,
      streamParentSessionId,
      bubbles,
      box,
      allowParentPersist: false,
      turnId,
    });
    if (sawTerminal && !isStale()) {
      if (!_hasUnresolvedApprovals(box, turnId)) {
        _activeTurnId = null;
        _lastEventId = 0;
      }
      _saveState();
    }
    return true;
  } catch (e) {
    return false;
  } finally {
    if (_abortControllers.includes(ac)) {
      _abortControllers = [];
      _streaming = false;
      _syncStreamingUi(false);
    }
  }
}

function _createGroupBubble(model, box) {
  const wrap = document.createElement('div');
  wrap.className = 'msg msg-ai msg-group';
  wrap.style.position = 'relative';

  // Role label — use character name if assigned, otherwise model name
  const roleLabel = model._groupName || (model.character ? model.character.characterName : chatRenderer.shortModel(model.mid));
  const roleTs = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  wrap.innerHTML = `<div class="role">${uiModule.esc(roleLabel)} <span class="role-timestamp">${roleTs}</span></div><div class="body"></div>`;
  chatRenderer.applyModelColor(wrap.querySelector('.role'), model.mid);

  // Spinner — identical to chat.js line 3062
  const spinner = spinnerModule.create('Generating response', 'right');
  const bodyDiv = wrap.querySelector('.body');
  bodyDiv.appendChild(spinner.createElement());
  spinner.start();
  wrap._spinner = spinner;

  box.appendChild(wrap);
  return wrap;
}

// ── State Persistence ────────────────────────────────

function _loadSessionStatesMap() {
  try {
    const raw = JSON.parse(localStorage.getItem(GROUP_SESSIONS_STATE_KEY) || '{}');
    return raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
  } catch (e) {
    return {};
  }
}

function _removeSessionState(sessionId) {
  try {
    const map = _loadSessionStatesMap();
    if (sessionId && Object.prototype.hasOwnProperty.call(map, sessionId)) {
      delete map[sessionId];
      localStorage.setItem(GROUP_SESSIONS_STATE_KEY, JSON.stringify(map));
    }
  } catch (e) {}
}

function _saveState() {
  try {
    const state = {
      active: _active,
      mode: _mode,
      models: _models,
      participantSessions: _participantSessions,
      parentSessionId: _parentSessionId,
      roundRobinIdx: _roundRobinIdx,
      activeTurnId: _activeTurnId,
      lastEventId: _lastEventId,
      updatedAt: Date.now(),
    };
    localStorage.setItem(GROUP_STATE_KEY, JSON.stringify(state));
    if (_active && _parentSessionId) {
      const map = _loadSessionStatesMap();
      map[_parentSessionId] = state;
      const entries = Object.entries(map).sort(
        (a, b) => (Number(b[1]?.updatedAt) || 0) - (Number(a[1]?.updatedAt) || 0),
      );
      const pruned = Object.fromEntries(entries.slice(0, _MAX_STORED_GROUP_STATES));
      localStorage.setItem(GROUP_SESSIONS_STATE_KEY, JSON.stringify(pruned));
    }
  } catch (e) {}
}

export function restoreState(sessionId) {
  try {
    const map = _loadSessionStatesMap();
    let s = sessionId ? map[sessionId] : null;
    if (!s) {
      const fallback = JSON.parse(localStorage.getItem(GROUP_STATE_KEY) || 'null');
      if (fallback && fallback.parentSessionId === sessionId) {
        s = fallback;
      }
    }
    if (s && s.active && s.parentSessionId === sessionId) {
      if (_active && _parentSessionId && _parentSessionId !== sessionId) {
        _saveState();
      }
      _abortLocalSubscribers();
      _active = true;
      _mode = s.mode || 'parallel';
      _models = s.models || [];
      _participantSessions = s.participantSessions || [];
      _parentSessionId = s.parentSessionId;
      _roundRobinIdx = s.roundRobinIdx || 0;
      _activeTurnId = s.activeTurnId || null;
      _lastEventId = Number(s.lastEventId) || 0;
      _activeBubbles = new Map();
      return true;
    }
  } catch (e) {}
  return false;
}

export function getModels() { return _models; }
export function getModelCount() { return _models.length; }

const groupModule = {
  init, isActive, setActive, getMode, setMode, showModelPicker,
  startGroup, detachGroup, stopGroup, cancelTurn, reconnectTurn,
  isStreaming, getActiveTurnId,
  sendMessage, restoreState, getModels, getModelCount,
};

export default groupModule;
window.groupModule = groupModule;
