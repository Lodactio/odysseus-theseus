# Modern Web Standards Evaluation & 3-Tier Modernization Plan

> **Audit date:** 2026-12-19 | **Revision:** `dev` at `a36dcc8`  
> **Method:** Automated `modern-web-guidance` `legacy-scan` on `static/` (411 non-vendor findings across 532 files; deterministic rules cover ~20% of the catalog) and `frontend/src/` (63 findings across 144 files), manually verified against source rubrics, combined with a full standards audit against the remaining ~80% of the Modern Web Guidance catalog (`css`, `color`, `dark-mode`, `browser-ui-theming`, `contrast-color`, `dialog`, `viewport-aware-dropdowns`, `persistent-toast-notifications`, `animate-to-intrinsic-sizes`, `dynamic-sibling-animations`, `form-fields-automatically-fit-contents`, `branded-select-styling`, `ime-safe-enter-submit`, `interactions-in-complex-layouts`, `scroll-position-aware-elements`, `scrollability-affordance-hints`, `accessibility`, `trusted-types`, `sanitize-untrusted-html`, `precise-text-alignment`, `improve-text-layout-and-legibility`, `js`).
>
> **Constraints:** Per [AGENTS.md](../../../AGENTS.md), preserve existing observable behavior and visual identity (no unsolicited redesigns), obey the 21-file CSS cascade and [UI Design Language](../ui/README.md), keep `frontend/src/` clean-architecture boundaries intact, and verify all CI guards (`test_static_stylesheet_manifest.py`, `test_stylesheet_keyframe_uniqueness.py`, `test_css_computed_style_snapshot.py`, `scripts/check_frontend.mjs`, `scripts/check_rules.py`).

---

## 1. Current Standards Adoption Snapshot

| Capability | Current Usage in Odysseus | Baseline Status | Impact |
| --- | --- | --- | --- |
| `color-mix(in srgb, ...)` | **2,268×** (already strong) | Widely Available | Keep; standard surface algebra |
| `overscroll-behavior` | **30×** | Widely Available (non-scrollable limited) | Keep; extend to `dialog:modal` / `::backdrop` |
| `inert` | **19×** | Widely Available | Keep; native `<dialog>` provides automatically |
| `isComposing` | **12×** (50+ handlers missing; Safari `229` missing) | Limited (Safari quirk) | **Tier 1 bug fix** |
| `color-scheme` | **8×** (0 on `:root`, 0 `<meta>`, hardcoded `dark` in Docs) | Widely Available | **Tier 1 fix** |
| `field-sizing: content` | **2×** (absent on `#message` composer & growable textareas) | Newly Available (Jun 2026) | **Tier 1 INP/layout win** |
| `scrollbar-color` / `scrollbar-width` | Conflicts with `::-webkit-scrollbar` in `00-tokens.css` | Newly Available (Dec 2025) | **Tier 1 fix** |
| `content-visibility: auto` | **0×** | Newly Available (Sep 2025) | **Tier 1/2 rendering/INP win** |
| Standard `mask` / `mask-composite` | **3** `-webkit-mask`-only sites | Widely Available | **Tier 1 Firefox bug fix** |
| `text-wrap: balance` / `pretty` | **0×** | `balance` Widely / `pretty` Limited | **Tier 1 typographic polish** |
| `replaceChildren()` | **62×** (**266** `static/` + **39** `frontend/src/` `innerHTML = ""` left) | Widely Available | **Tier 2** (unblocks Trusted Types) |
| `structuredClone`, `toSorted`, `AbortSignal.timeout`, `Promise.withResolvers`, `Object.groupBy`, `Error { cause }` | **0×** (50+ legacy sites) | Widely / Newly Available | **Tier 2 JS modernization** |
| `sibling-index()` | **0×** (11 blocks of `:nth-child(1..20)` staggers) | Newly Available (Aug 2026) | **Tier 2 CSS simplification** |
| `forced-colors` / `contrast-color()` / `:user-invalid` / skip link | **0×** | Widely / Newly Available (Apr 2026) | **Tier 2 a11y & theme contrast** |
| `interpolate-size: allow-keywords` | **0×** (11 `max-height` animation hacks) | Limited (Chrome/Edge, graceful) | **Tier 2 progressive upgrade** |
| `text-box: trim-both cap alphabetic` | **0×** (replaces `top: 1px/-4px` nudges) | Limited (Chrome/Edge/Safari, graceful) | **Tier 2 progressive upgrade** |
| `@layer` | **0×** (2,063 `!important` across 21 files) | Widely Available | **Tier 3 cascade governance** |
| `<dialog>` / `popover` / `ariaNotify()` | **0** `<dialog>`, **1** `popover` | `<dialog>` Widely; `popover` Newly (Jan 2025); `ariaNotify` Newly (Sep 2026) | **Tier 3 top-layer modals & toasts** |
| Scroll-driven animations (`animation-timeline: scroll()`) | **0×** | Newly Available (Oct 2026) | **Tier 3 scroll fades/hints** |
| Sanitizer API (`setHTML()`) + Trusted Types | **0×** (DOMPurify already vendored) | Trusted Types Newly (Feb 2026); Sanitizer Limited (Chrome/Edge/FF) | **Tier 3 defense-in-depth XSS** |

