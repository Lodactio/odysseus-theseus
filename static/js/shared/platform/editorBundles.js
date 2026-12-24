/**
 * Lazy loader for the prebuilt editor bundles in static/lib/ (built by
 * scripts/build_editor_bundles.mjs). Maintained modules may only import
 * /static/js/ paths, so the bundle is added as a module <script> (same-origin,
 * allowed by the page CSP) and hands its API over on a page global.
 *
 * The URL carries the bundled package version so a rebuilt bundle is never
 * served from a stale cache; its code-split chunks have content hashes.
 */

export const CODEMIRROR_VERSION = '6.44.3';
export const CODEMIRROR_URL = `/static/lib/codemirror/codemirror.min.js?v=${CODEMIRROR_VERSION}`;

export const PROSEMIRROR_VERSION = '1.45.0';
export const PROSEMIRROR_URL = `/static/lib/prosemirror/prosemirror.min.js?v=${PROSEMIRROR_VERSION}`;

const pending = new Map();

function loadModuleScript(src, globalName) {
  if (globalThis[globalName]) return Promise.resolve(globalThis[globalName]);
  if (pending.has(src)) return pending.get(src);
  const promise = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.type = 'module';
    script.src = src;
    script.dataset.editorBundle = globalName;
    script.onload = () => {
      if (globalThis[globalName]) resolve(globalThis[globalName]);
      else reject(new Error(`${src} loaded without defining ${globalName}`));
    };
    script.onerror = () => reject(new Error(`${src} could not be loaded`));
    document.head.appendChild(script);
  }).catch(error => {
    pending.delete(src);
    throw error;
  });
  pending.set(src, promise);
  return promise;
}

/** The CodeMirror API (see scripts/editor_bundles/codemirror.entry.mjs). */
export function loadCodeMirror() {
  return loadModuleScript(CODEMIRROR_URL, 'OdysseusCodeMirror');
}

/** The CodeMirror API if it is already loaded, else null (never triggers a load). */
export function loadedCodeMirror() {
  return globalThis.OdysseusCodeMirror || null;
}

/** The ProseMirror API (see scripts/editor_bundles/prosemirror.entry.mjs). */
export function loadProseMirror() {
  return loadModuleScript(PROSEMIRROR_URL, 'OdysseusProseMirror');
}

/** The ProseMirror API if it is already loaded, else null (never triggers a load). */
export function loadedProseMirror() {
  return globalThis.OdysseusProseMirror || null;
}
