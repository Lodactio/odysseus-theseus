# 05 — Implementation Playbook, Cascade Rules & Guardrails

> Source anchors verified at `dev` (`d704b94`): `static/css/00-tokens.css`, `static/index.html`, `static/sw.js`, `frontend/modules.json`, `scripts/build_frontend.py`, `scripts/check_frontend.mjs`, `tests/test_static_stylesheet_manifest.py`, `tests/test_css_computed_style_snapshot.py`, `tests/test_stylesheet_keyframe_uniqueness.py`, `tests/test_stylesheet_test_hygiene.py`.

---

## 1. The 21-File Stylesheet Cascade & CI Guardrails

The legacy monolithic `static/style.css` (deleted) was mechanically split verbatim into 18 numbered files (`00`–`17`) followed by 3 pre-existing domain tail files — **21 eagerly loaded stylesheets totaling 58,020 lines (1.80 MB), 2,063 `!important` declarations, 2,268 `color-mix()` calls, and 169 `@keyframes`**. Because rules were not regrouped during the split, **file load order IS the cascade**.

| Order | Stylesheet | Role / Owning Area(s) |
| ---: | --- | --- |
| 1 | `00-tokens.css` | `:root` tokens, `@font-face` (24 fonts), base reset, scrollbars, density classes |
| 2–4 | `01-agent-chat.css`, `02-compare.css`, `03-agent-chat.css` | Core shell, sidebar, rail, modals, chat, composer, toasts, theme popup, mobile sheets, compare, markdown, agent threads |
| 5–18 | `04-memory.css` … `17-research.css` | Mechanically split feature fragments (`04` memory, `05`/`07` docs, `06` admin/settings, `08` skills, `09`/`12` gallery, `10` cookbook/settings, `11` tasks/keyframes, `13` image editor, `14` email/notes, `15` notes/calendar, `16` calendar, `17` research/frosted glass/final mobile sheets/iOS zoom guard) |
| 19 | `documents-gallery-editor.css` | **Tail override file** for Document Library/Editor, Gallery, and Image Editor (`body.ge-editor-open` token bridge) |
| 20 | `email-calendar-notes-tasks.css` | **Tail override file** for Email, Calendar, Notes, and Tasks |
| 21 | `cookbook-research-memory-settings.css` | **Tail override file** for Cookbook, Research, Memory, and Settings/Admin |

### Strict CSS Placement Rules

1. **Never reorder `<link rel="stylesheet">` tags** in `static/index.html:254-278`, and **never move existing rules between files** unless intentionally re-baselining the computed-style snapshot.
2. **Where to put new CSS:**
   - New shared `:root` tokens → `static/css/00-tokens.css` (documenting both dark default and light behavior).
   - New rules for an existing domain → append to the end of its owning **tail file** (`19`, `20`, or `21`), or to `03-agent-chat.css` for chat/agent additions, using a **unique feature class prefix** (e.g., `.harness-*`) so you never collide with the 551 redeclared selectors guarded by the snapshot.
   - Only if adding a **brand-new stylesheet file**:
     1. Append `<link rel="stylesheet" href="/static/css/<name>.css?v=<SAME_TOKEN>">` at the end of `static/index.html:254-278` using the **exact same `?v=` token** shared by all 21 existing stylesheets.
     2. Add the identical versioned URL to `PRECACHE` in `static/sw.js:44-64` and bump `CACHE_NAME` preserving `odysseus-v<digits>-<slug>`.
     3. Add an unversioned `<link>` to `tests/css_snapshot/bench.html`.
3. **Give every new `@keyframes` a globally unique, feature-prefixed name** (enforced across all 21 files).

### Automated CI Tests That Guard UI & CSS

