#!/usr/bin/env node
/**
 * Build the prebuilt editor bundles under static/lib/ from the exact
 * devDependency versions pinned in package.json / package-lock.json.
 *
 *   npm ci --ignore-scripts
 *   node scripts/build_editor_bundles.mjs            # rebuild + refresh notices/provenance
 *   node scripts/build_editor_bundles.mjs --check    # rebuild in a temp dir, fail on any byte difference
 *
 * The app has no bundler, so each editor family ships as one minified ESM
 * module (plus lazily imported chunks) that shares a single copy of its core
 * packages. Output is deterministic: no hashes depend on time or paths, and
 * the build refuses to run against installed versions that differ from
 * package-lock.json.
 *
 * For every bundle the script also writes
 *   - licenses/<Name>-NOTICES.txt: the license text of every npm package that
 *     ended up in the output (taken from esbuild's metafile, so it is exact);
 *   - the bundle's entry in THIRD_PARTY_PROVENANCE.json (artifact sizes and
 *     SHA-256, package versions and registry integrity from the lockfile).
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

export const BUNDLES = [
  {
    id: 'codemirror',
    actionId: 'THESEUS-EDITOR-CODEMIRROR',
    identity: 'CodeMirror 6 editor bundle (locally built ESM from official npm packages)',
    entry: 'scripts/editor_bundles/codemirror.entry.mjs',
    outdir: 'static/lib/codemirror',
    entryName: 'codemirror.min',
    versionPackage: '@codemirror/view',
    notice: 'licenses/CodeMirror-NOTICES.txt',
    purpose: 'Source and Markdown editing for Documents and Notes',
  },
  {
    id: 'prosemirror',
    actionId: 'THESEUS-EDITOR-PROSEMIRROR',
    identity: 'ProseMirror editor bundle (locally built ESM from official npm packages)',
    entry: 'scripts/editor_bundles/prosemirror.entry.mjs',
    outdir: 'static/lib/prosemirror',
    entryName: 'prosemirror.min',
    versionPackage: 'prosemirror-view',
    notice: 'licenses/ProseMirror-NOTICES.txt',
    purpose: 'Visual editing of Markdown documents',
  },
];

function sha256(data) {
  return crypto.createHash('sha256').update(data).digest('hex');
}

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

function lockPackages() {
  return readJson(path.join(ROOT, 'package-lock.json')).packages || {};
}

/** Fail when node_modules does not hold the lockfile's exact versions of a package. */
function assertInstalledMatchesLock(pkgDir, lock) {
  const key = `node_modules/${pkgDir}`;
  const locked = lock[key];
  if (!locked) throw new Error(`${pkgDir} is bundled but absent from package-lock.json`);
  const installed = readJson(path.join(ROOT, key, 'package.json')).version;
  if (installed !== locked.version) {
    throw new Error(`${pkgDir}@${installed} is installed but package-lock.json pins ${locked.version}; run npm ci`);
  }
  return locked;
}

function packageOf(inputPath) {
  const marker = 'node_modules/';
  const at = inputPath.lastIndexOf(marker);
  if (at < 0) return null;
  const rest = inputPath.slice(at + marker.length).split('/');
  return rest[0].startsWith('@') ? `${rest[0]}/${rest[1]}` : rest[0];
}

function licenseText(pkgDir) {
  const dir = path.join(ROOT, 'node_modules', pkgDir);
  const name = fs.readdirSync(dir).find(file => /^(licen[cs]e|copying)(\.(md|txt))?$/i.test(file));
  if (!name) throw new Error(`${pkgDir} has no LICENSE file to carry into the notices`);
  return fs.readFileSync(path.join(dir, name), 'utf8').replace(/\r\n/g, '\n').trim();
}

function listFiles(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...listFiles(full));
    else out.push(full);
  }
  return out.sort();
}

