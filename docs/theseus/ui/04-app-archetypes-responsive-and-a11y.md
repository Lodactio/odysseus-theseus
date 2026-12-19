# 04 — Built-in App Archetypes, Responsive/PWA & Accessibility

> Source anchors verified at `dev` (`d704b94`): `static/css/04-memory.css` through `cookbook-research-memory-settings.css`, `static/js/a11y.js`, `mobileBulkSelect.js`, `keyboard-shortcuts.js`, `platform.js`, `escMenuStack.js`, `ui.js`, `static/manifest.json`, `website/index.html`.

---

## 1. Visual Archetypes Across All 13+ Built-in Apps

Odysseus hosts a complete suite of built-in tools inside one shell. Future UI additions should pick the matching **archetype** below rather than inventing an ad-hoc shell, and preserve the boundary between **shared baseline chrome** and **intentional domain specializations**.

### 1.1 The Five Structural Archetypes

| Archetype | Reference Apps | Shell Geometry & Mechanics | Best Fit for Future Additions |
| --- | --- | --- | --- |
| **1. Tabbed Library Modal** | Memory, Skills, Document Library, Tasks, Research | `.modal-content` (`min(560–600px, 92vw)`, `78–85vh`), desktop `4vh` top-anchored, flat `.memory-tabs` underline strip, search + filter chips + bulk bar, vertical list of `.doclib-card` rows with in-place `:has(.expanded)` focus view. | Harness registry/catalog, prompt library, MCP server manager, skill/extension browser, evaluation history. |
| **2. Master-Detail / Split Workspace** | Settings (`min(1040px, 94vw)`), Calendar (`min(680px, 94vw)`), Gallery (`min(820px, 94vw)`) | Resizable left sidebar or horizontal splitter + right scrollable card/grid detail; uses `container-type: inline-size` to collapse sidebar into a top tab strip when narrow or half-tiled. | Harness configuration, prompt/context inspector, evaluation run comparator, structured admin consoles. |
| **3. Edge-Docked Companion Panel** | Notes (`min(880px, 92vw)` docked right via `applyEdgeDock`), Document Editor (body flex sibling) | Lives alongside `#chat-container`, shifts chat via `--right-dock-w` / `--left-dock-w` (with `10px` resize seam), floats freely when pulled loose, collapses to `#minimized-dock` chip. | Live context/token budget inspector, artifact viewer, live harness trace/console beside chat. |
| **4. In-Place Stage Takeover** | Compare (`.chat-container.compare-active`) | Replaces `#chat-history` inside `<main>` with a multi-column CSS Grid (`data-cols="2..8"`, capped at 4 cols) or stacked waterfall while reusing the bottom composer; collapses to `.compare-mobile-tabs` on `<= 768px`. | Side-by-side harness evaluation, multi-agent / multi-harness comparison runs. |
| **5. Full-Viewport Studio Takeover** | Image Editor (`:has(#gallery-editor-container:not(.ge-editor-windowed))`) | Escapes sidebar/rail (`100vw × 100vh`, `border-radius: 0`), 2-tier top menu + contextual `44px` options bar, left tool rail, center canvas + floating AI command bar, right inspector dock; toggleable back to windowed mode. | Only for specialized canvas/timeline studios that genuinely require full-viewport real estate. |

### 1.2 Built-in App Matrix (Baseline vs. Intentional Specializations)