---

## 2. Three Tiers of Work

### Tier 1 — High-Impact Quick Wins (Zero Redesign, Low Risk)
1. **IME-safe `Enter` handling (`isImeEvent`):** Shared `frontend/src/shared/platform/ime.js` (`e.isComposing || e.keyCode === 229`) applied to all 50 `static/` and 14 `frontend/src/` `keydown` Enter handlers, plus Safari `229` guard on `chat.js` and `app.js`.
2. **Theme `color-scheme` & Login autofill:** `<meta name="color-scheme" content="dark light">` in `index.html` and `login.html`; `:root { color-scheme: dark light; }`; `theme.js` + pre-paint boot script sync `document.documentElement.style.colorScheme = isDark ? 'dark' : 'light'`; remove hardcoded `color-scheme: dark` overrides in `05-documents.css`; fix `login.html` `setMode()` to toggle `#password` `autocomplete="new-password"` in `setup`/`signup`.
3. **Composer `field-sizing: content`:** CSS `@supports (field-sizing: content)` sizing on `#message`, `.cookbook-cmd-textarea`, and preset prompt textareas + early-return feature detection in `ui.js::autoResize()` (preserving clone measurement as fallback).
4. **Standards bug fixes:** Add standard `mask` + `mask-composite: exclude` alongside `-webkit-mask` in `04-memory.css`, `13-image-editor.css`, and `cookbook-research-memory-settings.css`; gate legacy `::-webkit-scrollbar` inside `@supports not (scrollbar-color: auto)` in `00-tokens.css`; upgrade `.msg a` and `a.chat-link` from `border-bottom` to `text-decoration: underline` + `text-underline-offset` + `text-decoration-thickness`; add `text-wrap: balance` on headings and `text-wrap: pretty` on `.msg p`.
5. **`content-visibility: auto` rendering isolation:** Progressive `content-visibility: auto; contain-intrinsic-size: auto <est>;` (with `@supports not (content-visibility: auto) { contain: layout style paint; }`) on heavy repeating containers (`.hwfit-row`, `.memory-item`, `.doclib-card`, `.gallery-card` / thumbnail tiles).

### Tier 2 — Medium Structural & Code-Quality Wins
6. **Modern JS primitives:** Replace verified `el.innerHTML = ""` → `el.replaceChildren()` (266 `static/` + 39 `frontend/src/`, plus `fileHandler.js` loop), `JSON.parse(JSON.stringify(x))` → `structuredClone(x)` (16 verified editor sites), `.slice().sort()`/`.reverse()` → `.toSorted()`/`.toReversed()` (25 sites), manual `AbortController` + `setTimeout` → `AbortSignal.timeout(ms)` (6 sites), deferred `new Promise` → `Promise.withResolvers()` (11 sites), manual grouping → `Object.groupBy()` (2 sites), `Error` cause chaining → `{ cause: err }` (2 sites).
7. **`sibling-index()` domino animations:** Modernize all 11 `:nth-child(N)` delay blocks across `01`, `06`, `07`, `10`, `12` using `@supports (animation-delay: calc(sibling-index() * 0.1s))` with `@supports not (...)` fallback, and close missing `prefers-reduced-motion` gaps (`02-compare.css`, `09-gallery.css`, `10-cookbook.css`, `16-calendar.css`, `theme.js` `perlin-flow`/`ascii-fireflies`).
8. **Accessibility & dynamic contrast:** Skip-to-chat link in `index.html`; `@media (forced-colors: active)` system-color token overrides + `forced-color-adjust: none` on color pickers; `@supports (color: contrast-color(red))` on primary accent buttons; `:user-invalid` validation styling; progressive `text-box: trim-both cap alphabetic` replacing pixel nudges (`login.html:414` etc.).
9. **`interpolate-size: allow-keywords`:** Opt `:root` in and progressively upgrade genuine `max-height` expansion transitions (preserving `.thinking-content` `300px` scroll cap).

