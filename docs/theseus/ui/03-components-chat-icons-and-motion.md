# 03 — Components, Chat/Agent UI, Iconography & Motion Language

> Source anchors verified at `dev` (`d704b94`): `static/css/01-agent-chat.css`, `02-compare.css`, `03-agent-chat.css`, `06-admin-settings.css`, `11-tasks.css`, `17-research.css`, `static/js/ui.js`, `chatRenderer.js`, `streamingRenderer.js`, `streamingSegmenter.js`, `spinner.js`, `researchSynapse.js`, `modelPicker.js`, `slashAutocomplete.js`, `escMenuStack.js`, `langIcons.js`, `searchProviderIcons.js`, `providers.js`, `frontend/src/shared/actionMenuOrder.js`.

---

## 1. Primitive Component Specification

### 1.1 Base Form Controls (`01-agent-chat.css:1788-1829`)

- **Shared baseline (`input, textarea, button, select`):** `background: var(--bg); color: var(--fg); border: 1px solid var(--border); padding: 6.9px; border-radius: 4px; transition: background 0.08s, border-color 0.08s, color 0.08s, opacity 0.08s`. Hover raises border to `var(--fg)` and surface to `var(--panel)`.
- **Standard heights:** `input[type="text"]`, `button`, `select` → `32px`; `textarea` → `min-height: 32px; max-height: 30lh; resize: none`.
- **Global keyboard focus:** `:focus-visible { outline: 2px solid var(--red); outline-offset: 2px; }` (`01-agent-chat.css:6723-6726`). Never strip `:focus` outlines without a clear `:focus-visible` indicator.

### 1.2 Buttons

| Variant | Canonical Classes | Geometry & Visual Style | States |
| --- | --- | --- | --- |
| **Dialog Primary / Secondary / Danger** | `.confirm-btn-primary`, `.confirm-btn-secondary`, `.confirm-btn-danger` (`01-agent-chat.css:6513-6537`) | `min-height: 32px; padding: 3px 16px 5px; border-radius: 4px; font-size: 0.85rem` (mobile `flex: 1; border-radius: 8px`). Primary: `bg: var(--red); color: #fff`. Secondary: `bg: var(--bg); border: 1px solid var(--border)`. Danger: `bg: var(--color-danger); color: #fff`. | Primary hover `brightness(1.15)`; Danger hover `var(--color-error)`. |
| **Compact Toolbar / Settings** | `.admin-btn-add`, `.admin-btn-sm`, `.admin-btn-delete` (`06-admin-settings.css:617-667`) | `font-size: 11px; border-radius: 6px`. Add: accent fill, `color: var(--bg); font-weight: 600; padding: 4px 10px`. Sm: `bg: var(--panel); padding: 3px 8px`. Delete: transparent, `border: 1px solid color-mix(in srgb, var(--color-error) 27%, transparent)`. | Disabled: `opacity: 0.5; cursor: not-allowed`. Delete hover fills solid `var(--color-error); color: #fff`. |
| **Icon / Ghost Action** | `.input-icon-btn` (`01-agent-chat.css:2757-2780`) | Transparent, `padding: 6px; border-radius: 8px; opacity: 0.5` (mobile `>= 44×44px`). | Hover `opacity: 0.8`; active `opacity: 1; bg: color-mix(in srgb, var(--fg) 9%, transparent)`. |
| **Window Control Circle** | `.close-btn`, `.modal-close`, `.modal-minimize-btn` (`01-agent-chat.css:6308-6389`) | `24×24px; border-radius: 999px; background: transparent`. Close `×` rendered via `::before` masked `10×10` SVG. | Hover `bg: color-mix(in srgb, var(--fg) 10%, transparent)`. |
| **Multi-Mode Composer CTA** | `.send-btn` (`01-agent-chat.css:3016-3159`) | `32×32px; border-radius: 8px` (mobile `48×48px; border-radius: 12px`). Morphs cleanly across `send`, `newchat` (`68px` pill), `mic-mode`, `streaming` (`.processing` siren / `.receiving` quarter-turn stop), `recording`, `send-pending`. | Icon swaps use spring `cubic-bezier(0.34, 1.56, 0.64, 1)`. |
| **Mobile Scroll-Collapsing FAB** | `.email-lib-fab` (`06-admin-settings.css:1206-1307`) | `56px` pill FAB collapsing to a `56×56px` circle on scroll. | Collapse uses `cubic-bezier(0.4, 0, 0.2, 1)`. |

