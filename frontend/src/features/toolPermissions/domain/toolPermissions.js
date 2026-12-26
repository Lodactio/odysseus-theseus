/** What the page about external tools says and sends, without the page. */

export const STATES = [
  ['undecided', 'Not decided yet'],
  ['ask', 'Ask each time'],
  ['allowed', 'Allowed'],
  ['denied', 'Denied by you'],
];

export const EFFECTS = [
  ['read', 'Only reads'],
  ['change', 'Creates or changes something'],
  ['high_impact', 'Deletes, merges, publishes, pays or changes access'],
];

export const PLACES = [
  ['chats', 'Chats'],
  ['check_ins', 'Check-ins'],
];

const CALL_PLACES = { chats: 'Chat', check_ins: 'Check-in', tasks: 'Scheduled task', you: 'You' };
const CALL_OUTCOMES = {
  done: 'done',
  failed: 'failed, may have run',
  refused: 'not sent',
  unknown: 'stopped waiting, may have run',
};

const severity = (effect) => EFFECTS.findIndex(([value]) => value === effect);

/** The effects a person can choose: never milder than what is known already. */
export function effectChoices(tool) {
  const least = Math.max(0, severity(tool.least_effect));
  return EFFECTS.filter((_, index) => index >= least);
}

export const canBeAllowed = (tool, effect) => Boolean(effect) && effect !== 'high_impact' && tool.least_effect !== 'high_impact';

/** The tools by state, those that wait for a decision first. */
export function groupTools(tools) {
  return STATES.map(([state, title]) => ({ state, title, tools: tools.filter((tool) => tool.state === state) }))
    .filter((group) => group.tools.length);
}

const typeOf = (schema) => (Array.isArray(schema?.type) ? schema.type.find((type) => type !== 'null') : schema?.type) || '';

/** The inputs of a tool as its server describes them. */
export function inputsOf(tool) {
  const schema = tool.input_schema || {};
  const required = new Set(Array.isArray(schema.required) ? schema.required : []);
  return Object.entries(schema.properties || {}).map(([name, input]) => ({
    name,
    type: typeOf(input),
    required: required.has(name),
    description: typeof input?.description === 'string' ? input.description : '',
    choices: Array.isArray(input?.enum) ? input.enum : [],
  }));
}

const LIMITABLE = new Set(['string', 'integer', 'number', 'boolean']);

/** The inputs that a permission can be limited to a few values of. */
export const limitableInputs = (tool) => inputsOf(tool).filter((input) => LIMITABLE.has(input.type) || input.choices.length);

/**
 * One value per line, as the kind of value that the input takes.
 * @returns {{values: any[], problem: string}}
 */
export function parseLimit(input, text) {
  const values = [];
  for (const line of text.split('\n').map((entry) => entry.trim()).filter(Boolean)) {
    const choice = input.choices.find((entry) => String(entry) === line);
    if (choice !== undefined) values.push(choice);
    else if (input.choices.length) return { values: [], problem: `${input.name} cannot be "${line}"` };
    else if (input.type === 'string') values.push(line);
    else if (input.type === 'boolean' && (line === 'true' || line === 'false')) values.push(line === 'true');
    else if (input.type === 'number' && Number.isFinite(Number(line))) values.push(Number(line));
    else if (input.type === 'integer' && Number.isInteger(Number(line))) values.push(Number(line));
    else return { values: [], problem: `"${line}" is not a value for ${input.name}` };
  }
  return { values, problem: '' };
}

/** Something to start from when a person runs the tool themselves. */
export function exampleArguments(tool) {
  const blank = { string: '', integer: 0, number: 0, boolean: false, array: [], object: {} };
  return Object.fromEntries(inputsOf(tool).filter((input) => input.required)
    .map((input) => [input.name, input.choices.length ? input.choices[0] : blank[input.type] ?? null]));
}

/** @returns {{value: object | null, problem: string}} */
export function parseArguments(text) {
  try {
    const value = JSON.parse(text.trim() || '{}');
    if (value && typeof value === 'object' && !Array.isArray(value)) return { value, problem: '' };
  } catch { /* said below */ }
  return { value: null, problem: 'The inputs must be a JSON object, such as {"name": "value"}' };
}

/** One line about what is decided. */
export function summaryOf(tool, formatDay) {
  if (!tool.available) return tool.reason;
  if (tool.state === 'denied') return 'Agents cannot see or use it';
  if (tool.state === 'undecided') return tool.reason || 'Agents cannot see or use it until you decide';
  if (tool.state === 'ask') return 'You approve every call';
  if (tool.reason) return `${tool.reason} Until then it asks.`;
  const where = PLACES.filter(([place]) => tool.places.includes(place)).map(([, name]) => name);
  const limits = Object.keys(tool.limits || {});
  return [`Runs without asking in ${where.join(' and ').toLowerCase()}`,
    limits.length ? `only with your values for ${limits.join(', ')}` : '',
    tool.until ? `until ${formatDay(tool.until)}` : ''].filter(Boolean).join(', ');
}

export function describeCall(call) {
  return `${CALL_PLACES[call.place] || call.place}: ${CALL_OUTCOMES[call.outcome] || call.outcome}`;
}