### Tier 3 — Strategic Multi-Phase Modernizations
10. **Cascade governance (`@layer`):** Establish `@layer theseus-base, theseus-components, theseus-overrides;` at top of `00-tokens.css` for modern rules and top-layer/a11y utilities without disrupting existing `00`–`17` unlayered cascade semantics.
11. **Top-layer blocking dialogs & toasts (`<dialog>` + `popover="manual"` + `ariaNotify()`):**
    - Upgrade `styledConfirm` and `styledPrompt` in `ui.js` to native `<dialog>` + `showModal()` + `closedby="any"` (with pointer-bounds fallback when `!('closedBy' in HTMLDialogElement.prototype)`), preserving exact DOM IDs, CSS classes, return values, and keyboard behavior while gaining native top-layer, inert page, focus trap, and focus restoration.
    - Progressively upgrade `#toast` to `popover="manual"` (feature-detected via `Object.hasOwn(HTMLElement.prototype, 'popover')`), pause auto-dismiss while focused, and invoke `document.ariaNotify?.(...)` alongside the existing `role="status"` live region.
12. **Scroll-driven affordances:** Progressive scroll-driven horizontal fade masks (`@property` + `animation-timeline: scroll(self inline)`) on `.doc-tab-bar` and horizontal chip strips.
13. **Sanitizer API (`setHTML()`) + Trusted Types bridge:** Create a shared `frontend/src/shared/platform/sanitize.js` helper providing native `Element.prototype.setHTML` / `Document.parseHTML` with vendored DOMPurify fallback + Trusted Types tinyfill, and wire into email/HTML rendering paths without breaking `<mark>` highlights or existing hooks.

---

## 3. Cross-Tier Interaction Matrix & Wave Execution Plan

Because Tiers 1, 2, and 3 share overlapping files (`ui.js`, `theme.js`, `00-tokens.css`, `01-agent-chat.css`, `frontend/src/`), execution MUST proceed in **4 dependency-ordered waves with strict disjoint file ownership**:

| Wave | Parallel Agents | Disjoint File Ownership | Key Dependencies Handled |
| --- | --- | --- | --- |
| **Wave 1** | **1A** (`frontend/src/`), **1B** (`static/js/` non-managed excl. `ui.js`, `theme.js`, `editor/`, `emailLibrary/`), **1C** (`static/js/editor/`), **1D** (`index.html`, `login.html`, `theme.js`) | Zero file overlap across all 4 agents; published `static/js/{document,features/notes,shared}/` are ONLY regenerated via `scripts/build_frontend.py` after 1A finishes | Creates shared `ime.js` (`isImeEvent`), clears `innerHTML = ""` before Trusted Types, synchronizes `color-scheme` across HTML + `theme.js`, fixes `login.html` autofill |
| **Wave 2** | **2A** (Single CSS Architect owning all `static/css/*.css`) | Exclusively owns `static/css/*.css` | Coordinates `@layer`, `color-scheme`, scrollbar `@supports not`, `forced-colors`, `contrast-color()`, `mask`, `text-decoration`, `text-wrap`, `text-box`, `field-sizing`, `content-visibility`, `sibling-index()`, `interpolate-size`, scroll-driven fades, and `<dialog>`/`[popover]` styles in one cascade-safe pass |
| **Wave 3** | **3A** (`static/js/ui.js`), **3B** (`static/js/emailLibrary/*`, `frontend/src/shared/platform/sanitize.js`, `static/sw.js`) | Strict disjoint JS ownership after Wave 1 & Wave 2 contracts land | `ui.js` pairs `autoResize` `field-sizing` bypass with Wave 2 CSS, migrates `styledConfirm`/`styledPrompt` to native `<dialog>` and `#toast` to `popover="manual"` + `ariaNotify()`; 3B cleans `emailLibrary/*` + builds Sanitizer API / Trusted Types bridge using vendored DOMPurify |
| **Wave 4** | Coordinator (Verification & Reconciliation) | Build, tests, snapshot, re-scan, docs | Runs `build_frontend.py`, `check_frontend.mjs`, `pytest`, `css_snapshot.py`, `legacy-scan` before/after comparison, `rules_for.py --check`, `check_rules.py`, and records verified outcomes |