### 1.3 Toggles, Radios, Checkboxes & Sliders

- **Toggle Switch (Canonical Geometry):** `30×16px` pill track (`border-radius: 8px`, inactive `color-mix(in srgb, var(--fg) 50%, transparent)`, active `var(--red)`), `12×12px` circular thumb translating `14px` over `0.08s` (`.admin-switch` / `.admin-slider`, `.toggle` / `.slider`). For `role="switch"` buttons, use `.chat-context-toggle` (`32×18px`, `border-radius: 999px`).
- **Radio:** `.radio-option` (`01-agent-chat.css:6819-6864`) — `18×18px` circle, `2px solid var(--border)`, checked solid `var(--red)`, focus halo `0 0 0 2px color-mix(in srgb, var(--red) 30%, transparent)`.
- **Checkbox:** Prefer native checkboxes with `accent-color: var(--red)` for forms, or the **`14×14px` circular dot checkbox** (`documents-gallery-editor.css:1018-1045`) for selection checklists. *(Avoid creating a 9th custom `appearance: none` dialect — 8 already exist across legacy files.)*
- **Range Slider:** `.preset-range` (`03-agent-chat.css:2647-2694`) — `6px` track (`var(--border)`, `border-radius: 4px`), `18×18px` circular thumb (`var(--red)`, `2px solid var(--panel)`, `0 1px 4px rgba(0,0,0,0.2)`).

### 1.4 Tabs, Segmented Controls, Cards & Badges

- **Flat Underline Tabs (Canonical for Modals):** `.memory-tabs` / `.memory-tab` (`04-memory.css:191-222`) or `.admin-tabs` / `.admin-tab` (`11-tasks.css:1780-1805`) — `1px solid var(--border)` bottom rule, `padding: 6px 14px; font-size: 12px; border-bottom: 2px solid transparent`, active text and underline in `var(--red)` (`transition: 0.1s`). Optional count pill: `min-width: 16px; height: 16px; border-radius: 8px`.
- **Sliding Segmented Pill:** `.mode-toggle` (`01-agent-chat.css:3161-3242`) — `28px` height (`34px` mobile), `border-radius: 10px`, sliding `::before` indicator (`50%` or `33.3333%` for `.mode-toggle-three`) with `0.3s cubic-bezier(0.34, 1.56, 0.64, 1)`.
- **Section Card:** `.admin-card` (`05-documents.css:3193-3217`) — `background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin-bottom: 10px`; header `h2` (`14px; font-weight: 600; letter-spacing: -0.03em; border-bottom: 1px solid color-mix(in srgb, var(--border) 40%, transparent)`). Destructive grouping uses `.admin-danger-card`.
- **List/Library Card:** `background: color-mix(in srgb, var(--fg) 3%, transparent); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px`. For focus-in-place expansion, follow `.doclib-grid:has(.doclib-card-expanded) > .doclib-card:not(.doclib-card-expanded) { display: none; }` (`07-documents.css:213`) paired with `bindExpandedCardDismiss()` (`escMenuStack.js`).
- **Badges & Chips:** Rectangular metadata badge `font-size: 10px; padding: 2px 6px; border-radius: 4px` (`.admin-badge`); rounded filter/tag chip `padding: 2px 10px; border-radius: 999px; font-size: 10px` (`.doclib-chip`, `.cmp-model-meta-chip`).

### 1.5 Popovers, Context Menus & Action Ordering

- **Popover Surface:** `.dropdown` (`01-agent-chat.css:7334-7450`) — `border-radius: 10px; padding: 6px; min-width: 220px; backdrop-filter: blur(12px); animation: dropdown-in 0.15s ease-out`. Compact items: `padding: 6px 8px; font-size: 11px; border-radius: 8px` (mobile `min-height: 44px`).
- **Mandatory Menu Ordering (`frontend/src/shared/actionMenuOrder.js`):** Sort every context/kebab menu with `orderActionMenuItems(items)` so destructive and common verbs always appear in consistent order:
  - `100` primary/default → `200` Rename → `400` Favorite/Pin → `500` Copy/Clone → `550` Export/Download → `600` Move → `650` Select (with canonical `SELECT_MENU_ICON` 14×14 dot-in-circle SVG) → `700` Archive/Restore → `900` Delete/Remove/Trash/Spam → `1000` Cancel.
