// frontend/src/shared/platform/sanitize.js
//
// Defense-in-depth HTML sanitization and Trusted Types helper.
// Uses the native Sanitizer API (`Element.prototype.setHTML`) when available
// and falls back to an explicit sanitizer (or global DOMPurify / fail-closed
// HTML escaping) wrapped in a Trusted Types policy (with a tinyfill when
// Trusted Types is unavailable).

import { escapeHtml } from '../domain/html.js';

const _policyCache = new Map();
let _safeSetHtmlPolicy = null;

/**
 * Returns true when the browser implements the native Sanitizer API
 * (`Element.prototype.setHTML`).
 */
export function supportsNativeSanitizer() {
  return typeof Element !== 'undefined' && 'setHTML' in Element.prototype;
}

/**
 * Returns true when the browser implements the Trusted Types API
 * (`window.trustedTypes.createPolicy`).
 */
export function supportsTrustedTypes() {
  return typeof window !== 'undefined' && typeof window.trustedTypes?.createPolicy === 'function';
}

/**
 * Create (or retrieve a cached) Trusted Types HTML policy, falling back to a
 * lightweight tinyfill `{ name, createHTML }` when Trusted Types is unsupported
 * or policy creation is blocked (e.g. duplicate policy name or restrictive CSP).
 *
 * @param {string} name
 * @param {(input: string, ...args: any[]) => string} sanitizeFn
 * @returns {{ name: string, createHTML: (input: string, ...args: any[]) => (TrustedHTML | string) }}
 */
export function createTrustedHtmlPolicy(name, sanitizeFn) {
  const policyName = String(name || 'odysseus-html');
  if (_policyCache.has(policyName)) {
    return _policyCache.get(policyName);
  }
  const sanitize = typeof sanitizeFn === 'function' ? sanitizeFn : escapeHtml;
  const runSanitize = (input, ...args) => String(sanitize(String(input ?? ''), ...args) ?? '');
  const tinyfill = {
    name: policyName,
    createHTML: runSanitize,
  };
  if (!supportsTrustedTypes()) {
    _policyCache.set(policyName, tinyfill);
    return tinyfill;
  }
  try {
    const policy = window.trustedTypes.createPolicy(policyName, {
      createHTML: runSanitize,
    });
    _policyCache.set(policyName, policy);
    return policy;
  } catch (_) {
    _policyCache.set(policyName, tinyfill);
    return tinyfill;
  }
}

function _fallbackSanitizeHtml(raw, fallbackSanitize) {
  if (typeof fallbackSanitize === 'function') {
    return String(fallbackSanitize(raw) ?? '');
  }
  if (typeof globalThis !== 'undefined' && typeof globalThis.DOMPurify?.sanitize === 'function') {
    return String(globalThis.DOMPurify.sanitize(raw, { RETURN_TRUSTED_TYPE: false }) ?? '');
  }
  // Fail closed if neither native setHTML nor a DOM sanitizer is available.
  return escapeHtml(raw);
}

function _getSafeSetHtmlPolicy() {
  if (!_safeSetHtmlPolicy) {
    _safeSetHtmlPolicy = createTrustedHtmlPolicy(
      'odysseus-safe-html',
      (input, fallbackSanitize) => _fallbackSanitizeHtml(input, fallbackSanitize),
    );
  }
  return _safeSetHtmlPolicy;
}

/**
 * Safely insert HTML into `el`:
 * - Uses native `el.setHTML(html, ...)` when `'setHTML' in Element.prototype`
 *   (which sanitizes natively and requires no Trusted Types policy).
 * - Otherwise sanitizes via `fallbackSanitize` (or global DOMPurify / fail-closed
 *   escaping) through a Trusted Types policy and assigns `el.innerHTML`.
 *
 * @param {Element | null | undefined} el
 * @param {string} html
 * @param {{ sanitizer?: object, fallbackSanitize?: (input: string) => string }} [options]
 */
export function safeSetHTML(el, html, { sanitizer, fallbackSanitize } = {}) {
  if (!el) return;
  const raw = String(html ?? '');
  if (supportsNativeSanitizer() && typeof el.setHTML === 'function') {
    el.setHTML(raw, sanitizer ? { sanitizer } : undefined);
    return;
  }
  const policy = _getSafeSetHtmlPolicy();
  el.innerHTML = policy.createHTML(raw, fallbackSanitize);
}