| App | Desktop Width / Height | Primary Layout Pattern | Intentional Domain Specializations (Do Not Generalize Blindly) |
| --- | --- | --- | --- |
| **Memory** (`04-memory.css`) | `min(560px, 90vw)` × `78vh` | Tabbed Library + category chips + bulk select + inline edit | Subtle synapse sweep/pulse animations (`cookbook-research-memory-settings.css:45-64`) |
| **Documents Editor** (`05-documents.css`) | Body flex sibling (`max-width: 70vw`) | Tab bar (mask-fade scroll) + language picker + MD toolbar + visual/code split + version drawer | Side-by-side chat editing, S/M/L font tiers, Google-Docs-style inline suggestion cards, Email+Doc split seam (`06-admin-settings.css:1404`) |
| **Document Library** (`06`/`07`/`08`) | `min(600px, 92vw)` × `85vh` | Tabbed Library + scrollable lang chips + in-place expanded monospace preview | `:has(.doclib-card-expanded)` hides sibling rows to give full modal height to preview |
| **Skills** (`08-skills.css`) | Hosted in `#memory-modal` Skills tab | Filtered card list (`53px` header), pass/needs_work/fail/unknown badges, kebab menu | Audit-all progress bar, `skill-audit-pulse` border, green published dot |
| **Gallery** (`09`/`12-gallery.css`) | `min(820px, 94vw)` × `92vh` | Photos / Albums / Edit tabs + search (`↵` hint) + tag/album chips + thumbnail grid + inline detail swap | `:has(> #gallery-detail[style*="flex"])` keeps detail full-height even on small libraries |
| **Image Editor** (`13-image-editor.css`, `documents-gallery-editor.css`) | `100vw × 100vh` (or `.ge-editor-windowed`) | 2-tier Photoshop chrome, 3-column studio, custom `.ge-ctl-*` scrubby controls, Command Palette | Isolated darkroom canvas (`#0b0d10`), bridged back onto theme tokens via 3-part `body.ge-editor-open` pass (`documents-gallery-editor.css:1011-1328`) |
| **Cookbook** (`10-cookbook.css`, `11-tasks.css`) | `min(780px, 92vw)` | 5 tabs (Download / What Fits? / Serve / Running / Presets), sortable sticky hardware table + inline expandable `.hwfit-action-panel` (`border-left: 3px solid var(--red)`) | Traffic-light fit badges (`#50fa7b` / `#f1fa8c` / `#ffb86c` / `#ff5555`), per-server `--cookbook-server-color` glow dots, GPU kill popup |
| **Tasks** (`11-tasks.css`) | `min(600px, 92vw)` | Full-bleed `.tasks-tabs` + task cards + inline completed chat preview (`max-height: 220px`) + activity log | `.task-paused` `45deg` diagonal stripe + `opacity: 0.45`; sidebar/rail glow dots for fail (`--red`) vs done (`--green`) |
| **Email** (`14-email.css`) | Modal + standalone readers + Doc split | Folder/filter/search toolbar, circular done check, bulk select, mobile `56px` compose FAB | Aggressive HTML-mail reset (`14-email.css:1653-1680`), foldable quotes/signatures/AI summary, **chat-bubble thread view** (`.email-bubble-mine`/`.email-bubble-theirs`) |
| **Notes** (`14`/`15-notes.css`) | `min(880px, 92vw)` × `min(80vh, 820px)` (right-docked) + `#note-window-modal` (`min(640px, 92vw)`) | Quick-Add + Search + Label bar + Keep-style card grid; frameless rich-text note windows with `3px` `--note-ring` | **`--accent-warm` (`#d19a66`)** reserved for Goals & Today UI; **sepia archive tint** (`#b48a4a`); hover-only corner actions (revealed under `(hover: none)`) |
| **Calendar** (`15`/`16-calendar.css`) | `min(680px, 94vw)` × `88vh` | Toolbar + natural-language Quick-Add (`Q` shortcut, pure-CSS `:placeholder-shown` cycling hint) + Month/Week/Agenda view + draggable bottom day detail (`--cal-detail-h`) | Drag-to-create week ghost, layered `.cal-form` with Escape priority above modal close |
| **Research** (`17-research.css`, `cookbook-research-memory-settings.css`) | `min(560px, 90vw)` × `78vh` | `.research-tabs`, custom `.research-picker` dropdowns, job cards (`3px` category border + `49×29` thumb), rich visual reports | Animated conic-gradient orbit border on `.research-pane::after`, 5 category accents (`product`, `comparison`, `howto`, `landscape`, `factcheck`), in-chat Synapse |
| **Compare** (`02-compare.css`) | In-place `.chat-container` takeover | 2–4 col grid or stacked waterfall, 2-row pane header, streaming top progress rail, voting bar + Scoreboard | Diagonal herringbone header `clip-path` in sequential mode, animated blind-shuffle dice + 3-wave winner confetti, `@media print` export |
| **Settings & Theme** (`06`/`10`/`02`) | Settings `min(1040px, 94vw)` × `85vh` (`7vh` top); Theme floating modal (`65vh` mobile sheet) | Settings: searchable collapsible sidebar + `.admin-card` stack + scope badges. Theme: Browse/Customize + Peek | Settings is the reference **CSS Container Query** modal (`container-name: settings-modal`); Theme keeps `65vh` mobile cap so live chat preview stays visible |

### 1.3 Brand Alignment with `website/index.html`