- **Mandatory Layer Registration (`static/js/escMenuStack.js` + `toolWindowZOrder.js`):**
  - Portal popups inside modals MUST set `el.style.zIndex = String(topPortalZ())`.
  - Register every menu with `bindMenuDismiss(menuEl, onDismiss)` and tear down via `dismissOrRemove(menuEl)` (never raw `menuEl.remove()`).

### 1.6 Toasts, Confirm/Prompt Dialogs, Empty States & Loading

- **Toasts (`showToast` / `showError` in `static/js/ui.js`, `01-agent-chat.css`):**
  - Single `#toast` anchored top-right (`top: calc(16px + var(--safe-top)); right: calc(16px + var(--safe-right)); z-index: 10070`), `240–420px` wide, `border-radius: 8px`, `border-left: 3px solid var(--red)`, `backdrop-filter: blur(12px)`.
  - Progressively upgraded to `popover="manual"` (feature-detected via `Object.hasOwn(HTMLElement.prototype, 'popover')`) with `@starting-style` and standalone `transition-behavior: allow-discrete`, pauses auto-dismiss while focused, and calls `document.ariaNotify?.(...)` alongside the existing `role="status"` live region.
  - Asymmetric slide: enters from right (`0.45s cubic-bezier(0.22, 1, 0.36, 1)`), exits left (reverses when right-docked Notes pane is open; moves bottom-center when Image Editor is open). Touch swipe-to-dismiss (`70px`).
  - Defaults: `1200ms` (simple message), `5000ms` (options with actions), `6000ms` (`showError`), capped at `2500ms` inside Image Editor. Supports `leadingIcon: 'check' | 'spinner'`, primary `action` + `<kbd>` `actionHint`, and `secondaryAction`.
- **Confirm & Prompt Dialogs (`styledConfirm` / `styledPrompt`, `ui.js`):**
  - Reuse these instead of browser `confirm()`/`prompt()` or custom overlays. Built on native `<dialog class="modal styled-dialog-native">` with `showModal()`, `closedby="any"` (plus pointer-bounds fallback when `!('closedBy' in HTMLDialogElement.prototype)`), `cancel`/`close` handlers, `returnValue` reset, and `::backdrop` (`rgba(0,0,0,0.5)` + `blur(4px)` + `overscroll-behavior: contain`).
  - Native `<dialog>` provides top-layer rendering, inert background, focus trap, and focus restoration; the non-`showModal` fallback retains `role="dialog"`, `aria-modal="true"`, `styled-dialog-fallback-open`, Tab trapping, and `_prevFocus` restoration. Global modal z-index promotion and the capture-phase Escape listener defer to open native modal dialogs.
- **Auto-Growing Textareas & Accent Contrast:**
  - `#message`, `#custom-system-prompt`, and `.hwfit-serve-cmd` use `@supports (field-sizing: content)` with `min-block-size`/`max-block-size` bounds (JS `autoResize()` and cookbook/preset resize hooks bypass scrollHeight measurement when active).
  - Primary accent buttons (`.send-btn`, `.confirm-btn-primary`, `.admin-btn-add`) use `@supports (color: contrast-color(red))` to compute high-contrast foreground ink dynamically across themes.
- **Empty & Loading States:**
  - Empty text: `padding: 32px 16px; font-size: 12px; font-style: italic; color: color-mix(in srgb, var(--fg) 35%, transparent)` (`.doclib-empty`), optionally paired with `emptyStateIcon('smiley' | 'sad' | 'neutral')` (`ui.js:1018-1035`).
  - Library loading row: `createLoadingRow(text, 16)` (`spinner.js`, styled by `.lib-loading-row`, `08-skills.css:871-901`) — centered 16px whirlpool + `color-mix(in srgb, var(--fg) 45%, transparent)` caption.
  - Skeletons: `10px` pill bars (`.session-skeleton-line`) or `160×120px` media frames (`.attach-image-skeleton`) shimmering at `1.25s ease-in-out infinite`.

---

## 2. Chat & Agent Visual Language

### 2.1 Message Bubbles, Role Headers & Footers (`chatRenderer.js`, `01-agent-chat.css`, `03-agent-chat.css`)