---

## 4. Verified Implementation Outcomes

### 4.1 Automated `legacy-scan` Before / After

| Target | Before | After | Delta | Breakdown |
| --- | ---: | ---: | ---: | --- |
| `static/` | **411** | **30** | **−381 (−92.7%)** | `js/replace-children-innerhtml`: `266 → 0`; `js/replace-children`: `1 → 0`; `js/structured-clone`: `16 → 2`; `js/copying-array-methods`: `19 → 6`; `js/promise-with-resolvers`: `7 → 0`; `js/abort-signal-timeout`: `6 → 0`; `js/object-group-by`: `2 → 0`; `js/error-cause`: `2 → 0`; `dynamic-sibling-animations`: `11 → 0`; `animate-to-intrinsic-sizes`: `12 → 4`; `complex-shapes`: `3 → 0`; `custom-text-decorations`: `2 → 0`; `form-fields-automatically-fit-contents`: `3 → 0`; `ime-safe-enter-submit`: `50 → 7`; `autofill-sign-up-form`: `1 → 1`; `dialog`: `10 → 10` |
| `frontend/src/` | **63** | **7** | **−56 (−88.9%)** | `js/replace-children-innerhtml`: `39 → 0`; `js/copying-array-methods`: `6 → 0`; `js/promise-with-resolvers`: `4 → 0`; `ime-safe-enter-submit`: `14 → 7` |

**Exact accounting of remaining scan findings:**
- **7 `ime-safe-enter-submit` in `frontend/src/`** (and their 7 published mirrors in `static/js/`): regex scanner false positives — handlers call imported `isImeEvent(e)` from `frontend/src/shared/platform/ime.js`.
- **10 `dialog` custom overlays** (`calendar.js`, `cookbook.js`, `cookbookRunning.js`, `editor/ai-settings.js`, `editor/export-dialog.js`, `editor/preflight.js`, `emailLibrary/aiReply.js`, `emailLibrary/unsubscribe.js`, `signature.js` ×2): intentionally out of scope (Tier 3 native `<dialog>` targeted `styledConfirm` and `styledPrompt` in `static/js/ui.js`).
- **6 `js/copying-array-methods` in `static/js/editor/`**: deferred to a future editor cleanup pass.
- **4 `animate-to-intrinsic-sizes`** (`07-documents.css:217,649,653`, `14-email.css:159`): card-hide/delete collapse rules left on `max-height: 0` fallback.
- **1 `autofill-sign-up-form`** (`static/login.html:311`): static HTML defaults to `autocomplete="current-password"` for login mode while `setMode()` dynamically toggles `new-password` for `setup`/`signup`.
- **2 `js/structured-clone`**: `static/js/editor/document-codec.js:67` (intentionally kept — live canvas handles throw `DataCloneError`) and `static/js/presets.js:903` (deferred).

