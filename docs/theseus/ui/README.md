# Odysseus-Theseus UI Design Language & Frontend Guide

> **Status:** Source-verified baseline (`dev` at `d704b94`, 2026-12-19). Audited across `static/index.html`, `static/login.html`, all 21 stylesheets (`static/css/*.css`, 58,020 lines), `static/js/`, `frontend/src/`, `website/index.html`, and the CSS/manifest test suite.
>
> **Scope:** Documents the observable visual design language, DOM/template architecture, component grammar, motion system, and engineering constraints of Odysseus-Theseus to guide all future UI additions. Per [AGENTS.md](../../../AGENTS.md), do not redesign or rearrange the existing frontend without explicit authorization — extend *within* this design language.

---

## 1. Visual Design Identity: The Technical Nautical Workbench

Odysseus-Theseus has a distinct, recognizable visual character: a **dense, dark-first technical workbench** rooted in terminal aesthetics, softened by proportional utility chrome, theme-reactive `color-mix()` surfaces, and subtle **Odyssey / nautical** kinetic motifs.

### Core Visual Pillars

1. **Dual-Register Typography (`Fira Code` Canvas + `Inter` Tool Chrome)**
   - The primary workspace (`body`, chat transcript, code, composer, login, marketing site) defaults to self-hosted **`Fira Code`** monospace (`static/css/00-tokens.css:147`), giving conversations, agent logs, diffs, and metrics an unmistakable IDE/terminal precision.
   - Floating tool windows (`.modal-content`, `.notes-pane`) shift to self-hosted **`Inter`** proportional sans-serif with tight desktop tracking (`letter-spacing: -0.015em`; `static/css/01-agent-chat.css:6229`, `15-notes.css:94`), keeping dense forms, tables, and calendars scannable at `10px–13px`.
2. **Five-Token Palette + `color-mix()` Surface Algebra**
   - Default visual identity ("original" / `dark`): slate-charcoal canvas (`--bg: #282c34`), cool cyan-ice ink (`--fg: #9cdef2`), deep obsidian chrome (`--panel: #111`), teal-slate hairlines (`--border: #355a66`), and coral-red focal accent (`--red: #e06c75`).
   - Rather than hardcoding elevation hex ladders, Odysseus derives translucent washes, subtle borders, hover states, and frosted glass dynamically via **`color-mix(in srgb, ...)`** (2,268 uses across the stylesheet corpus), allowing all 19 built-in themes and user-authored palettes to propagate automatically.
3. **Hairline Structure Over Heavy Elevation**
   - Containers are defined by `1px solid var(--border)` hairlines and tight technical corner radii (`4px` inputs/buttons, `6px` small controls, `8px` cards, `10px` modals, `12–18px` chat bubbles, `14px` top-only mobile sheets, `999px` pills).
   - Shadows are reserved for floating layers (popovers, modals, dock chips); flat surfaces stay grounded and high-density.
4. **Windowed Multi-Tool Desktop + Bottom-Sheet Mobile**
   - On desktop (`> 768px`), the chat stage sits beside a resizable/collapsible sidebar (`200–700px` ↔ `48px` icon rail) and hosts draggable, 8-edge-resizable, edge-dockable, snap-tilable, and minimizable tool windows anchored to a floating pill dock (`#minimized-dock`).
   - On mobile (`<= 768px`), the desktop window manager yields cleanly to swipeable bottom sheets (`95dvh`, `36×4px` grab handle) or full-screen workspace sheets (`--sheet-top` / `var(--app-height)`), with touch-first long-press bulk selection and peelable floating dock pucks.
5. **Nautical & Kinetic Brand Motifs**
   - Brand storytelling is expressed through **restrained motion and ASCII/SVG craft** rather than heavy illustration: the two-sail hull-less ship riding a wave (favicon, welcome screen, login, marketing site), Canvas Archimedean **whirlpool** spinners, block-character **wave** tool-execution pulses (`▁▂▃`), traveling **synapse** rail pulses on `.agent-thread`, and 15 FPS luminance-sampled **ASCII** backdrops.
6. **Thin-Client, Capability-Driven Future (Theseus Principle)**
   - As Theseus adds multi-harness controls, prompt/context inspectors, and evaluation views ([EXECUTION_PLAN.md](../EXECUTION_PLAN.md)), presentation must render server-owned state and harness capabilities cleanly without duplicating business logic, pricing tables, or policy decisions in browser JS ([frontend responsibility audit](../research/2026-12-16-frontend-responsibility-audit.md)).

---

## 2. Document Map