- **Bubble Geometry (centered inside `--chat-max: 800px`):**
  - `.msg-user`: right-aligned, `width: fit-content; max-width: 85%`, tail corner bottom-right (`border-radius: 18px 18px 0 18px`), `bg: var(--user-bubble-bg, color-mix(in srgb, var(--fg) 8%, var(--bg)))`. Queued follow-ups add `.msg-user-queued` (`opacity: 0.62`, dashed accent border, `.queued-pill`).
  - `.msg-ai`: left-aligned, `width: 85%` (mobile `100%`), tail corner bottom-left (`border-radius: 18px 18px 18px 0`), `bg: var(--ai-bubble-bg, var(--panel))`. Consecutive agent rounds append `.msg-continuation` (`margin-top: 2px`).
  - `.msg-system`: frameless `border-left: 2px solid var(--border); padding: 6px 12px`.
- **Role Header & Provenance:** `.msg .role` displays a `12×12` provider logo SVG (`providers.js`) or an `8px` deterministic HSL hash dot (`--model-dot`), model/route label (`requested -> actual`), and clicks open `.ctx-popup` (serving provider, live context window, max tokens, pricing). User headers show `.user-mode-pill` (`agent` / `chat` / `research`, plus `auto` badge on auto-escalation) and `.role-timestamp` (`0.7rem`).
- **Adaptive MRU Footer (`.msg-footer`):** Renders the `_MAX_VISIBLE = 2` most-recently-used action buttons inline + `···` overflow menu (persisted in `localStorage`), alongside `.memory-used-pill`, clickable `.response-metrics` (`tok/s`, cost, elapsed), and `.ctx-ring` (`14×14` SVG gauge turning green `<70%`, `#ff9900` `>=70%`, red `>=85%` with a `Compact context` CTA).

### 2.2 Rich Content, Thinking Blocks & Agent Timelines

- **Markdown & Code Blocks (`markdown.js`, `03-agent-chat.css:109-265`):**
  - Headings (`h1` `1.15em` → `h6` `0.95em`), GitHub alert callouts (`[!NOTE|TIP|IMPORTANT|WARNING|CAUTION]`), horizontally scrollable tables, lazy-loaded **KaTeX** (`1.1em`), **Mermaid** (`theme: 'dark', securityLevel: 'strict'`), and sandboxed `.chat-svg-visual` iframes.
  - Code blocks (`pre`, `Fira Code 11px`) expose hover-revealed top-right `28×28px` (mobile `44×44px`) action buttons: Copy (`.copy-code`, turns green with `code-copy-pulse`), Edit (`.edit-code`), and Run (`.run-code` for Python/JS/HTML/Shell, injecting `.code-runner-output` below).
- **Thinking / Reasoning Accordion (`.thinking-section`, `03-agent-chat.css:991-1132`):**
  - `border-radius: 8px; border: 1px solid color-mix(in srgb, var(--red) 30%, transparent); background: color-mix(in srgb, var(--red) 5%, transparent)`.
  - Header shows elapsed time + estimated tokens in `11px tabular-nums` and a `180deg`-rotating `▼` chevron; body transitions `max-height: 0 -> 300px` (`0.3s ease`) and remembers expansion state per content hash (LRU 200).
- **Agent-Thread Timeline (`.agent-thread`, `03-agent-chat.css:1372-2095`):**
  - Connected by a vertical `2px` rail (`left: 5px; color-mix(in srgb, var(--red) 18%, transparent)`), extending into adjacent bubbles (`.has-top`, `.has-bottom`, `.has-ask-user-bottom`). While `.streaming`, `::after` pulses a `4px` traveling synapse light down the rail (`0.8s ease-in-out infinite`).
  - Each `.agent-thread-node` sits at an `8px` rail dot (`thread-pulse 1.5s` when `.running`), showing status glyph (`▶`/`✓`/`✗`) + `12×12` tool SVG + uppercase tool name + running `.agent-thread-wave` (`▁▂▃` @ `100ms`) + live cooking timer (`50ms`, hundredths) + collapsible output (`<details class="agent-tool-output">`), unified diffs (`.agent-tool-diff`: `#2ecc71` add / `#e74c3c` del at 22%), streaming stdout tails (`.agent-thread-tail`, `max-height: 140px`), and foldable `.private-browser-preview` screenshots.
