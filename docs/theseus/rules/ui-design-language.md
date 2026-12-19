---
title: UI design language and frontend guardrails
when: Before adding or changing HTML templates, CSS stylesheets, or frontend UI modules.
paths:
  - static/index.html
  - static/login.html
  - static/css/**/*.css
  - static/js/**/*.js
  - frontend/src/**/*.js
---

# UI design language and frontend guardrails

Before implementing UI additions or frontend changes, read the source-verified UI guide in [docs/theseus/ui/README.md](../ui/README.md).

## Non-negotiable constraints

- **No unsolicited redesigns:** Preserve existing observable UI layout and behavior unless the task explicitly changes them. Extend within the established Technical Nautical Workbench design language (`Fira Code` canvas, `Inter` tool modals, 5-token palette + `color-mix(in srgb, ...)` surfaces).
- **Use only defined `:root` tokens (`00-tokens.css`):** Use `--bg`, `--fg`, `--panel`, `--border`, `--red`, `--green`, `--warn`, `--color-*`, `--accent-warm`, `--hl-*`, and `--select-*`. Never write bare `var(--accent)` (undefined on `:root`) or `var(--fg-muted)` (scoped only to `body.ge-editor-open`), and never rely on `:root.light` alone (not toggled at runtime).
- **Preserve the 21-file CSS cascade:** Never reorder `<link rel="stylesheet">` tags in `static/index.html` or move existing rules between `00`–`17`. Append new feature CSS to the owning tail file (`documents-gallery-editor.css`, `email-calendar-notes-tasks.css`, or `cookbook-research-memory-settings.css`) with a unique class prefix, and keep `@keyframes` names globally unique. Place new platform/a11y utilities inside `@layer theseus-base, theseus-components, theseus-overrides`, and keep `color-scheme: inherit` (never hardcode `color-scheme: dark` in feature CSS).
- **Follow shell, z-index, dialog, toast, and Escape contracts:** Register floating windows with `modalManager.js`, use `modalVisibility.js` (`showModal`/`hideModal`), use `topPortalZ()` (`toolWindowZOrder.js`) for body-portaled popups, sort context menus with `orderActionMenuItems()` (`frontend/src/shared/actionMenuOrder.js`), register menus/expanded cards with `escMenuStack.js` (`dismissOrRemove` on teardown), reuse `styledConfirm`/`styledPrompt` (native `<dialog closedby="any">`), and use `showToast`/`showError` (progressive `popover="manual"` + `ariaNotify()`).
- **Responsive, PWA, and accessibility floor:** Standardize on `@media (max-width: 768px)` (`innerWidth <= 768`) plus CSS container queries (`container-type: inline-size`); use `var(--app-height)`, `var(--sheet-top)`, and `var(--safe-bottom)` instead of `100vh`; ensure `>= 44×44px` touch targets under `(pointer: coarse)` and `16px` iOS touch text inputs; use native `<button>`/`<label>`, preserve `:focus-visible`, `forced-colors` overrides (leaving `forced-color-adjust: none` only on color-picker swatches), and the skip-to-chat link; guard `Ctrl+Alt` shortcuts with `isAltGrEvent()`, guard `keydown` `Enter` handlers with `isImeEvent(e)` (`frontend/src/shared/platform/ime.js`), and pair every animation with `@media (prefers-reduced-motion: reduce)`.
- **Respect `frontend/src/` ownership and DOM safety:** Never edit published `static/js/` copies of files managed by `frontend/modules.json`; author new features under `frontend/src/features/<feature>/`, publish via `python scripts/build_frontend.py`, sync `static/sw.js`, and verify with `node scripts/check_frontend.mjs`. Clear containers with `replaceChildren()` instead of `innerHTML = ''`, and route HTML sinks through `safeSetHTML()` / `createTrustedHtmlPolicy()` (`frontend/src/shared/platform/sanitize.js`).

## Quick links

- [Tokens, themes, typography & surfaces](../ui/01-tokens-themes-and-surfaces.md)
- [Shell, templates, windowing & z-index](../ui/02-shell-layout-and-windowing.md)
- [Components, chat/agent UI, icons & motion](../ui/03-components-chat-icons-and-motion.md)
- [App archetypes, responsive/PWA & accessibility](../ui/04-app-archetypes-responsive-and-a11y.md)
- [Implementation playbook, recipes & anti-patterns](../ui/05-implementation-playbook-and-guardrails.md)