| Guard | What It Enforces |
| --- | --- |
| `tests/test_static_stylesheet_manifest.py` | Every `<link>` in `static/*.html` and `bench.html` exists on disk; every `/static/` stylesheet in `index.html` appears in `sw.js` `PRECACHE` with the **identical `?v=` query string**; all 21 app stylesheets share one `?v=` version. |
| `tests/test_css_computed_style_snapshot.py` | Playwright snapshot of **676 elements × 24 variants** (4 viewports × 2 themes × 3 densities = **16,224 element snapshots**, 122 properties each) against `tests/css_snapshot/baseline.json`. If an intentional change shifts a snapshotted element, regenerate with `python scripts/css_snapshot.py --write-baseline`. |
| `tests/test_stylesheet_keyframe_uniqueness.py` | Zero duplicate `@keyframes` names across all `static/css/*.css`. |
| `tests/test_stylesheet_test_hygiene.py` | Forbids legacy `"static/style.css"` references in `tests/`; use `tests.helpers.stylesheets.app_css()`. |
| `scripts/check_frontend.mjs` | Enforces `frontend/src/` layer boundaries, zero browser globals in `domain/`, acyclic imports, `legacyImports` justification in `frontend/modules.json`, and `sw.js` precache sync. |
| `scripts/rules_for.py --check` & `scripts/check_rules.py` | Validates rule-doc front matter/index freshness and engineering ratchets (note: new test files have a `0` allowance for raw `.read_text()` on `static/`/`css` paths unless explicitly annotated `# source-read: <reason>`). |

---

## 2. Modern Frontend JS Architecture (`frontend/src/` vs. `static/js/`)

Odysseus-Theseus is migrating from monolithic `static/js/*.js` files to a **CI-enforced clean-architecture tree under `frontend/src/`** (already covering `shared/` utilities, `notes`, and `documents` — 145 maintained modules checked by `scripts/check_frontend.mjs`).

```text
frontend/src/
├── shared/
│   ├── actionMenuOrder.js       Canonical context-menu rank sort & SELECT_MENU_ICON
│   ├── domain/                  Pure functions (zero window/document/fetch/localStorage/Date.now)
│   ├── platform/                Browser API wrappers (clipboard, debounce, downloads, ime, sanitize)
│   └── ui/                      Shared UI primitives (optionNavigation, confetti)
└── features/<feature>/
    ├── domain/                  Pure state transitions, formatting, validation (unit-testable in Node)
    ├── application/             Workflow orchestration & state controllers
    ├── infrastructure/          HTTP / SSE / storage adapters
    ├── ui/                      DOM rendering & event binding
    └── index.js                 Public feature entry point
```

**Shared Platform Helpers to Reuse (`frontend/src/shared/platform/`):**
- **`ime.js` (`isImeEvent(e)`):** Use on `keydown` `Enter` handlers (`e.isComposing || e.keyCode === 229`) so CJK/IME composition commits never trigger accidental submissions in Safari, Chrome, or Firefox.
- **`sanitize.js` (`safeSetHTML`, `createTrustedHtmlPolicy`, `supportsNativeSanitizer`, `supportsTrustedTypes`):** Prefer `safeSetHTML(el, html, { sanitizer, fallbackSanitize })` (native `Element.prototype.setHTML` with DOMPurify/escaping fallback) or `createTrustedHtmlPolicy(name, sanitizeFn)` when mounting trusted HTML shells; clear containers with `el.replaceChildren()` instead of `el.innerHTML = ''`.

**Mandatory Workflow for New Frontend Modules:**
1. Author new feature modules in `frontend/src/features/<feature>/{domain,application,infrastructure,ui,index.js}` and register them in `frontend/modules.json`.
2. **Never edit published `static/js/` copies of `frontend/modules.json`-owned files directly** — edit `frontend/src/` and run `python scripts/build_frontend.py` to publish to `static/js/` (the browser never serves `/frontend/src/*`).
3. Add newly published JS files to `PRECACHE` or `PANEL_PRECACHE` in `static/sw.js` (and register lazy panels in `static/js/panels.js`).
4. Run `node scripts/check_frontend.mjs` to verify layer purity and precache coverage.

---

## 3. Step-by-Step Integration Recipes

### Recipe 1: Adding a Floating Tool Window

1. **Markup (static in `static/index.html` or lazily mounted on `<body>`):**
   ```html
   <div id="<tool>-modal" class="modal hidden">
     <div class="modal-content <tool>-modal-content" role="dialog" aria-modal="true" aria-labelledby="<tool>-modal-title">
       <div class="modal-header">
         <h4 id="<tool>-modal-title"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">...</svg> Title</h4>
         <button type="button" class="close-btn" aria-label="Close Title"></button>
       </div>
       <div class="modal-body">...</div>
     </div>
   </div>
   ```
2. **Centering, Top-Anchoring & Container Queries:**
   - Add `#<tool>-modal` to the desktop workspace-centering selector (`01-agent-chat.css:6195-6220`) and desktop `4vh` top-anchoring list (`09-gallery.css:116-132`).
   - Declare `container-type: inline-size; container-name: <tool>-modal;` on `.<tool>-modal-content` and adapt internal layouts via `@container` so half-screen tiling works cleanly.
   - Add `.<tool>-modal-content` to the mobile `95dvh` bottom-sheet block (`17-research.css:2649-2690`) if custom height rules exist.
