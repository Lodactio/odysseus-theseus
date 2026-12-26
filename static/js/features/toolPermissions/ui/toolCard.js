/** One external tool: what it is, what is decided about it, and the choice. */
import { element } from '../../../shared/ui/heldItemCard.js';
import {
  PLACES, STATES, canBeAllowed, describeCall, effectChoices, exampleArguments, inputsOf, limitableInputs, limitsForForm,
  parseArguments, parseLimit, summaryOf,
} from '../domain/toolPermissions.js';

let nextId = 0;

function labelled(text, control, className = 'tperm-field') {
  const label = element('label', className);
  label.append(element('span', 'tperm-label', text), control);
  return label;
}

function button(text, kind, onClick) {
  const node = element('button', `confirm-btn confirm-btn-${kind}`, text);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}

const CHEVRON = '<svg class="held-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';

/** A button that opens the panel below it. */
function disclosure(node, head, panel, { isOpen = false, onToggle = () => {} } = {}) {
  head.type = 'button';
  head.insertAdjacentHTML('beforeend', CHEVRON);
  const show = (open) => {
    head.setAttribute('aria-expanded', String(open));
    node.classList.toggle('is-open', open);
    panel.hidden = !open;
  };
  show(isOpen);
  head.addEventListener('click', () => { show(panel.hidden); onToggle(!panel.hidden); });
  node.append(head, panel);
  return node;
}

function details(title, isOpen, ...content) {
  const panel = element('div', 'tperm-more-panel');
  panel.append(...content);
  return disclosure(element('div', 'tperm-more'), element('button', 'tperm-more-head', title), panel, { isOpen });
}

/** What the server says. Shown as its claim, and only ever as text. */
function buildClaim(tool) {
  const claim = element('div', 'tperm-claim');
  claim.append(element('div', 'tperm-label', 'The server says'),
    element('div', 'tperm-claim-text', tool.description || 'Nothing about this tool.'));
  const hints = tool.hints || {};
  const says = [hints.readOnlyHint === true && 'only reads', hints.readOnlyHint === false && 'changes things',
    hints.destructiveHint === true && 'can destroy things'].filter(Boolean);
  if (says.length) claim.append(element('div', 'tperm-claim-text', `It says that this tool ${says.join(' and ')}.`));
  const inputs = inputsOf(tool);
  if (inputs.length) {
    const list = element('ul', 'tperm-inputs');
    for (const input of inputs) {
      const kind = [input.type, input.required && 'required'].filter(Boolean).join(', ');
      list.append(element('li', '', `${input.name}${kind ? ` (${kind})` : ''}${input.description ? `: ${input.description}` : ''}`));
    }
    claim.append(details(`Inputs (${inputs.length})`, false, list));
  }
  return claim;
}

/** The choice between Ask, Allow and Deny, with what allowing covers. */
function buildChoice(tool, { save, notify }) {
  const form = element('form', 'tperm-choice');
  const group = `tperm-answer-${nextId += 1}`;

  const effect = element('select', 'settings-select');
  effect.append(new Option('Choose…', ''));
  for (const [value, name] of effectChoices(tool)) effect.append(new Option(name, value));
  effect.value = tool.effect || (tool.least_effect === 'high_impact' ? 'high_impact' : '');

  const answers = element('div', 'tperm-answers');
  answers.setAttribute('role', 'radiogroup');
  answers.setAttribute('aria-label', `What agents may do with ${tool.name}`);
  const radios = {};
  for (const [value, name] of [['ask', 'Ask each time'], ['allowed', 'Allow'], ['denied', 'Deny']]) {
    const radio = element('input');
    Object.assign(radio, { type: 'radio', name: group, value, checked: tool.state === value });
    const label = element('label', 'tperm-answer');
    label.append(radio, element('span', '', name));
    answers.append(label);
    radios[value] = radio;
  }

  const covers = element('fieldset', 'tperm-covers');
  covers.append(element('legend', 'tperm-label', 'Runs without asking in'));
  const places = PLACES.map(([place, name]) => {
    const box = element('input');
    Object.assign(box, { type: 'checkbox', value: place,
      checked: tool.state === 'allowed' ? tool.places.includes(place) : place === 'chats' });
    const label = element('label', 'tperm-answer');
    label.append(box, element('span', '', name));
    covers.append(label);
    return box;
  });
  const { texts, kept } = limitsForForm(tool);
  const limits = limitableInputs(tool).filter((input) => !(input.name in kept)).map((input) => {
    const box = element('textarea', 'settings-input tperm-values');
    Object.assign(box, { rows: 1, placeholder: 'Any value', value: texts[input.name] || '' });
    return { input, box };
  });
  if (limits.length) {
    covers.append(details('Only with these values', limits.some(({ box }) => box.value), element('p', 'tperm-note',
      'One value per line. With any other value it asks.'), ...limits.map(({ input, box }) => labelled(input.name, box))));
  }
  if (Object.keys(kept).length) {
    covers.append(element('p', 'tperm-note', `Also only with these values, which cannot be changed here: ${JSON.stringify(kept)}`));
  }
  const until = element('input', 'settings-input');
  until.type = 'date';
  if (tool.until) {
    const day = new Date(tool.until);
    until.value = [day.getFullYear(), day.getMonth() + 1, day.getDate()].map((part) => String(part).padStart(2, '0')).join('-');
  }
  const shownDay = until.value;
  covers.append(labelled('Until the end of (optional)', until));

  const note = element('p', 'tperm-note');
  const saveButton = button('Save', 'primary', () => {});
  saveButton.type = 'submit';
  const chosen = () => Object.keys(radios).find((value) => radios[value].checked);
  const show = () => {
    const allowable = canBeAllowed(tool, effect.value);
    radios.allowed.disabled = !allowable;
    if (!allowable) radios.allowed.checked = false;
    covers.hidden = chosen() !== 'allowed';
    note.textContent = allowable ? '' : effect.value
      ? 'A tool like this can only ask each time, because a mistake is hard to undo.'
      : 'To allow it without asking, first say what it does.';
    saveButton.disabled = !chosen();
  };
  form.addEventListener('change', show);
  show();

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const answer = chosen();
    const choice = { tool: tool.tool, seen: tool.seen, answer };
    if (answer !== 'denied' && effect.value) choice.effect = effect.value;
    if (answer === 'allowed') {
      choice.places = places.filter((box) => box.checked).map((box) => box.value);
      if (!choice.places.length) { notify('Choose where the tool runs without asking'); return; }
      choice.limits = Object.assign(Object.create(null), kept); // an input may be named "__proto__"
      for (const { input, box } of limits) {
        const { values, problem } = parseLimit(input, box.value);
        if (problem) { notify(problem); box.focus(); return; }
        if (values.length) choice.limits[input.name] = values;
      }
      // The same day keeps its time, so that saving again gives nothing more.
      if (until.value) choice.until = tool.until && until.value === shownDay ? tool.until : new Date(`${until.value}T23:59:59`).toISOString();
    }
    saveButton.disabled = true;
    save(choice);
  });

  const row = element('div', 'held-actions');
  if (tool.state !== 'undecided') {
    row.append(button('Undo my decision', 'secondary', () => save({ tool: tool.tool, answer: null })));
  }
  row.append(saveButton);
  form.append(labelled('What it does', effect), answers, note, covers, row);
  return form;
}