async function buildOne(bundle, outRoot) {
  const esbuild = await import('esbuild');
  const lock = lockPackages();
  const version = readJson(path.join(ROOT, 'node_modules', bundle.versionPackage, 'package.json')).version;
  const outdir = path.join(outRoot, bundle.outdir);
  fs.rmSync(outdir, { recursive: true, force: true });
  const result = await esbuild.build({
    absWorkingDir: ROOT,
    entryPoints: { [bundle.entryName]: bundle.entry },
    bundle: true,
    splitting: true,
    format: 'esm',
    platform: 'browser',
    target: ['es2022'],
    minify: true,
    legalComments: 'none',
    charset: 'utf8',
    outdir,
    chunkNames: 'chunks/[name]-[hash]',
    metafile: true,
    logLevel: 'warning',
    define: { __ODYSSEUS_BUNDLE_VERSION__: JSON.stringify(version) },
  });
  const packages = new Map();
  for (const input of Object.keys(result.metafile.inputs)) {
    const pkg = packageOf(input);
    if (pkg && !packages.has(pkg)) packages.set(pkg, assertInstalledMatchesLock(pkg, lock));
  }
  const sorted = [...packages.keys()].sort();
  const notice = [
    `Third-party notices for ${bundle.outdir}/ (${bundle.identity}).`,
    'Built by scripts/build_editor_bundles.mjs from the npm packages below; each keeps its own license.',
    '',
    ...sorted.flatMap(pkg => {
      const meta = readJson(path.join(ROOT, 'node_modules', pkg, 'package.json'));
      return [`=== ${pkg}@${meta.version} (${meta.license}) ===`, '', licenseText(pkg), ''];
    }),
  ].join('\n');
  const artifacts = listFiles(outdir).map(file => {
    const data = fs.readFileSync(file);
    return { path: path.relative(outRoot, file).split(path.sep).join('/'), sha256: sha256(data), size_bytes: data.length };
  });
  return { version, packages: sorted.map(pkg => ({ pkg, locked: packages.get(pkg) })), notice, artifacts };
}

function provenanceEntry(bundle, built) {
  const noticeBytes = Buffer.from(built.notice, 'utf8');
  const licenses = [...new Set(built.packages.map(({ pkg }) => readJson(path.join(ROOT, 'node_modules', pkg, 'package.json')).license))];
  return {
    action_id: bundle.actionId,
    identity: bundle.identity,
    version: built.version,
    identity_proof: `Rebuilt byte-for-byte by \`node scripts/build_editor_bundles.mjs --check\` from the package-lock.json versions below (esbuild ${readJson(path.join(ROOT, 'node_modules/esbuild/package.json')).version}, ESM, minified, code-split).`,
    upstream_urls: built.packages.map(({ locked }) => locked.resolved),
    license_basis: `Every bundled package declares ${licenses.join(', ')}; their exact LICENSE texts are concatenated in ${bundle.notice}.`,
    bundled_components: built.packages.map(({ pkg, locked }) => `${pkg}@${locked.version}`).join(', '),
    artifacts: built.artifacts,
    modified: true,
    modification: `Bundled and minified locally from ${bundle.entry}; no package source is edited.`,
    source_records: built.packages.map(({ pkg, locked }) => ({
      package: pkg, version: locked.version, url: locked.resolved, integrity: locked.integrity,
    })),
    notice: bundle.notice,
    notice_sha256: sha256(noticeBytes),
  };
}

async function main() {
  const check = process.argv.includes('--check');
  const failures = [];
  for (const bundle of BUNDLES) {
    if (check) {
      const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'odysseus-editor-bundles-'));
      try {
        const built = await buildOne(bundle, tmp);
        for (const artifact of built.artifacts) {
          const committed = path.join(ROOT, artifact.path);
          if (!fs.existsSync(committed) || sha256(fs.readFileSync(committed)) !== artifact.sha256) failures.push(`${artifact.path} differs from a fresh build`);
        }
        const committedFiles = fs.existsSync(path.join(ROOT, bundle.outdir)) ? listFiles(path.join(ROOT, bundle.outdir)).map(f => path.relative(ROOT, f).split(path.sep).join('/')) : [];
        for (const file of committedFiles) if (!built.artifacts.some(a => a.path === file)) failures.push(`${file} is not produced by the build`);
        const notice = path.join(ROOT, bundle.notice);
        if (!fs.existsSync(notice) || fs.readFileSync(notice, 'utf8') !== built.notice) failures.push(`${bundle.notice} is stale`);
      } finally {
        fs.rmSync(tmp, { recursive: true, force: true });
      }
      continue;
    }
    const built = await buildOne(bundle, ROOT);
    fs.writeFileSync(path.join(ROOT, bundle.notice), built.notice);
    const ledgerPath = path.join(ROOT, 'THIRD_PARTY_PROVENANCE.json');
    const ledger = readJson(ledgerPath);
    const entry = provenanceEntry(bundle, built);
    const at = ledger.retained.findIndex(item => item.action_id === bundle.actionId);
    if (at >= 0) ledger.retained[at] = entry; else ledger.retained.push(entry);
    fs.writeFileSync(ledgerPath, `${JSON.stringify(ledger, null, 2)}\n`);
    const total = built.artifacts.reduce((sum, a) => sum + a.size_bytes, 0);
    console.log(`${bundle.id}: ${built.artifacts.length} files, ${total} bytes, ${built.packages.length} packages`);
  }
  if (failures.length) {
    console.error(failures.join('\n'));
    process.exitCode = 1;
  } else if (check) {
    console.log('Editor bundles match a fresh build.');
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch(error => { console.error(error.message || error); process.exitCode = 1; });
}
