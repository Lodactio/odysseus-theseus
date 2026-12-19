// frontend/src/features/documents/ui/vendorLibraries.js
/**
 * Page globals of the vendored classic-script libraries the document domain
 * modules are handed: jsdiff (`window.Diff`, static/lib/diff.min.js) and
 * Papa Parse (`window.Papa`, static/lib/papaparse.min.js). static/index.html
 * loads both with `defer`, so in the app they are defined before any module
 * runs. A page that imports the document modules without those tags (an
 * embedding or a test page) gets them loaded here, before this module finishes
 * evaluating, so callers can stay synchronous.
 */

const LIBRARIES = [
  { name: 'Diff', method: 'diffArrays', src: '/static/lib/diff.min.js' },
  { name: 'Papa', method: 'parse', src: '/static/lib/papaparse.min.js' },
];

function loadClassicScript(src) {
  return new Promise(resolve => {
    const script = document.createElement('script');
    script.src = src;
    // A failed load is reported when a caller first needs the library.
    script.onload = script.onerror = () => resolve();
    document.head.appendChild(script);
  });
}

if (typeof document !== 'undefined' && document.head) {
  const missing = LIBRARIES.filter(lib => typeof globalThis[lib.name]?.[lib.method] !== 'function');
  if (missing.length) await Promise.all(missing.map(lib => loadClassicScript(lib.src)));
}

function pageGlobal(name, method, src) {
  const lib = typeof globalThis !== 'undefined' ? globalThis[name] : undefined;
  if (!lib || typeof lib[method] !== 'function') {
    throw new Error(`${name} is not loaded (expected ${src})`);
  }
  return lib;
}

/** The jsdiff library, for domain/textDiff.js and diff summaries. */
export function jsdiffLibrary() {
  return pageGlobal('Diff', 'diffArrays', '/static/lib/diff.min.js');
}

/** The Papa Parse library, for domain/csvDocument.js. */
export function papaParseLibrary() {
  return pageGlobal('Papa', 'parse', '/static/lib/papaparse.min.js');
}