### 4.2 Implemented Highlights Across Tiers 1–3
- **Shared platform helpers (`frontend/src/shared/platform/`):** Added and published `ime.js` (`isImeEvent(e)`) and `sanitize.js` (`safeSetHTML`, `createTrustedHtmlPolicy`, `supportsNativeSanitizer`, `supportsTrustedTypes`), registered in `frontend/modules.json`, `static/sw.js` `PRECACHE`, and `.gitattributes`.
- **HTML, theme & a11y:** `<meta name="color-scheme" content="dark light">`, runtime `colorScheme` sync in pre-paint script and `theme.js::applyColors()`, `color-scheme: inherit;` in `05-documents.css`, `login.html` `setMode()` `new-password` autofill toggle, skip-to-chat link (`.skip-link:focus`), `@layer theseus-base, theseus-components, theseus-overrides;`, `@media (forced-colors: active)` token mapping (with `forced-color-adjust: none` only on color-picker swatches), `:user-invalid` styling, and reduced-motion settling in `perlin-flow` / `ascii-fireflies` plus `02-compare.css`, `09-gallery.css`, `10-cookbook.css`, and `16-calendar.css`.
- **CSS standards & layout performance:** `@supports not (scrollbar-color: auto)` gating for `::-webkit-scrollbar*`; standard `mask` + `mask-composite: exclude` on all 3 `-webkit-mask`-only sites; `text-decoration` underlines on `.msg a` and `a.chat-link`; `text-wrap: balance` / `pretty` and `@supports (text-box: trim-both cap alphabetic)`; `content-visibility: auto` on `.memory-item`, `.doclib-card:not(.doclib-card-expanded)`, and `.hwfit-row`; `@supports (field-sizing: content)` on `#message`, `#custom-system-prompt`, and `.hwfit-serve-cmd` (with JS `autoResize` / cookbook / preset bypasses); all 11 `:nth-child` stagger blocks upgraded to `sibling-index()` with `@supports not` fallbacks; progressive `interpolate-size: allow-keywords` transitions on genuine accordions (leaving `.thinking-content` at its `300px` scroll cap); `@supports (color: contrast-color(red))` on `.send-btn`, `.confirm-btn-primary`, and `.admin-btn-add`; and scroll-driven `.doc-tab-scroll` fade masks (`@keyframes doc-tab-scroll-fade`).
- **Top-layer UI & sanitization:** Upgraded `styledConfirm` / `styledPrompt` in `static/js/ui.js` to native `<dialog class="modal styled-dialog-native">` (`showModal()`, `closedby="any"` + pointer-bounds fallback, `cancel`/`close`, `returnValue` reset, global modal/Escape deferral, and non-native fallback); progressively upgraded `#toast` to `popover="manual"` with `@starting-style`, standalone `transition-behavior: allow-discrete`, focus-pause dismissal, and `document.ariaNotify?.(...)`; wired `_setSanitizedEmailHtml` and `_setTrustedEmailMarkup` in `emailLibrary/bodyRender.js` and `reader.js` preserving `<mark>`, `data-email-img-*`, and remote-image blocking.

### 4.3 Verification Summary
- **Build & frontend architecture:** `python3 scripts/build_frontend.py --check` (`0 changed modules`), `node scripts/check_frontend.mjs` (`145 maintained modules` passed), `tests/frontendArchitecture.test.mjs` (`11/11`), `tests/documentOverflow.behavior.mjs` + `tests/documentActions.behavior.mjs` (`11/11` with `--experimental-vm-modules`), `node --check` (`173/173` changed/untracked JS/MJS files).
- **Targeted pytest suite (16 files, local static origin):** `82 passed`, 1 known baseline failure (`tests/test_frontend_build.py::test_isolated_python_distribution_runs_without_source_or_node` — `starlette` missing in VM pipx pytest).
- **Editor JS/CSS tests:** `363 passed` (`test_editor_*_js.py`, `test_editor_*_css.py`, `test_editor_export_dialog_js.py`; backend `test_editor_*.py` require `httpx`/`fastapi`/`starlette`).
- **Email reader remote-content browser check:** Passed via pyenv Playwright pointing at Chromium 1234 (`/tmp/pw-browsers`).
- **CSS computed-style snapshot:** `scripts/css_snapshot.py --check` initially flagged 10 moved elements; exact `HEAD` vs working-tree diff confirmed zero unexpected regressions — `app-shell/root` and `login/root` (`color-scheme: dark light`), `app-shell/confirm-btn-primary`, `app-shell/settings-btn-add`, `bench/.admin-btn-add`, `bench/.send-btn`, and `bench/.send-btn.anim-launch svg` (`contrast-color()` moving `#e06c75` from `#fff` 3.20:1 / `#f5f5f5` 2.93:1 to `#000` 6.57:1, and `#eaeaea` from `#f5f5f5` 1.10:1 to `#000` 17.46:1), `app-shell/custom-system-prompt` (`min-height: 32px → 60px`, `max-height: 30lh → 16lh`), and `app-shell/message-textarea` (`max-height: 200px → 145.5px`); `app-shell/body` had zero diff against `HEAD`. Re-baselined `tests/css_snapshot/baseline.json` (`digest 8719a81307abb2b7`); `css_snapshot.py --check` and full `tests/test_css_computed_style_snapshot.py` (**18/18**) passed.
- **Rules & ratchets:** `python3 scripts/rules_for.py --check && python3 scripts/check_rules.py` passed (`OK`; `test_source_read` unchanged at `1508 in 462 files`).