- **Ask-User & Tool Approval Cards (`.ask-user-card`, `17-research.css:1988-2200`):**
  - Left-aligned `85%` card (`border-radius: 18px 18px 18px 0`) with optional `2×18px` top rail attachment (`.ask-user-card-attached`) directly below `.agent-thread`.
  - Options are `min-height: 39px; border-radius: 8px`. **Safety convention:** when `data-ask-user-kind="tool_approval"`, numeric keyboard shortcuts (`1–3`) and free-text "Other" input are explicitly disabled to require deliberate clicks.
- **Composer, Model Picker & Slash Autocomplete:**
  - `.chat-input-bar` (`max-width: 800px; border-radius: 16px; padding: 10px 12px; container-type: inline-size`; hides `.mode-toggle` at container `<= 340px`; switches to dashed accent border in Plan mode).
  - `modelPicker.js` opens a drop-up `.model-picker-menu` (`260–360px`, sticky search, Favorites, Recent top 5, collapsible provider groups with domino entrance, stale/offline models at `opacity: 0.45`).
  - `slashAutocomplete.js` floats `#slash-autocomplete` (`z-index: 9000`, `clamp(280px, textareaWidth, 520px)`, max 14 visible items, circular `stepWrappedOption()` navigation, dynamically merging `/api/skills/slash-catalog`).

---

## 3. Iconography & Odyssey Brand Motifs

### 3.1 Inline SVG Standard

Every new UI icon should follow these exact attributes (no external icon-font CDNs):

```html
<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor"
     stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  ...
</svg>
```

- **Size ladder:** `10px` micro chevrons (`stroke-width="3"`), `12px` agent tools / footer actions / provider logos, `13–14px` menu items / `langIcons.js` / `emptyStateIcon`, `16px` send button / attach cards / modal header icons, `18px` compare toolbar.
- **Stroke weight ladder:** `2` default; `1.5` document/attachment cards; `2.15–2.5` high-emphasis actions (send, check, link); `3` at `10px`.
- **Reusable Icon Registries (check before authoring new SVGs):**
  - `static/js/langIcons.js` — 25 language/file silhouettes + 15 aliases (`14×14`, `stroke-width="2"`).
  - `static/js/searchProviderIcons.js` — 8 search engine glyphs (`fill="currentColor"`).
  - `static/js/providers.js` — 19 AI vendor/model logos (`viewBox="0 0 24 24" fill="currentColor"`).
  - `static/js/compare/icons.js` — Compare action glyphs + `WAVE_FRAMES`.
  - `frontend/src/shared/actionMenuOrder.js` — `SELECT_MENU_ICON`.

### 3.2 Signature Nautical & Kinetic Motifs

| Motif | Where Used | Implementation |
| --- | --- | --- |
| **Two-Sail Ship & Wave** | Favicon, `#welcome-screen`, `login.html`, `website/index.html` ("Yours for the voyage.") | `viewBox="0 0 32 32"`: two sails (`100%` + `60%` opacity) over quadratic wave `M4 24Q10 20 16 24Q22 28 28 24`, tinted to active `--red`. Sub-routes swap to tinted `32×32` tool icons. |
| **Archimedean Whirlpool** | Primary loading spinner (`spinner.js:137-270`), `#dock-trash-zone` burst | DPR-scaled Canvas spiral (`2.7` turns, `84` segments, `1100ms`/rot, `maxR * frac^0.82`), caches `--red`/`--border`, pauses on `visibilitychange`, self-cleans if detached (`2000ms`). |
| **Block & Sine Waves** | Boot loader, `.agent-thread-wave`, compaction indicator, `spinner.js` | Block glyphs (`▁▂▃..▃▂▁`) stepping at `100–150ms`; `50×18` DPR Canvas `sinewave` with crest dot. |
| **Research Synapse & ASCII Field** | Deep Research live bubble (`researchSynapse.js`), `ascii-fireflies` backdrop | `520×220` live radial SVG graph (concentric dashed orbits, firing edges) + `52×12` 15 FPS luminance-sampled ASCII ramp (` .,:;irsXA253hMHGS#9B&@`). |

---

## 4. Motion, Streaming Smoothness & Reduced Motion

### 4.1 Duration & Easing Scale