3. **Drag, Resize, Tiling & Visibility:**
   - Call `makeWindowDraggable(modal, { content, header, enableDock: true })` (`windowDrag.js` — automatically enables 8-edge `windowResize.js` and double-click geometry reset; `tileManager.js` automatically binds `.modal-header`).
   - Open and close exclusively via `showModal(modal)` / `hideModal(modal)` (`modalVisibility.js`).
   - If the window should restrict tiling zones, add it to `_zoneForContent()` in `static/js/tileManager.js:126-138`.
4. **Minimize Dock, Z-Order & Popups:**
   - Call `Modals.register('<tool>-modal', { restoreFn, closeFn, railBtnId: 'rail-<tool>', sidebarBtnId: 'tool-<tool>-btn', label: 'Title', icon: '<svg ...>' })` (`modalManager.js`).
   - Set `z-index: String(topPortalZ())` (`toolWindowZOrder.js`) on any body-portaled dropdowns inside the window, and wire `bindMenuDismiss()` (`escMenuStack.js`).
5. **Optional Deep-Link Route (`/<tool>`):**
   - Add `@app.get("/<tool>")` → `await serve_index(request)` in `app.py:1113-1147`.
   - Add `/<tool>` to `SHAPES` and `titles` in `static/index.html:127-182` for per-route favicon + PWA manifest.
   - Add `'/<tool>': () => ...` in `_routeOpen` (`static/app.js:1207-1269`) and (only if it requires hydrated sessions) `ROUTES_NEEDING_SESSIONS` (`startupShell.js:18`).

### Recipe 2: Adding a Sidebar Tool Entry & Icon-Rail Launcher

1. **`static/index.html`:**
   - Add alphabetical row inside `#tools-section` (`L913-1025`): prefer `<button type="button" class="list-item" id="tool-<name>-btn">` (or match existing row structure with `aria-label`).
   - Add alphabetical button inside `#icon-rail` (`L800-811`): `<button type="button" class="icon-rail-btn" id="rail-<name>" title="Label" aria-label="Label"><svg .../></button>`.
   - Add visibility toggle checkbox `<input type="checkbox" data-ui-key="tool-<name>">` in Settings → Appearance → Sidebar (`L1954-2053`).
2. **`static/js/ui_visibility.js`:** Add `'tool-<name>': '#tool-<name>-btn, #rail-<name>'` to `UI_VIS_MAP` (`L13-47`).
3. **`static/app.js`:**
   - Add `'rail-<name>': 'Label'` to `initRailHoverLabels()` (`L174-193`).
   - Add `'rail-<name>': 'tool-<name>-btn'` to `_railToolMap` (`L3847-3860`).
   - Bind click on `el('tool-<name>-btn')` calling `Modals.toggle('<tool>-modal')` before opening fresh.
   - If privilege-gated or feature-flagged, gate in `app.js:1547-1552` and `init.js:81-102` **AND enforce the matching privilege check on backend routes** (never UI-only).
4. **Minimized indicator alignment:** Add `#tool-<name>-btn.rail-minimized::after { right: 12px; }` (`01-agent-chat.css:795-801`).

### Recipe 3: Adding a Docked Companion Side Panel

- **Recommended Pattern (Programmatic Edge-Dock, like Notes):**
  1. Mount a backdrop (`.modal` or `.<name>-backdrop` with `pointer-events: none`) containing a draggable pane. If not using `.modal`, add its container selector to `TOOL_WINDOW_SELECTOR` (`toolWindowZOrder.js:1`).
  2. Wire `makeWindowDraggable(pane, { content: pane, header, enableDock: true })` and call `applyEdgeDock(pane, 'right')` (`modalSnap.js:373`) on desktop (`window.innerWidth > 768`).
  3. This automatically manages `--right-dock-w`, shifts `.chat-container`, spawns the `10px` resize seam, auto-collapses `#sidebar` if remaining chat `< 380px`, and suspends/resumes docking on minimize.
  4. On `<= 768px`, render as a full-screen sheet using `inset: var(--sheet-top) 0 0; height: calc(var(--app-height) - var(--sheet-top)); border-radius: 14px 14px 0 0;`.
- *(Reserve the body-level flex-sibling pattern used by Documents only when a view must swap sides automatically with `sidebar-layout.js` and participate in permanent split-screen workflows.)*