/** The person runs the tool themselves. Agents get nothing by it. */
function buildOwnRun(tool, { api, confirm }) {
  const inputs = element('textarea', 'settings-input tperm-json');
  Object.assign(inputs, { rows: 4, spellcheck: false, value: JSON.stringify(exampleArguments(tool), null, 2) });
  const output = element('pre', 'tperm-output');
  output.setAttribute('role', 'status');
  output.hidden = true;
  const say = (text) => { output.textContent = text; output.hidden = false; };
  const run = button('Run once', 'secondary', async () => {
    const { value, problem } = parseArguments(inputs.value);
    if (problem) { say(problem); return; }
    if ([tool.least_effect, tool.effect].includes('high_impact') && !await confirm(
      `Run ${tool.name} now with these inputs? It may not be possible to undo.`, { confirmText: 'Run', danger: true })) return;
    run.disabled = true;
    say('Running…');
    try {
      const result = await api.run(tool.tool, tool.seen, value);
      say(result.success ? result.output || 'Done. The tool answered nothing.' : `Failed: ${result.error || result.output}`);
    } catch (error) {
      say(`Could not confirm that it ran: ${error.message}`);
    } finally {
      run.disabled = false;
    }
  });
  const row = element('div', 'held-actions');
  row.append(run);
  return details('Run it yourself once', false, element('p', 'tperm-note', 'This gives agents nothing.'),
    labelled('Inputs', inputs), row, output);
}

/**
 * @param {object} tool one entry of GET /api/tool-permissions/<server>
 * @param {object} opts
 * @param {HTMLElement[]} opts.waiting cards of the calls that wait for this tool
 */
export function createToolCard(tool, opts) {
  const { waiting = [], formatDay, formatTime, isOpen, onToggle, save } = opts;
  const card = element('div', 'tperm-tool');
  card.dataset.tool = tool.name;
  card.dataset.state = tool.state;

  const head = element('button', 'tperm-head');
  const text = element('span', 'tperm-head-text');
  text.append(element('span', 'tperm-name', tool.name), element('span', 'tperm-summary', summaryOf(tool, formatDay)));
  const state = STATES.find(([value]) => value === tool.state)[1];
  head.append(text, element('span', 'tperm-badge', waiting.length ? `${waiting.length} waiting` : state));
  const body = element('div', 'tperm-body');
  if (tool.available) body.append(buildClaim(tool));
  if (waiting.length) {
    const box = element('div', 'tperm-waiting');
    box.append(element('div', 'tperm-label', 'Would have sent'), ...waiting);
    body.append(box);
  }
  if (tool.available) {
    body.append(buildChoice(tool, opts));
    if (tool.state !== 'denied') body.append(buildOwnRun(tool, opts));
  } else {
    const row = element('div', 'held-actions');
    row.append(button('Undo my decision', 'secondary', () => save({ tool: tool.tool, answer: null })));
    body.append(row);
  }
  if (tool.calls.length) {
    const list = element('ul', 'tperm-inputs');
    list.append(...tool.calls.map((call) => element('li', '', `${formatTime(call.at)} · ${describeCall(call)}`)));
    body.append(details(`Recent calls (${tool.calls.length})`, false, list));
  }
  return disclosure(card, head, body, { isOpen, onToggle });
}
