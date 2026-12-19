# 02 — Application Shell, Templates, Layout, Windowing & Z-Index

> Source anchors verified at `dev` (`d704b94`): `static/index.html`, `static/login.html`, `static/js/sidebar-layout.js`, `static/js/section-management.js`, `static/js/startupShell.js`, `static/js/init.js`, `static/js/modalManager.js`, `static/js/modalVisibility.js`, `static/js/tileManager.js`, `static/js/modalSnap.js`, `static/js/windowDrag.js`, `static/js/windowResize.js`, `static/js/toolWindowZOrder.js`, `static/js/ui_visibility.js`, `static/js/settings/*`, `static/app.js`.

---

## 1. HTML Templates & Boot Architecture

### 1.1 Main SPA Shell (`static/index.html`, 3,091 lines)

Served by `app.py:1101-1147` (`serve_html_with_nonce`, injecting `{{CSP_NONCE}}`) for `/` and 8 tool deep-link routes (`/notes`, `/calendar`, `/cookbook`, `/email`, `/memory`, `/gallery`, `/tasks`, `/library`).

**`<head>` Boot Sequence (`index.html:3-284`):**
1. **Viewport & PWA meta (`L4-16`):** `viewport-fit=cover, interactive-widget=resizes-content`, `<meta name="color-scheme" content="dark light">`, inline SVG boat favicon, `/static/manifest.json`, `theme-color=#282c34`, `format-detection` disabled.
2. **Pre-Paint Anti-FOUC Script #1 (`L17-115`):** Synchronously reads `localStorage['odysseus-theme']` to paint core + derived syntax + advanced CSS variables, sync `document.documentElement.style.colorScheme` (`'dark'`/`'light'` from `bgL < 50`), `<meta name="theme-color">`, tinted favicon, `--font-family`, `:root.density-*`, and `body.bg-pattern-*`. Also applies pre-paint sidebar state on `<html>` (`ody-sidebar-mini`, `ody-sidebar-off`, and on `<=768px` `ody-mobile-startup-sidebar-hidden`) so neither the sidebar nor icon rail flashes on boot.
3. **Pre-Paint Per-Route Manifest Script #2 (`L119-212`):** Detects deep-link paths (`/calendar`, `/notes`, `/cookbook`, `/email`, `/memory`, `/gallery`, `/tasks`, `/library`) and swaps favicon, `apple-touch-icon`, `document.title`, and a Blob-URL PWA manifest so "Add to Home Screen" captures the tool's own icon and `start_url`.
4. **Deferred Vendor Globals (`L213-217`):** `highlight.min.js`, `diff.min.js`, `papaparse.min.js` *(KaTeX and Mermaid lazy-load on demand in `markdown.js`)*.
5. **Inline Critical `<style>` (`L219-239`):** Self-hosted `Inter` `@font-face` + mobile startup sidebar hide rules.
6. **Font Preloads (`L252-253`):** `FiraCode-Regular.woff2` (400) and `FiraCode-SemiBold.woff2` (600).
7. **21 Ordered Stylesheets (`L254-278`):** Load-bearing cascade synchronized with `static/sw.js` `PRECACHE` (see [05 — Playbook](05-implementation-playbook-and-guardrails.md#1-the-21-file-stylesheet-cascade--ci-guardrails)).
8. **ES6 Module Preloads (`L279-283`):** `app.js`, `chat.js`, `ui.js`, `sessions.js`, `markdown.js`.

**`<body>` Top-Level Flex Skeleton (`index.html:285-3091`):**
`body` is a full-viewport horizontal flex container (`display: flex; height: var(--app-height); overflow: hidden; padding: var(--safe-top) var(--safe-right) var(--safe-bottom) var(--safe-left);` — `00-tokens.css:139-153`).

```text
<body> (display: flex; height: var(--app-height); overflow: hidden)
├── #app-loader                 Fixed boot veil (z: 99999); inert after 2 rAFs, removed post-hydration
├── a.skip-link                 Skip-to-chat keyboard link (.a11y-visually-hidden until focus, z: 100000)
├── Static Tool Modals          #memory-modal, #theme-modal, #rename-session-modal, #cookbook-modal, #settings-modal
├── Mobile Chrome               #mobile-backdrop, #mobile-menu-btn, #hamburger-btn (fixed, z: 210)
├── #icon-rail                  48px collapsed rail (#rail-resize-handle, actions, #rail-chats/documents, 12 tools, #rail-settings)
├── nav#sidebar                 240px CSS / 340px JS default (resizable 200–700px)
│   ├── #sidebar-resize-handle  6px edge handle (z: 10)
│   ├── .sidebar-header         #sidebar-toggle-btn, #sidebar-brand-btn
│   ├── .sidebar-inner          #sidebar-new-chat-btn, #sidebar-search-btn, #sessions-section, #email-section, #tools-section
│   └── #sidebar-user-bar       #user-bar-profile, #user-bar-settings
├── [Optional] #doc-divider + #doc-editor-pane   True body flex sibling (swaps left/right with sidebar)
├── main#chat-container[tabindex="-1"]   flex: 1; min-width: 0; vertical flex column (skip-link target)
│   ├── .chat-top-bar           #incognito-indicator, .chat-meta-overlay (meta, cost, context pill, export)
│   ├── #welcome-screen         Odysseus boat + wordmark + tip + #incognito-btn
│   ├── #chat-history           role="log" aria-live="polite" (--chat-max: 800px)
│   ├── #attach-strip / #notes-context-strip
│   ├── .chat-input-bar         #message, #plan-mode-status, #model-picker-wrap, #pinned-tools-bar, bottom toolbar
│   └── #custom-preset-modal    Nested modal
├── #scroll-bottom-btn          Fixed, tracked to .chat-input-bar via ResizeObserver
├── #search-overlay             Ctrl+K conversation search (z: 300)
├── #toast                      Global status notification (role="status", progressive popover="manual" + ariaNotify, z: 10070)
└── Dynamic Tool Overlays       Appended to <body> on demand (Notes, Research, Calendar, Gallery, Email, Tasks, Compare, #minimized-dock)
```

**Startup Hydration (`static/js/startupShell.js`):**
1. After `app.js` wires core modules, `revealApplicationShellAfterPaint()` waits 2 rAFs, stops the boot wave animation, and sets `pointer-events: none` on `#app-loader` (keeping the DOM node as an "init in progress" sentinel for `sidebar-layout.js:53`).
2. `runDeferredRouteOpener()` opens session-independent deep-link routes immediately (`/notes`, `/calendar`, `/cookbook`, `/memory`, `/skills`, `/gallery`, `/tasks`, `/library`).
3. `settleSessionHydration()` loads sessions, fades out `#app-loader` (300ms, 5s hard fallback), and runs session-dependent routes (`ROUTES_NEEDING_SESSIONS = Set(['/email'])`).
4. Non-critical warmups (`models`, `providers`, `rag`, `memory`) wait 3.5s–12s via `requestIdleCallback` (`app.js:4437-4468`).

### 1.2 Standalone Auth Template (`static/login.html`, 660 lines)

Served at `/login` (`app.py:1154-1158`). Includes `<meta name="color-scheme" content="dark light">`, self-contained `<style>` mirroring `:root` defaults, hydrating theme + 13 advanced vars from `localStorage['odysseus-theme']` before paint, and lazily importing `theme.js` to animate one of 7 random background patterns behind a centered `360px` `.card` (`border-radius: 12px`, `padding-top: 15vh`). `setMode()` toggles `#password` `autocomplete` between `new-password` (`setup`/`signup`) and `current-password` (login). Uses the same boat SVG + gradient `Fira Code` wordmark, a WCAG-darkened red CTA (`color-mix(in srgb, var(--red) 78%, #000)`), and `createWhirlpool(16)` on submit. On success, prefetches `/api/sessions`, `/api/auth/features`, and `/api/auth/settings` into `sessionStorage` (`ody-prefetch-*`) before navigating to `/`.

---

## 2. Macro Layout Geometry & Navigation

### 2.1 Live Geometry Variables (`static/js/init.js:139-228`)

| Variable | Owner | Purpose |
| --- | --- | --- |
| `--icon-rail-w` | `init.js` (`ResizeObserver` + `MutationObserver`) | Live `#icon-rail` width (`48px` visible, `0px` hidden); offsets centered modals |
| `--sidebar-w` | `init.js` | Live `#sidebar` width (`0px` when `.hidden`); offsets centered modals |
| `--composer-clearance` | `init.js` | `max(12, ceil(innerHeight - min(attachStrip.top, chatBar.top) + 8))`; floats `#minimized-dock` clear of composer |
| `--left-dock-w` / `--right-dock-w` | `modalSnap.js` | Reserves horizontal margins on `.chat-container` (and `.doc-editor-pane`) for edge-docked windows |
| `--keyboard-viewport-height` / `-top` | `init.js:371-415` | Sizes `body` under `:root.keyboard-open` when iOS virtual keyboard opens (`innerHeight - vv.height > 120`) |

### 2.2 Wide Sidebar ↔ Icon Rail & Side Switching (`sidebar-layout.js`, `init.js`, `section-management.js`)

- **Mutually Exclusive States (`localStorage['odysseus-sidebar-mode']`: `full` | `mini` | `off`):**
  - **Desktop (`> 768px`):** `#hamburger-btn` (`fixed`, `30×30px`, `z-index: 210`) toggles between `full` (`#sidebar`, resizable `200–700px`, default `340px`) and `mini` (`#icon-rail`, `48px`, tucked via `margin-inline-end: -48px` with `allow-discrete` + `@starting-style`, `01-agent-chat.css:686-700`). Dragging `#sidebar-resize-handle` below `150px` collapses to the rail; dragging `#rail-resize-handle` outward expands back.
  - **Auto-Collapse (`sidebar-layout.js:300-372`):** Collapses automatically on desktop when `innerWidth < 700px` or `.chat-container.offsetWidth < 380px` (suppressed when a tile-snapped modal exists or after manual user toggle).
  - **Mobile (`<= 768px`):** `#sidebar` becomes a fixed slide-over drawer (`width: 80%; max-width: 340px; z-index: 400`) over `#sidebar-backdrop` (`z-index: 390`). Supports horizontal swipe-to-open from `#chat-container` (`>= 40px`) and swipe-to-close (`>= 60px`). Tapping a tool auto-closes the drawer and restores it on close unless minimized.
- **Left / Right Side Flip (`Storage.KEYS.SIDEBAR_SIDE`):**
  - Adds `.right-side` (`order: 2`) to `#sidebar` and `#icon-rail` and `body.hamburger-right` (moves `#hamburger-btn` to `right: calc(9px + var(--safe-right))`).
  - Automatically triggers `documentModule.swapSide()` (`panelLifecycle.js:485-509`) so the Documents split pane moves to the opposite side of `#chat-container`.
- **Collapsible & Drag-Reorderable Sections (`section-management.js`):**
  - Injects `.section-collapse-btn` into `.section .section-header-flex` (except `#email-section`), animated with a CSS domino cascade (`section-domino-out` / `section-just-expanded`). `#sessions-section #session-list` is height-capped (`min(42vh, 420px)` desktop / `min(34vh, 300px)` mobile) so Tools remain reachable.
  - Desktop mouse drag on `.drag-handle` reorders `.section[draggable="true"]` and persists IDs in `sidebar-section-order`.
- **UI Visibility Sync (`static/js/ui_visibility.js`):** `UI_VIS_MAP` pairs every sidebar tool row (`#tool-*-btn`) with its `#rail-*` button so Appearance toggles hide both surfaces together.

### 2.3 Split / Docked Side Panels

1. **Documents Editor (`#doc-editor-pane`, `panelLifecycle.js`, `05-documents.css`):** A true `<body>` flex sibling (`max-width: 70vw; container-type: inline-size; container-name: docpane`) paired with draggable `#doc-divider` (`1px` line, `21px` hit area, collapse/hide buttons). Minimizes to `#minimized-dock` under virtual ID `'doc-panel'`.
2. **Email + Document Split (`modalSnap.js:263-341`, `06-admin-settings.css:1412-1459`):** Left-docking `#email-lib-modal` while `body.doc-view` is open sets `body.email-doc-split-active`, fixes `#doc-editor-pane` flush to the email pane's right edge (`z-index: 260 !important`), and spawns a draggable `10px` `#email-doc-split-seam` (`z-index: 261`).
3. **Notes Panel (`#notes-pane-backdrop` > `.notes-pane`, `15-notes.css`):** Fixed floating pane (`min(880px, 92vw) × min(80vh, 820px)`) that calls `applyEdgeDock(pane, 'right')` on desktop open. **Prefer this programmatic edge-dock pattern over a raw body flex sibling for new dockable tools.**

---

## 3. Floating Tool Windows, Tiling, Edge Docking & Minimized Dock

### 3.1 Window Chrome Anatomy (`01-agent-chat.css:6170-6390`)

- **Backdrop (`.modal`):** `position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; z-index: 250; pointer-events: none; background: none`.
  - **Workspace Centering (`01-agent-chat.css:6194-6223`):** On `>= 769px`, 10 major tool overlays narrow their bounds to exclude `#icon-rail` and `#sidebar` (`left: calc(var(--icon-rail-w, 48px) + var(--sidebar-w, 0px))`), transitioning smoothly over `0.25s` when the sidebar toggles.
  - **Desktop Top-Anchoring (`09-gallery.css:116-132`):** Pins 11 tool overlays to `align-items: flex-start; padding-top: 4vh` (Settings: `7vh`) so switching between tabs of differing height never jumps the window header.
- **Window Surface (`.modal-content`):** `pointer-events: auto; background: var(--panel); border: 1px solid var(--border); border-radius: 10px; box-shadow: 0 8px 32px rgba(0, 0, 0, 0.45); font-family: 'Inter', ...; display: flex; flex-direction: column;` with `container-type: inline-size` on responsive tool windows.
- **Sticky Header (`.modal-header`):** `position: sticky; top: 0; z-index: 5; cursor: grab; user-select: none`. Title `<h4>` uses `margin-right: auto; color: var(--red)` to push right-aligned controls together: optional Peek button, injected `.modal-minimize-btn` (`24×24px` ghost-bordered circle), and `.close-btn` (`24×24px` circle using a CSS-masked `10×10` `×` SVG so JS `.textContent` writes cannot break it).
- **Show / Hide (`static/js/modalVisibility.js`):** Always open/close via `showModal(el)` / `hideModal(el)` so `.modal-closing` exit animations settle before `.hidden` applies.

### 3.2 Window Manipulation Subsystems

| Module | Single Responsibility | Key Constants & Persistence |
| --- | --- | --- |
| `windowDrag.js` | Header dragging (`mousedown`/`touchstart`, `MOVE_THRESHOLD = 4px`), double-click header reset (`_resetWindowGeometry()`), auto-wires `windowResize.js`, pulls programmatically docked windows loose (`UNSNAP_PX = 80px`). | Disabled `<= 768px`; `enableDockSnap = false` so it never races `tileManager.js`. |
| `windowResize.js` | Border-proximity 8-direction resize (`EDGE = 7px`, no injected DOM handles), locks when tiled/fullscreen/docked. | `MIN_W = 320px`, `MIN_H = 200px`; persists `localStorage['winsize-' + modalId]`. |
| `tileManager.js` | **Sole owner of drag-to-snap tiling** (`innerWidth > 768`, `EDGE_THRESHOLD_PX = 24px`): Top → `maximize`, Left → `left-half`, Right → `right-half` within `_viewportSafeRect()`. Displays `#tile-ghost` (`z: 9000`), animates snap (`0.22s cubic-bezier(0.34, 1.56, 0.64, 1)`), re-clamps on resize/sidebar toggle. | Per-modal limits (`tileManager.js:126-138`): `#settings-modal` (`right-half` only), `#cookbook-modal` & `#theme-modal` (`maximize` only). |
| `modalSnap.js` | **Programmatic full-height edge docking** (`applyEdgeDock(el, 'left'|'right')`), manages `body.left/right-dock-active`, `--left/right-dock-w`, `10px` `.edge-dock-resize-handle-*`, `suspendDock`/`resumeDock`, and Email+Doc split seam. | Default width `clamp(420, 38vw, 640)`, min `320px` (`280px` on `<900px`); persists `odysseus-edge-dock-width:<side>:<id>`. |
| `modalManager.js` | Unified registry (`register`, `minimize`, `restore`, `toggle`, `close`), auto-wires 14 built-in modals + virtual `'doc-panel'`, renders `#minimized-dock` pill bar (`bottom: var(--composer-clearance)`). | Desktop: FLIP chip reorder, dock reposition, edge-drag-to-tile restore, `Space` hover restore/minimize. Mobile: `40×40px` icon pucks, chain physics, `380ms` long-press peel to free-floating puck (`z: 10020`), `#dock-trash-zone` (`88×88px`, `z: 9000`) whirlpool close. |

---

## 4. Complete Z-Index Layering Stack

Never invent ad-hoc `z-index` values for new floating elements. Fit every layer into this verified hierarchy:

| Tier (`z-index`) | Elements / Purpose | Source |
| --- | --- | --- |
| `0` | Background effect canvases (`#rain-canvas`, `#synapse-canvas`, `#ascii-fireflies-background`) | `theme.js`, `login.html:147` |
| `1` | `.doc-editor-pane` (resting flex sibling), login `.card` | `05-documents.css:225`, `login.html:150` |
| `3–5` | Sticky headers inside containers (`.sidebar-header` `3`, `.modal-header` `5`) | `01-agent-chat.css:475, 6257` |
| `10–30` | Internal splitters & local handles (`#sidebar-resize-handle` `10`, `.doc-divider` `10`, `.settings-sidebar-resize-handle` `20`, `.settings-nav-search-results` `30`) | `01-agent-chat.css`, `05-documents.css`, `cookbook-research-memory-settings.css` |
| `100` | Resting `#minimized-dock`, inline message menus (`.msg-overflow-menu`, `#agent-indicator`) | `01-agent-chat.css:864, 4281` |
| `150–200` | Docked/split workspaces (`body.doc-view .chat-container` `150`, `email-doc-split` email `155`, `notes-pane` `170`, `.notes-pane-backdrop` / `.icon-rail.mobile-mini` `200`) | `05-documents.css`, `06-admin-settings.css`, `15-notes.css` |
| `210` | Global sidebar toggle chrome (`#hamburger-btn`, `.mobile-new-chat-btn`) | `01-agent-chat.css:575, 5387` |
| `240–245` | Legacy `#modal-dock` (`240`), `.plan-mode-status` (`245`) | `01-agent-chat.css:6406, 2505` |
| `250` | **Base `.modal` floor** (`toolWindowZOrder.js:8`), `.model-picker-menu`, `.ctx-popup` | `01-agent-chat.css:6175, 3533` |
| `260–300` | `#cookbook-modal` (`260`), email-doc split `#doc-editor-pane` (`260`) & seam (`261`), `#search-overlay` (`300`), `.export-dropdown-menu` (`300`) | `01-agent-chat.css`, `06-admin-settings.css` |
| `390–400` | Mobile `#sidebar-backdrop` (`390`) & mobile `.sidebar` drawer (`400`) | `01-agent-chat.css:5144, 5196` |
| `500` | `.plan-review-panel` | `01-agent-chat.css:2860` |
| `1000+` | **Dynamic Tool-Window Focus Stack** (`ui.js:1413` `_zCounter = 1000` + `nextToolWindowZ()` in `toolWindowZOrder.js`): climbs monotonically on every modal open/focus/restore (`z-index: <N> !important`). Also static `.dropdown` / `.overflow-menu` (`1000`). | `toolWindowZOrder.js:1-29`, `ui.js:1413-1436` |
| `9000` | `#tile-ghost`, `#dock-trash-zone`, `.slash-autocomplete-popup` | `01-agent-chat.css:850, 993`, `17-research.css:1585` |
| `9998–10030` | Lightboxes (`9998`), dragged sidebar section (`9999`), `.tour-halo` / `.tour-hint` (`10000–10002`), mobile peeled dock chips (`10020` rest / `10030` drag) | `modalManager.js`, `01-agent-chat.css` |
| `max(topToolWindowZ, 10030) + 1` | **Dynamic Body-Portaled Popovers (`topPortalZ()`, `toolWindowZOrder.js:35-46`)** — **mandatory** for any body-portaled dropdown/menu launched from inside a modal so it never sinks behind high-z windows. | `toolWindowZOrder.js:35-46` |
| `10070` | Global `#toast` notification bar (progressive `popover="manual"` + `ariaNotify()` promotes into top layer when supported) | `01-agent-chat.css`, `ui.js` |
| `99999 !important` | `#app-loader`, `.skip-link:focus` (`100000`), critical attachment/delete confirmations, and non-native fallback for `#styled-confirm-overlay` / `#styled-prompt-overlay` (native `<dialog>` uses browser top layer via `showModal()` and `closedby="any"`) | `index.html`, `00-tokens.css`, `01-agent-chat.css` |
| `1000000+` | Celebratory `.confetti-piece` (`1000000`), Image Editor `.ge-brush-cursor` (`2147483647`) | `02-compare.css:1324`, `13-image-editor.css:6399` |

---

## 5. Settings & Admin Shell Architecture (`static/js/settings/*`)

Settings is the reference pattern for structured, searchable, privilege-aware configuration UI in Odysseus-Theseus:

- **Canonical Metadata Registry (`static/js/settings/registry.js`):** Frozen definition of **5 groups** (`models`, `communications`, `experience`, `account`, `administration`) and **13 panels** (`services`, `added-models`, `ai`, `search`, `integrations`, `email`, `reminders`, `appearance`, `shortcuts`, `account`, `tools`, `users`, `system`) with section IDs, descriptions, search keywords, and scopes (`''`, `'model-default'`, `'server'`, `'writing-style'`).
- **Automated DOM Parity Check (`getSettingsRegistryIssues`, `registry.js:601-664`):** On first open, `settings.js` asserts 1:1 parity between `registry.js` and DOM `[data-settings-tab]`, `[data-settings-panel]`, and `[data-settings-section]` elements.
- **Scope Badges & Non-Admin Inert Protection (`settings/scope.js`):** Stamps `.settings-scope-badge` pills (`Server default`, `Just you`, `All users`, `Set by admin`, `Admin style`) into `.admin-card h2` headers and marks `'server'` cards `inert` + disabled (with a `MutationObserver` guarding dynamically rendered controls) for non-admins.
- **Weighted Instant Search (`settings/search.js`):** `#settings-nav-search` (`role="combobox"`) ranks panels and sections (caps at 12 results), filters hidden/unauthorized sections, supports `ArrowUp`/`ArrowDown`/`Enter`/`Escape`, and highlights revealed targets with `.settings-section-target` (`2px` accent outline pulse for 1.8s).
- **Container-Query Layout (`10-cookbook.css:4097-4163`, `cookbook-research-memory-settings.css:1372-1535`):**
  - `.settings-modal-content` (`width: min(1040px, 94vw); max-height: 85vh`) declares `container-type: inline-size; container-name: settings-modal`.
  - Left `.settings-sidebar` (`220px` default, `150–340px` resizable via pointer OR keyboard `ArrowLeft`/`ArrowRight` ±16px on `role="separator"`, collapses to `34px` strip under `110px`).
  - At `@container settings-modal (max-width: 620px)` (e.g., when right-half tiled) or `@media (max-width: 600px)`, `.settings-layout` flips cleanly to a top horizontal scrollable tab rail above `.settings-panels`.
- **Appearance Peek Mode (`settings/peek.js`):** Entering the `appearance` tab reveals `#settings-opacity-wrap` ("Peek") in the header, dimming the modal background to `55%` without `backdrop-filter` so live UI visibility toggles behind the dialog stay legible.