### Recipe 4: Adding a Settings Panel or Section

1. **Register metadata in `static/js/settings/registry.js`:**
   - New section in an existing panel → append `{ id, label, description, keywords, scope }` to `sections` (`scope`: `''`, `'model-default'`, `'server'`, or `'writing-style'`).
   - New panel → add `definePanel({ id, label, group, controller: 'settings'|'admin', adminOnly, requiresAccounts, keywords, sections })` to `SETTINGS_PANELS`.
2. **Add markup in `static/index.html` (`#settings-modal`):**
   - If new panel: add `<button type="button" class="settings-nav-item [admin-only]" data-settings-tab="<id>">` in `.settings-sidebar-content` and `<div data-settings-panel="<id>" class="hidden">` in `.settings-panels`.
   - Wrap each section in `<div class="admin-card" data-settings-section="<section-id>">` with `<h2>`, `.admin-toggle-sub`, and `.settings-col` / `.settings-row` controls (`.admin-switch` toggles, `.settings-select`, `.admin-btn-add`).
3. **Wire controller:** Create `static/js/settings/<name>.js` (`init<Name>(deps)` without circularly importing `settings.js`), call it from `initAll()` in `static/js/settings.js:139-158`, and register any activation hook in `onPanelActivated()` (`settings/shell.js:81-91`).
4. **Verify:** Open Settings and confirm `getSettingsRegistryIssues(modalEl)` reports zero DOM/registry mismatches.

### Recipe 5: Dialogs, Confirmations & Context Menus

- **Confirm / Prompt:** Call `uiModule.styledConfirm(msg, { title, confirmText, cancelText, danger })` or `uiModule.styledPrompt(msg, opts)` (native `<dialog closedby="any">` with `showModal()` and pointer-bounds fallback). Never use `window.confirm()` / `window.prompt()`.
- **Custom Blocking Dialog:** Mount `<div id="<id>" class="modal hidden" data-no-minimize="true">` with `.modal-content[role="dialog"][aria-modal="true"]`, open/close via `showModal`/`hideModal`, trap `Tab` focus, and include `.close-btn` inside `.modal-header` for Escape integration.
- **Context / Kebab Menu:** Sort items with `orderActionMenuItems()` (`frontend/src/shared/actionMenuOrder.js`), position on `document.body` with `z-index: String(topPortalZ())`, bind Escape/outside-click via `bindMenuDismiss(menu, onClose)` (`escMenuStack.js`), and remove via `dismissOrRemove(menu)`.

### Recipe 6: Adding Multi-Harness / Theseus Workspace UI

When adding UI for external harnesses, capability pickers, prompt/context inspectors, or evaluation tools ([EXECUTION_PLAN.md](../EXECUTION_PLAN.md)):
1. **Capability-driven presentation:** Render harness options, tool approvals, reasoning controls, and context budgets from server-declared harness capabilities — never hardcode provider/harness assumptions or duplicate pricing/policy tables in browser JS.
2. **Reuse existing visual metaphors:**
   - Harness/model selectors → follow `modelPicker.js` grouped drop-up or `.settings-select` + provenance badge in `.msg .role` / `.ctx-popup`.
   - Execution traces & tool approvals → extend `.agent-thread` / `.ask-user-card` (keeping deliberate-click safety on `tool_approval` cards).
   - Prompt/context inspector → use an **Edge-Docked Companion Panel** (Recipe 3) with `Fira Code` monospace inspection panes and `.admin-card` summaries.
   - Harness evaluation / comparison → extend the **Compare** in-place stage takeover or **Tabbed Library Modal** archetype.
3. **Document user-facing changes:** Per [AGENTS.md](../../../AGENTS.md), update the "Differences from upstream Odysseus" section of [README.md](../../../README.md) and document any new setting in [CONFIGURATION.md](../CONFIGURATION.md).

---

## 4. Empirical Debt & Anti-Pattern Registry (Do Not Repeat)

