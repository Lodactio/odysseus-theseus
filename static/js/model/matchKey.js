// static/js/model/matchKey.js
//
// Pure helper for matching a model name against a set of known keys. No DOM —
// safe to import anywhere and to unit-test under node.

// Return the most specific (longest) key that is a substring of `name`, or null.
// Returning the first match instead made "gpt-4o-mini" match the shorter
// "gpt-4o" key — billing it at gpt-4o rates (~16x) and showing the wrong
// context window.
export function matchModelKey(name, keys) {
  const n = (name || '').toLowerCase();
  let best = null;
  for (const key of keys) {
    if (n.includes(key) && (best === null || key.length > best.length)) {
      best = key;
    }
  }
  return best;
}

// Claude and OpenAI price each version and size on its own, so these keys only
// match their own model. Keep in sync with match_price_key in src/model_pricing.py.
const EXACT_PREFIXES = ['claude-', 'gpt-', 'o1', 'o3', 'o4'];
// What providers and gateways add to an id without changing its price.
const SAME_PRICE_SUFFIX = /(?:\[1m\]|:thinking|[-@]latest|[-@]\d{8}|-\d{4}-\d{2}-\d{2}|-v\d+(?::\d+)?)$/;

// The price-table key for a model id, or null when it has no price. A newer or
// different Claude or OpenAI model never takes the price of a key inside its name.
export function matchPriceKey(name, keys) {
  const model = (name || '').trim().toLowerCase();
  let bare = model.split('/').pop().replace(/^(?:[a-z-]+\.)?(?:anthropic|openai)\./, '');
  while (SAME_PRICE_SUFFIX.test(bare)) bare = bare.replace(SAME_PRICE_SUFFIX, '');
  if (bare.startsWith('claude-')) bare = bare.replaceAll('.', '-').replace(/-4-0$/, '-4');
  const all = [...keys];
  if (all.includes(bare)) return bare;
  const key = matchModelKey(model, all);
  if (key && EXACT_PREFIXES.some(prefix => key.startsWith(prefix))) return null;
  return key;
}