| Document | Covers | Read when you are… |
| --- | --- | --- |
| **[01 — Tokens, Themes & Surfaces](01-tokens-themes-and-surfaces.md)** | CSS custom properties, broken-token traps (`--accent`, `--fg-muted`, `:root.light`), 19 built-in themes, custom theme authoring, 24 bundled fonts, density modes, `color-mix()` grammar, radii, shadows, frosted glass, 11 background effects. | Choosing colors, fonts, borders, shadows, glass surfaces, or theme-aware styling. |
| **[02 — Shell, Layout & Windowing](02-shell-layout-and-windowing.md)** | `index.html` & `login.html` templates, boot/anti-FOUC sequence, sidebar ↔ icon rail, left/right flip, collapsible/draggable sections, split panels, floating tool windows (`windowDrag`, `windowResize`, `tileManager`, `modalSnap`, `modalManager`), complete z-index stack, Settings shell & registry. | Adding a window, panel, sidebar/rail button, settings tab/section, overlay, or portal menu. |
| **[03 — Components, Chat, Icons & Motion](03-components-chat-icons-and-motion.md)** | Form controls, buttons, toggles, checkboxes, sliders, tabs, cards, badges, context menus (`actionMenuOrder.js`, `escMenuStack.js`), toasts, confirm/prompt dialogs, empty/loading states, chat/agent timelines, composer/pickers, SVG icon rules, nautical motifs, easing/durations, streaming smoothness, reduced motion. | Building UI controls, chat/agent cards, popovers, notifications, icons, or animations. |
| **[04 — App Archetypes, Responsive & Accessibility](04-app-archetypes-responsive-and-a11y.md)** | Layout/visual matrix for all 13+ built-in apps (shared baseline vs intentional specializations), marketing site alignment, responsive breakpoints (`768px` + container queries), mobile sheets & iOS standalone PWA fixes, virtual keyboard handling, touch targets, keyboard/Escape/AltGr & accessibility standards. | Designing a new workspace view/app, adapting desktop UI to mobile/PWA, or auditing accessibility. |
| **[05 — Implementation Playbook & Guardrails](05-implementation-playbook-and-guardrails.md)** | 21-file CSS cascade rules & 5 CI guards (`test_static_stylesheet_manifest`, 16,224-element computed-style snapshot, keyframe uniqueness), `frontend/src/` clean architecture vs `static/js/`, 6 copy-ready integration recipes, empirical CSS debt/anti-patterns registry, pre-PR checklist. | Writing code, adding CSS/JS files, wiring new features into the shell, or reviewing a UI PR. |

---

## 3. Ten Golden Rules for Future UI Additions

1. **Use only real `:root` tokens from `00-tokens.css`:** `--bg`, `--fg`, `--panel`, `--border`, `--red`, `--green`, `--warn`, `--color-error`, `--color-success`, `--color-warning`, `--color-danger`, `--color-muted`, `--accent-warm`, `--hl-*`, `--select-*`. **Never** write bare `var(--accent)` (191 broken IACVT uses today) or `var(--fg-muted)` (only defined inside `body.ge-editor-open`).
2. **Derive tints and muted surfaces with `color-mix(in srgb, ...)`:** Use `color-mix(in srgb, var(--fg) X%, transparent)` and `color-mix(in srgb, var(--red) X%, var(--panel))` instead of hardcoded hex literals (`#fff`, `#000`, `#4c8bf5`, `#58a6ff`) so all 19 dark/light themes harmonize automatically.
3. **Respect the 21-file CSS cascade and CI snapshot:** Never reorder `<link rel="stylesheet">` tags in `static/index.html` or move existing rules between `00`–`17`. Append new feature CSS to the owning tail file (`documents-gallery-editor.css`, `email-calendar-notes-tasks.css`, or `cookbook-research-memory-settings.css`) with a unique feature prefix, keep `@keyframes` names globally unique, use `color-scheme: inherit` in feature CSS, and place new platform/a11y utilities inside `@layer theseus-base, theseus-components, theseus-overrides`.
4. **Reuse canonical shell chrome:** Floating tools use `.modal` > `.modal-content` (`Inter`, `border-radius: 10px`, desktop `4vh` top-anchoring), register with `modalManager.js`, wire `windowDrag.js` (which includes `windowResize.js`), let `tileManager.js` own drag-snap zones, and use `modalVisibility.js` (`showModal`/`hideModal`).
5. **Follow the z-index and Escape contracts:** Never invent arbitrary high `z-index` literals for portaled popups — use `topPortalZ()` (`toolWindowZOrder.js`). Register every popup, dropdown, and expanded card with `escMenuStack.js` (`bindMenuDismiss` / `bindExpandedCardDismiss`) and sort context menus via `orderActionMenuItems()` (`frontend/src/shared/actionMenuOrder.js`).
6. **Design for narrow and mobile containers from day one:** Use `@media (max-width: 768px)` (`window.innerWidth <= 768` in JS) as the single mobile breakpoint, `container-type: inline-size` for modals that can tile to half-screen, `var(--app-height)` / `var(--sheet-top)` / `var(--safe-bottom)` instead of `100vh`, `>= 16px` font size on iOS touch text inputs, and `>= 44×44px` touch targets under `(pointer: coarse)`.
7. **Author accessible native semantics:** Use `<button>`, `<a>`, and `<label for>` instead of click-only `<div>`s; preserve `:focus-visible { outline: 2px solid var(--red); outline-offset: 2px; }`, `forced-colors` overrides, and the skip-to-chat link; gate every animation with `@media (prefers-reduced-motion: reduce)`; guard `Ctrl+Alt` shortcuts with `isAltGrEvent()` (`platform.js`); and guard `keydown` `Enter` handlers with `isImeEvent()` (`shared/platform/ime.js`).
8. **Match the iconography and motion grammar:** Use inline SVGs with `viewBox="0 0 24 24"`, `fill="none"`, `stroke="currentColor"`, `stroke-width="2"`, `stroke-linecap="round"`, `stroke-linejoin="round"`, `aria-hidden="true"`. Use `120–150ms` for hover/state transitions and `cubic-bezier(0.34, 1.56, 0.64, 1)` sparingly for tactile spring moments.
9. **Build new frontend JS in `frontend/src/` and avoid unsafe HTML sinks:** Put pure logic in `domain/`, orchestration in `application/`, HTTP/storage in `infrastructure/`, and DOM in `ui/`, registered in `frontend/modules.json`, published via `scripts/build_frontend.py`, precached in `static/sw.js`, and verified with `scripts/check_frontend.mjs`. Clear containers with `replaceChildren()` and route HTML sinks through `shared/platform/sanitize.js`.
10. **Verify all UI guards before opening a PR:** Run `tests/test_static_stylesheet_manifest.py`, `tests/test_stylesheet_keyframe_uniqueness.py`, `tests/test_css_computed_style_snapshot.py`, `scripts/check_frontend.mjs`, `scripts/rules_for.py --check`, and `scripts/check_rules.py`.