`website/index.html` shares the exact default dark palette (`#282c34`, `#1e2228`, `#111`, `#9cdef2`, `#355a66`, `#e06c75`, `#50fa7b`, `#f0ad4e`), pure `Fira Code` monospace voice, `24×24px` dot-grid texture, two-sail sailboat SVG mark, *"Yours for the voyage."* tagline, and a minimized-dock-style terminal card. *(Note: `website/sft-style-contract.md` is an SFT training-data prose rubric, not a UI style guide.)*

---

## 2. Responsive, Mobile & PWA Design System

### 2.1 Canonical Breakpoints & Container Queries

Although 258 `@media` blocks exist across the legacy corpus (including scattered micro-breakpoints at `340–640px`), **future UI additions must standardize on two mechanisms**:

1. **Viewport Breakpoint — `768px` (Canonical Mobile Boundary, 109 existing blocks):**
   - CSS: `@media (max-width: 768px)` for mobile, `@media (min-width: 769px)` for desktop-only refinements.
   - JS: `window.innerWidth <= 768` *(note: `sidebar-layout.js` currently uses `< 768` — do not copy that 1px off-by-one)*.
   - Secondary narrow-desktop breakpoint if genuinely needed for multi-column tables/studios: `820px` (used by Image Editor, Cookbook, Doc Library) or `600px` for compact phones. **Never add new ad-hoc micro-breakpoints (`340px`, `460px`, `540px`, `620px`).**
2. **Component Width — CSS Container Queries (`container-type: inline-size`):**
   - Preferred over viewport queries for **any modal or panel that can be resized or half-screen tiled** (follow `.settings-modal-content` `@container settings-modal (max-width: 620px)`, `.doc-editor-pane` `container-name: docpane`, and `.chat-input-bar` `<= 340px`).
3. **Input Modality Queries:**
   - Touch-only affordances (revealing hover-hidden card actions, enlarging hit areas): `@media (hover: none), (pointer: coarse)`.
   - Desktop hover-only polish (preventing sticky tap hover): `@media (hover: hover) and (pointer: fine)`.

### 2.2 Mobile Sheet Hierarchy, Safe Areas & iOS Standalone PWA

- **Standard Tool Modals (`<= 768px`, `02-compare.css:166-365`, `17-research.css:2649-2702`):**
  - Transform into bottom-anchored sheets: `border-radius: 14px 14px 0 0`, centered `36×4px` grab handle (`::before`, `opacity: 0.25`), `max-height: 95dvh` (except `#theme-popup` at `65vh` for live background preview, and `#styled-confirm-overlay` which remains centered).
  - Finger-tracking swipe-down dismiss (`ui.js:1094-1296`: `50px` threshold, `0.3px/ms` velocity, `0.35` rubber resistance).
- **Full-Screen Workspace Sheets (`<= 768px`, Documents & Notes, `17-research.css:2696-2701`):**
  - `position: fixed; inset: var(--sheet-top) 0 0; height: calc(var(--app-height) - var(--sheet-top)); border-radius: 14px 14px 0 0;` — clears Dynamic Island/status-bar blur via `--sheet-top` and honors iOS standalone `100lvh` via `--app-height`.
- **Never write `100vh` on mobile overlays:** Always use `var(--app-height)` / `dvh` plus `var(--safe-bottom)` so Firefox Android URL bars and iOS standalone home indicators never clip footers or composers.
- **Virtual Keyboard (`init.js:371-415`, `00-tokens.css:100, 155`):** `:root.keyboard-open` zeros `--safe-bottom` and shrinks `body` to `--keyboard-viewport-height`. Focused inputs inside modals auto-scroll to center after `300ms` (`ui.js:1350-1389`, opt-out via `data-keyboard-scroll="off"`).
- **iOS Safari Focus-Zoom Prevention (`17-research.css:1651-1699`):** Any new `<input>` or `<textarea>` used on mobile MUST receive `font-size: 16px` under `@supports (-webkit-touch-callout: none)` + `@media (hover: none) and (pointer: coarse)` so focusing it does not zoom the viewport.
- **Touch Target Floor:** All interactive buttons, icon actions, and dropdown items in new UI MUST scale to at least **`44×44px`** under `(pointer: coarse)` or `<= 768px` *(do not repeat legacy `24–32px` mobile buttons or `6×6px` checkboxes)*.
- **Mobile Bulk Select (`static/js/mobileBulkSelect.js`):** Supports `450ms` long-press (`10px` slop, `navigator.vibrate(15)`) on touch devices `<= 768px` to enter bulk-select mode on card lists.
- **Desktop → Mobile Degradation:** `tileManager.js` and `modalSnap.js` edge-docking are strictly disabled on `<= 768px`; `#minimized-dock` switches to `40×40px` icon pucks with chain physics and peel-to-float; `#sidebar` becomes a fixed swipe-open drawer.

