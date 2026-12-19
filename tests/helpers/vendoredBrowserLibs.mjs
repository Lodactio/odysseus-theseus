// tests/helpers/vendoredBrowserLibs.mjs
/**
 * Install the vendored classic-script libraries the document modules read from
 * the page's globals: jsdiff (`globalThis.Diff`) and Papa Parse
 * (`globalThis.Papa`). In the app, static/index.html loads these files with
 * plain <script> tags; here the same bytes run in this context so tests
 * exercise the shipped builds, not a copy.
 *
 * Import this module before any module that diffs or parses CSV.
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');

function installClassicScript(relPath, globalName) {
  if (globalThis[globalName]) return;
  const file = path.join(repoRoot, relPath);
  vm.runInThisContext(fs.readFileSync(file, 'utf8'), { filename: file });
  if (!globalThis[globalName]) throw new Error(`${relPath} did not define globalThis.${globalName}`);
}

installClassicScript('static/lib/diff.min.js', 'Diff');
installClassicScript('static/lib/papaparse.min.js', 'Papa');