| Anti-Pattern Observed in Legacy Code | Empirical Evidence | What to Do Instead |
| --- | --- | --- |
| **Undefined CSS variables** | 191 bare `var(--accent)`, 109 bare `var(--fg-muted)`, 5 bare `var(--bg-secondary)` | Use only real `00-tokens.css` variables (`--red`, `--fg`, `--panel`, `--bg`, `--border`, `--color-muted`) and `color-mix(in srgb, ...)` |
| **Hardcoded hex colors** | 435 bare hex literals outside `00-tokens.css` (e.g., `#4c8bf5`, `#4a9eff`, `#58a6ff`, `#fff`, `#000`) | Derive surfaces, borders, and muted ink via `color-mix(in srgb, var(--fg|--red|--panel) X%, ...)` |
| **`!important` escalation wars** | 2,063 `!important` across 21 files (up from 1,886 at original split) | Scope new selectors cleanly under a unique feature prefix in the tail stylesheet; avoid `!important` |
| **Checkbox & button dialect sprawl** | 8 separate `appearance: none` custom checkboxes; 6+ button dialects | Reuse `.admin-btn-add/sm/delete`, `.confirm-btn-*`, `.input-icon-btn`, native `accent-color: var(--red)`, or the `14px` circular dot recipe (`documents-gallery-editor.css:1018`) |
| **Pixel-nudging alignment** | `position: relative; top: -1px / -4px / +5px` across `09`, `10`, `17` | Use flexbox `align-items: center` and clean `gap` tokens |
| **Viewport `100vh` on mobile** | Clips beneath iOS standalone bars & Android browser chrome | Use `var(--app-height)`, `var(--sheet-top)`, and `var(--safe-bottom)` |
| **Micro-breakpoints & `< 768` drift** | 18 ad-hoc breakpoints (`340px`–`640px`); `sidebar-layout.js` uses `< 768` | Standardize on `@media (max-width: 768px)` / `innerWidth <= 768` plus `@container` queries |
| **Sub-44px mobile touch targets & `<16px` iOS inputs** | `6×6px` checkboxes, `24–32px` mobile icon buttons | Enforce `>= 44×44px` under `(pointer: coarse)` and `16px` on iOS touch text inputs |
| **Raw `el.remove()` on popups** | Leaves stale entries on `escMenuStack` | Always pair `bindMenuDismiss()` with `dismissOrRemove(el)` |
| **Unprotected animations / JS loops** | `spinner.js` and `researchSynapse.js` still omit `prefers-reduced-motion` (`02`/`09`/`10`/`16` and `perlin-flow`/`ascii-fireflies` are now guarded) | Pair every animation with `@media (prefers-reduced-motion: reduce)` and use `runBgEffect()` / `matchMedia` in JS |
| **Editing published `static/js/` copies** | Diverges from `frontend/src/` and fails `check_frontend.mjs` | Edit `frontend/src/` and run `python scripts/build_frontend.py` |

---

## 5. Pre-PR Checklist for Any UI Addition

- [ ] **Tokens & Themes:** Verified on dark (`original`), light (`light` / `porcelain`), high-contrast dark (`terminal` / `arcade`), and **Frosted mode** (`body.theme-frosted`) — zero broken `var(--accent)` / `var(--fg-muted)` or hardcoded hexes.
- [ ] **Layout & Windowing:** Tested with sidebar expanded, icon rail collapsed, **sidebar flipped right**, half-screen tiled (`tileManager`), minimized to `#minimized-dock`, and restored.
- [ ] **Mobile & PWA (`390×844`):** Tested bottom/full-screen sheet height (`var(--app-height)`, `--sheet-top`, `--safe-bottom`), virtual keyboard open (`:root.keyboard-open`), `>= 44×44px` touch targets, and `16px` iOS text inputs.
- [ ] **Keyboard, A11y & DOM Safety:** Native `<button>`/`<label>`, visible `:focus-visible` ring, single-layer LIFO `Escape` (`escMenuStack`), `orderActionMenuItems()` on context menus, `topPortalZ()` on portaled popups, `prefers-reduced-motion` respected, `isAltGrEvent()` guarded on any `Ctrl+Alt` shortcut, `isImeEvent()` on `Enter` handlers, `replaceChildren()` instead of `innerHTML = ''`, and `safeSetHTML()`/`createTrustedHtmlPolicy()` on HTML sinks.
- [ ] **Automated Checks Passing:**
  - `pytest tests/test_static_stylesheet_manifest.py tests/test_stylesheet_keyframe_uniqueness.py`
  - `pytest tests/test_css_computed_style_snapshot.py` *(or `python scripts/css_snapshot.py --write-baseline` if a snapshotted selector intentionally changed)*
  - `node scripts/check_frontend.mjs` *(if `frontend/src/` or `frontend/modules.json` changed)*
  - `python scripts/rules_for.py --check && python scripts/check_rules.py`