---

## 3. Accessibility & Keyboard Interaction System

### 3.1 Semantic Authoring (Do Not Rely on `a11y.js` Patching)

`static/js/a11y.js` retrofits legacy click-only `<div>` controls (injecting `tabindex="0"`, `role="button"`, Enter/Space activation, `.settings-label` pairing, and `role="dialog" aria-modal="true"` on `.modal-content`). **For all new UI:**
- Use native `<button type="button">`, `<a href>`, `<label for="...">`, and `<input>` elements directly — never click-only `<div>`s.
- Give every icon-only button an explicit `aria-label` (not just `title`) and mark decorative SVGs `aria-hidden="true"`.
- Include `role="dialog" aria-modal="true" aria-labelledby="<header-id>"` directly on new custom modal templates, or reuse `styledConfirm` / `styledPrompt` (which use native `<dialog>` with `showModal()` and `closedby="any"`), and manage keyboard focus cleanly (focus first interactive control or dialog heading on open, trap `Tab` inside blocking dialogs, and restore trigger focus on close).
- Use `role="status" aria-live="polite"` for asynchronous status updates, and avoid nesting interactive controls inside clickable card wrappers (triggers axe `nested-interactive`).

### 3.2 Keyboard Arbitration, Shortcuts & AltGr Safety

- **Single-Layer LIFO Escape (`escMenuStack.js` + `ui.js:1447-1573` + `keyboard-shortcuts.js:81`):**
  Every Escape press dismisses **exactly one** topmost layer in order:
  1. Visible `[id$="-bulk-cancel"]` bulk-selection bar (name new bulk cancel buttons `*-bulk-cancel` to get this automatically).
  2. `escMenuStack.dismissTopEscapeLayer()` (LIFO menus, popovers, and expanded cards registered via `bindMenuDismiss` / `bindExpandedCardDismiss`).
  3. Calendar inline `.cal-form` → legacy bulk bars → (guard: skip if focus is inside `INPUT`/`TEXTAREA`/`contenteditable`) → expanded cards → expanded thinking blocks → hovered floating window → inner Settings forms → topmost visible `.modal`.
- **Space Hover Action (`ui.js:254-283`):** Outside inputs (and outside Image Editor), pressing `Space` toggles a hovered card, restores a hovered dock chip, or minimizes a hovered registered window (opt out with `data-space-minimize="off"`).
- **Global Shortcuts & International Keyboards (`keyboard-shortcuts.js`, `platform.js`):**
  - Respect customizable `window._odysseusKeybinds` (`Ctrl/Cmd+K` search, `Ctrl+Alt+B` sidebar, `Ctrl+Alt+N` new session, `Ctrl+,` active tool window, `Ctrl+/` focus composer).
  - Always check `isAltGrEvent(e)` (`platform.js`) on any `Ctrl+Alt` binding so AZERTY/QWERTZ users typing `@ # { } [ ] €` never trigger destructive shortcuts.

### 3.3 Contrast, Dyslexia Support & Known Gaps

- **Focus Ring:** Inherit the global `:focus-visible { outline: 2px solid var(--red); outline-offset: 2px; }` (`01-agent-chat.css:6723`). Never suppress `:focus-visible`.
- **Light Theme Contrast Hygiene:** Because `:root.light` is not toggled at runtime and light themes (`light`, `cute`, `porcelain`) run through `--bg`/`--fg`/`--panel`/`--border`/`--red`, avoid hardcoded `#fff` text over light accent fills and avoid secondary text below `opacity: 0.55` / `color-mix(in srgb, var(--fg) 55%, transparent)` for readable labels.
- **OpenDyslexic Compatibility:** Never hardcode `font-family` on prose/form inputs inside chat/workspace unless intentionally monospace (code/diffs/logs) — inherit `--font-family` so `OpenDyslexic` applies cleanly.
- **Accessibility Baseline & Remaining Gaps:** `static/index.html` includes a `.skip-link` targeting `main#chat-container[tabindex="-1"]`, `00-tokens.css` defines `@media (forced-colors: active)` system-color token overrides (preserving `forced-color-adjust: none` only on color-picker swatches), and `styledConfirm`/`styledPrompt` use native `<dialog>` top-layer focus trapping and restoration. Remaining gaps are `Tab` focus trapping on legacy non-`<dialog>` custom overlays and `prefers-contrast` refinements; do not worsen them.