| Tier | Duration | Signature Curve | Use For |
| --- | --- | --- | --- |
| **Micro / Form** | `80ms–100ms` | linear / `ease` | Base input/button hover, toggle slide, underline tab swap, overflow menu pop |
| **Standard State** | `120ms–150ms` *(dominant: 658×)* | `ease` / `ease-out` | Chips, dropdown entrance (`dropdown-in`), hover elevation, focus transitions |
| **Structural Shift** | `160ms–200ms` | `cubic-bezier(0.22, 0.61, 0.36, 1)` | Body padding / `.chat-container` dock margin shifts, model picker roll-up, footer entrance |
| **Tactile Spring** | `220ms–400ms` | `cubic-bezier(0.34, 1.56, 0.64, 1)` | `.mode-toggle` pill slide, `.send-btn` icon morph, `tileManager` snap, `.adm-check-dot` hover, compare dice |
| **Domino Stagger** | `200ms–300ms` (capped at 20 items) | `cubic-bezier(0.22, 1.61, 0.36, 1)` | Sidebar section collapse/expand, model picker groups, library/hwfit row cascades |
| **Disclosure / Sheet** | `250ms–300ms` | `ease` / `cubic-bezier(0.22, 1, 0.36, 1)` | Thinking accordion, message entrance (`msg-enter`), mobile bottom sheets (`cubic-bezier(0.2, 0.9, 0.3, 1.05)` snap-back) |
| **Toast Slide** | `350ms` opacity / `450ms` transform | `cubic-bezier(0.22, 1, 0.36, 1)` | `#toast` asymmetric enter/exit |

**Global `@keyframes` Rule:** All **169** `@keyframes` across the 21 CSS files share one flat global namespace, strictly enforced by `tests/test_stylesheet_keyframe_uniqueness.py`. Prefix every new keyframe with its feature slug (e.g., `harness-panel-in`).

### 4.2 Streaming Smoothness Pattern

When streaming model or harness output in new UI, follow `streamingRenderer.js` + `streamingSegmenter.js` rather than re-writing full `innerHTML` per chunk:
1. Partition the DOM around a `<!--tail-->` marker: freeze completed blocks (highlighting code once) and only re-parse the mutable tail at `requestAnimationFrame` cadence.
2. Stream open code fences via zero-reparse `Text.appendData()` directly into the active `<code>` text node.
3. Wrap newly appended prose text nodes in `<span class="token-new">` (`token-fade 0.4s ease-out`, disabled under reduced motion).
4. Pair `overflow-anchor: none` with `captureHistoryScroll()` / `restoreHistoryScroll()` (`ui.js:591-670`) whenever replacing live DOM at stream end.

### 4.3 `prefers-reduced-motion` Policy

There is **no global `* { animation-duration: 0.01ms }` blanket reset** — reduced motion is maintained per feature (**32** `@media (prefers-reduced-motion: reduce)` blocks across **16** stylesheets, plus JS checks in `bgEffectClock.js`, `chat.js`, `settings/navigation.js`, and `research-ascii-variants.js`).
- **Rule for every new animation or JS timer loop:** Add a paired `@media (prefers-reduced-motion: reduce)` block disabling infinite pulses, spring overshoots, domino staggers, and slide transitions (switching to instant state changes or static frames), and guard JS canvas/scroll animations with `window.matchMedia('(prefers-reduced-motion: reduce)').matches`.
- **Modern stagger & disclosure upgrades:** The 11 `:nth-child` domino stagger blocks (`01`, `06`, `07`, `10`, `12`) use `@supports (animation-delay: calc(sibling-index() * 0.01s))` with `@supports not` fallbacks; genuine `max-height` accordions (`.memory-tidy-removing`, `#cookbook-dl-tab-fold-body`, `.more-list-expanded`, `.sources-content`, `.admin-priv-panel`, `.mcp-tools-panel`, `.cal-form-details`) progressively upgrade via `@supports (interpolate-size: allow-keywords)` and set `interpolate-size: allow-keywords` on those selectors. `:root` keeps the initial `numeric-only` value so library cards with `transition: all` do not interpolate flex and height (`.thinking-content` retains its `300px` scroll cap).
- **Remaining reduced-motion gaps not to replicate:** `spinner.js` and `researchSynapse.js` still lack reduced-motion guards (`02-compare.css`, `09-gallery.css`, `10-cookbook.css`, `16-calendar.css`, and `theme.js`'s `perlin-flow`/`ascii-fireflies` now guard reduced motion).
