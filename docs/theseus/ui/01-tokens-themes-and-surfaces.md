# 01 — Tokens, Themes, Typography & Surface Grammar

> Source anchors verified at `dev` (`a36dcc8`): `static/css/00-tokens.css`, `static/js/theme.js`, `static/js/bgEffectClock.js`, `static/js/colorPicker.js`, `static/js/settings/appearance.js`, `static/index.html`, `static/login.html`, `src/theme_palette.py`.

---

## 1. CSS Custom Property Taxonomy

### 1.1 Canonical `:root` Tokens (`static/css/00-tokens.css:38-133`)

Every theme in Odysseus pivots on **five core palette variables** (`--bg`, `--fg`, `--panel`, `--border`, `--red`), supplemented by syntax, semantic, select, warm-accent, and safe-area tokens.

| Group | Variable | Dark Default (`:root`) | `:root.light` (`00-tokens.css:113-133`)* | Observed `var()` Uses | Role |
| --- | --- | --- | --- | ---: | --- |
| **Core Palette** | `--bg` | `#282c34` | `#f5f5f5` | 462 | Primary canvas background (chat stage, modal bodies) |
| | `--fg` | `#9cdef2` | `#2b2b2b` | 1,878 | Primary ink / foreground text and icon stroke |
| | `--panel` | `#111` | `#fff` | 372 | Secondary/elevated surface (sidebar, AI bubbles, cards, inputs) |
| | `--border` | `#355a66` | `#bbb` | 1,015 | Standard 1px hairline border and divider color |
| | `--red` | `#e06c75` | *(inherited)* | 1,731 | **Primary interactive accent** (active tabs, focus rings, toggles, send button, scrollbar thumb, brand tint) |
| | `--green` | `#50fa7b` | *(inherited)* | 66 | Positive / completion / active indicator |
| | `--warn` | `#f0ad4e` | *(inherited)* | 21 | Caution / marginal status |
| **Syntax Highlighting** | `--hl-bg` | `#1e2228` | `#f9f9f9` | 2 | Code block canvas (`--code-bg` fallback) |
| | `--hl-fg` | `#9cdef2` | `#2b2b2b` | 7 | Default code ink (`--code-fg` fallback) |
| | `--hl-keyword` | `#c678dd` | `#7928a1` | 13 | Keywords, H1, bold-italic, table headers |
| | `--hl-string` | `#e5c07b` | `#986801` | 22 | Strings, H3, inline code |
| | `--hl-comment` | `#828997` | `#6a737d` | 3 | Comments and subdued code annotations |
| | `--hl-function` | `#61afef` | `#005cc5` | 30 | Functions, H2, links, quote borders, list markers |
| | `--hl-number` | `#d19a66` | `#986801` | 3 | Numbers, H6 |
| | `--hl-builtin` | `#56b6c2` | `#0070a0` | 7 | Builtins, H4, bold text |
| | `--hl-variable` | `#abb2bf` | `#383a42` | 3 | Variables, H5 |
| | `--hl-params` | `#a8c0d4` | `#4a4f5c` | 2 | Function params, italic text |
| **Semantic Status** | `--color-error` | `#ff4444` | *(inherited)* | 98 | Error borders, error banners, destructive hovers |
| | `--color-error-light` | `#ff6666` | *(inherited)* | 1 | Lighter error emphasis |
| | `--color-success` | `#4caf50` | *(inherited)* | 51 | Success badges, confirmed states |
| | `--color-save-green` | `var(--color-success)` | *(inherited)* | 20 | Save/saved feedback alias |
| | `--color-warning` | `#f0ad4e` | *(inherited)* | 28 | Warnings, needs-work states |
| | `--color-danger` | `#c0392b` | *(inherited)* | 23 | Destructive confirm button fills |
| | `--color-recording` | `#ff3b30` | *(inherited)* | 11 | Voice recording active fill |
| | `--color-recording-hover` | `#d63031` | *(inherited)* | 2 | Voice recording hover fill |
| | `--color-muted` | `#888` | *(inherited)* | 43 | Neutral muted text (prefer `color-mix(in srgb, var(--fg) 55%, transparent)` in new UI) |
| | `--color-muted-alt` | `#6b7280` | *(inherited)* | 10 | Alternate muted slate |
| | `--color-accent` | `#00aaff` | *(inherited)* | 10 | Informational accent / `[!NOTE]` callouts |
| | `--color-agent-active` | `#00ff00` | *(inherited)* | 4 | Live agent activity pulse |
| | `--color-link-hover` | `#66c7ff` | *(inherited)* | 3 | Link hover tint |
| | `--color-subheader` | `#6b8a94` | *(inherited)* | 3 | Subheading ink |
| | `--color-brand-blue` | `#3b82f6` | *(inherited)* | 0 | Unused legacy token |
| | `--color-blind-orange` | `#ff9800` | *(inherited)* | 0 | Unused legacy token |
| **Select Controls** | `--select-bg` | `var(--bg)` | `#eaeaea` | 3 | Native `<select>` background |
| | `--select-fg` | `var(--fg)` | `var(--fg)` | 3 | Native `<select>` ink |
| | `--select-option-bg` | `color-mix(in srgb, var(--panel) 74%, var(--bg))` | `var(--panel)` | 3 | `<option>` background |
| | `--select-option-fg` | `var(--fg)` | `var(--fg)` | 4 | `<option>` ink |
| | `--select-option-active-bg` | `color-mix(in srgb, var(--accent, var(--red)) 24%, var(--panel))` | `color-mix(in srgb, var(--red) 16%, var(--panel))` | 2 | Selected `<option>` fill |
| **Feature Accent** | `--accent-warm` | `#d19a66` | *(inherited)* | 26 | Warm amber accent reserved for Notes Goals / Today UI |
| **Safe-Area & Viewport** | `--safe-top` / `right` / `bottom` / `left` | `env(safe-area-inset-*, 0px)` | — | 73 total | Notch / Dynamic Island / home-indicator insets (`:root.keyboard-open` zeros `--safe-bottom`) |
| | `--sheet-top` | `calc(var(--safe-top) + min(var(--safe-top), 24px))` | — | 13 | Clears iOS status-bar blur on full-height mobile sheets; `0px` when no top inset |
| | `--app-height` | `100dvh` (`100lvh` in iOS standalone PWA) | — | 14 | True app viewport height across mobile URL bars and iOS standalone mode |

> **Important runtime caveat on `:root.light`:** No runtime JS file toggles the `.light` class on `<html>` — `theme.js` injects inline CSS custom properties directly on `document.documentElement.style` for light presets (`light`, `cute`, `porcelain`). `:root.light` is exercised by the CSS computed-style snapshot harness (`tests/css_snapshot/inventory.json`), not by normal user theme switching. Therefore, **never rely on `:root.light` selectors alone** to make new UI readable on light themes — derive surfaces and contrast from `--bg`, `--fg`, `--panel`, `--border`, and `--red` via `color-mix()`.
>
> **Modern standards baseline (`00-tokens.css`, `index.html`, `login.html`, `theme.js`):**
> - **Cascade layers:** `@layer theseus-base, theseus-components, theseus-overrides;` is declared before `:root` for progressive platform/a11y rules (`forced-colors`, `:user-invalid`, `.skip-link:focus`). Existing `00`–`17` rules remain unlayered to preserve cascade behavior.
> - **`color-scheme` sync:** `<meta name="color-scheme" content="dark light">` and `:root { color-scheme: dark light; }` pair with the pre-paint boot script and `theme.js::applyColors()` setting `document.documentElement.style.colorScheme` from `bgL < 50`. Native document views (`05-documents.css`) use `color-scheme: inherit;` rather than hardcoded `dark`.
> - **Scrollbars:** Standard `scrollbar-color` / `scrollbar-width` govern modern engines; legacy `::-webkit-scrollbar*` rules in `00-tokens.css` are gated inside `@supports not (scrollbar-color: auto)`.
> - **High Contrast (`@media (forced-colors: active)`):** `@layer theseus-base` maps `:root` tokens to system colors (`Canvas`, `CanvasText`, `ButtonBorder`, `Highlight`, `LinkText`), preserving `forced-color-adjust: none` only on color-picker swatches.

### 1.2 Runtime-Injected Variables

1. **`theme.js` (`applyColors`, `:357-398`):**
   - Writes the 5 core palette vars, syncs `document.documentElement.style.colorScheme` (`'dark'`/`'light'` from `bgL < 50`), updates `<meta name="theme-color">`, re-tints the inline SVG boat favicon, and derives all 10 `--hl-*` syntax vars in HSL space (`deriveSyntaxColors`, `:198-217`, branching on `bgL < 50`).
   - Writes 32 exposed **Advanced Overrides** (`ADV_KEYS`, `:220-254`) using explicit user overrides or `computeAdvancedDefaults(colors)`:
     - *Chat Bubbles:* `--user-bubble-bg`, `--ai-bubble-bg`, `--bubble-border`, `--model-name-color` (set only when overridden; otherwise removed so deterministic per-model HSL colors apply)
     - *Sidebar:* `--sidebar-bg`, `--brand-color`, `--hamburger-color` *(note: `--brand-mix-to` is computed but unreferenced in CSS)*
     - *Composer:* `--input-bg`, `--input-border`, `--send-btn-bg`, `--send-btn-hover`
     - *Code:* `--code-bg`, `--code-fg`
     - *Markdown (18 tokens, consumed in `03-agent-chat.css:116-250`):* `--md-heading-1`..`6`, `--md-bold`, `--md-italic`, `--md-bold-italic`, `--md-strikethrough`, `--md-inline-code`, `--md-quote-text`, `--md-quote-border`, `--md-rule`, `--md-list-marker`, `--md-link`, `--md-link-underline`, `--md-table-header`
     - *Controls:* `--toggle-active`
   - Writes typography & effect vars (`:482-527`): `--font-family`, `--bg-effect-color`, `--bg-effect-intensity` (`0..1`), `--bg-effect-size` (`0.2..3`), `--bg-effect-speed` (`0.05..2.5`).
2. **Layout & Windowing JS (`init.js`, `app.js`, `modalSnap.js`, `settings/sidebar.js`):**
   - `--line-height: 20px` (`app.js:3779`)
   - `--icon-rail-w`, `--sidebar-w`, `--composer-clearance`, `--keyboard-viewport-height`, `--keyboard-viewport-top` (`init.js:156-383`)
   - `--left-dock-w`, `--right-dock-w`, `--email-doc-split-left-x/right-x/email-w` (`modalSnap.js`, `emailLibrary/index.js`)
   - `--settings-sidebar-width` (`settings/sidebar.js:102, 117`)
3. **Domain-Scoped Local Tokens:**
   - Chat: `--chat-max: 800px` (`01-agent-chat.css:1859`), `--ctx-color`, `--model-dot`, `--trash-zone-color`
   - Markdown alerts (`05-documents.css:3346-3353`): `--alert-note`, `--alert-tip`, `--alert-important`, `--alert-warning`, `--alert-caution`
   - Domain accents: `--cat-color` (Research), `--cat-hue` (Tasks), `--note-accent` / `--note-ring` (Notes), `--cookbook-server-color` (Cookbook), `--ev-color` / `--cal-detail-h` (Calendar), `--fab-size: 56px` (Email FAB), `--ge-accent` / `--ge-pct` (Image Editor).

### 1.3 Broken / Undefined Token Traps (Do NOT Copy)

Audit of all `var(--*)` references across the 21 stylesheets reveals several legacy alias names that **do not exist on `:root`**:

| Broken Token | Observed Uses | Why It Fails | Safe Replacement |
| --- | ---: | --- | --- |
| `var(--accent)` (no fallback) | **191** | `--accent` is never defined in CSS or `theme.js`; evaluates to IACVT (invalid declaration). | `var(--red)` (or `var(--accent, var(--red))` if matching adjacent code) |
| `var(--fg-muted)` (no fallback) | **109** | Only defined inside `body.ge-editor-open` (`documents-gallery-editor.css:1121`); fails everywhere else and inherits 100% `--fg`. | `color-mix(in srgb, var(--fg) 55%, transparent)` or `var(--color-muted)` |
| `var(--bg-secondary)` | **8** (5 no-fallback) | Only defined inside `body.ge-editor-open` (`documents-gallery-editor.css:1122`). | `var(--panel)` or `color-mix(in srgb, var(--fg) 4%, var(--bg))` |
| `var(--accent-primary)` | 140 (all have fallback) | Only populated by legacy `advMap` in `index.html:74`; absent on default `:root`. | `var(--red)` |
| `--fg-dim`, `--hover-bg`, `--muted`, `--mono`, `--orange`, `--gold`, `--bg-elev`, `--shadow-lg` | 3–12 each | Ad-hoc aliases never defined in `00-tokens.css`; only work because of inline fallbacks. | Use canonical `00-tokens.css` variables directly |

---

## 2. Theme Engine & 19 Built-in Presets

Defined in `static/js/theme.js:14-116` and mirrored in `src/theme_palette.py:4-6`. Default theme is `dark` (labeled `"original"` in UI; `gpt` → `"GPT"`, `ocean` → `"starfield"`). All 19 presets default to frosted mode **off** (`THEME_DEFAULT_FROSTED = {}`).

| # | Slug (UI Name) | Polarity (`bg` L) | `--bg` | `--fg` | `--panel` | `--border` | `--red` | Default Pattern | Effect Color | Notes |
| ---: | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `dark` (original) | Dark (18.0%) | `#282c34` | `#9cdef2` | `#111111` | `#355a66` | `#e06c75` | `none` | *(fg)* | Default One-Dark-inspired identity |
| 2 | `light` | **Light** (96.1%) | `#f3f5f7` | `#26313a` | `#ffffff` | `#cbd3da` | `#b34d5c` | `dots` | *(fg)* | Cool daylight neutral |
| 3 | `midnight` | Dark (7.1%) | `#0d1117` | `#c9d1d9` | `#161b22` | `#30363d` | `#f85149` | `rain` | `#ffffff` | GitHub-Dark-inspired + white rain (`0.5` intensity) |
| 4 | `cyberpunk` | Dark (8.2%) | `#10121a` | `#9bdde0` | `#171a26` | `#514b78` | `#d45aa8` | `synapse` | `#62c4c7` | Cyan grid pulses (`0.55`) + magenta accent |
| 5 | `retrowave` | Dark (14.1%) | `#1a1a2e` | `#e94560` | `#16213e` | `#533483` | `#e94560` | `embers` | *(fg)* | Synthwave indigo + crimson embers |
| 6 | `forest` | Dark (13.5%) | `#1b2a1b` | `#a8d5a2` | `#142414` | `#3d6b3d` | `#7cb871` | `petals` | *(fg)* | Woodland green + drifting petals |
| 7 | `ocean` (starfield) | Dark (10.8%) | `#0b1a2c` | `#64d2ff` | `#091422` | `#1e5074` | `#4facfe` | `starfield-depth` | *(fg)* | Deep navy + z-depth starfield |
| 8 | `ume` | Dark (14.1%) | `#271d2b` | `#f1d8e9` | `#1d1721` | `#66475f` | `#d98bb7` | `petals` | `#f5a0c0` | Plum + pink petals (migrated from `sakura`) |
| 9 | `terminal` | Dark (5.5%) | `#0b1110` | `#b8e6c1` | `#080d0c` | `#28553a` | `#6bd38b` | `ascii-fireflies` | *(fg)* | Phosphor green + ASCII fireflies (`0.8`) |
| 10 | `organs` | Dark (2.7%) | `#0a0406` | `#efe1c8` | `#15080a` | `#3a1519` | `#c83240` | `rain` | `#451616` | Ultra-slow (`0.05×`) dark-crimson rain |
| 11 | `gpt` (GPT) | Dark (12.9%) | `#212121` | `#ececec` | `#171717` | `#424242` | `#949494` | `none` | *(fg)* | Only built-in with `advanced` overrides (`userBubbleBg: #2f2f2f`, `inputBg: #2f2f2f`, `brandColor: #fff`); migrated from `chatgpt` |
| 12 | `claude` | Dark (11.4%) | `#1f1e1b` | `#f5f1e8` | `#2b2926` | `#514b43` | `#d97757` | `none` | *(fg)* | Warm charcoal + terracotta accent |
| 13 | `cute` | **Light** (97.8%) | `#fff4f7` | `#63394d` | `#fffafd` | `#edc7d5` | `#d65f88` | `sparkles` | `#ff8cb8` | Blush pastel + 4-point sparkles |
| 14 | `eclipse` | Dark (10.0%) | `#17191c` | `#e8e4dc` | `#0f1113` | `#3c4248` | `#46c2b3` | `starfield-depth` | `#46c2b3` | Slate dark + teal starfield |
| 15 | `porcelain` | **Light** (93.9%) | `#edf0f2` | `#252a30` | `#ffffff` | `#c7cdd2` | `#3478c9` | `dots` | *(fg)* | Crisp porcelain + cobalt accent (replaces `lavender`) |
| 16 | `arcade` | Dark (9.4%) | `#15131d` | `#f4e85c` | `#0b1720` | `#305f68` | `#ff4f91` | `synapse` | `#ff4f91` | Yellow ink + neon pink pulses (replaces `copper`) |
| 17 | `blueprint` | Dark (14.7%) | `#10263b` | `#e8f1f5` | `#091a29` | `#48758d` | `#e6b84a` | `dots` | `#e6b84a` | Blueprint navy + architectural gold |
| 18 | `monolith` | Dark (12.5%) | `#202020` | `#d8d8d2` | `#121212` | `#50504b` | `#b6e05c` | `perlin-flow` | `#b6e05c` | Monochrome charcoal + lime flow (replaces `paper`) |
| 19 | `yoyo` | Dark (12.9%) | `#211f23` | `#dfdbd7` | `#141415` | `#3e5146` | `#e09d6c` | `ascii-fireflies` | `#b8e6c1` | Warm charcoal + sage ASCII fireflies (`0.8`) |

**Custom Theme Authoring & Persistence:**
- Active theme persists in `localStorage['odysseus-theme']` and syncs via `PUT /api/prefs/theme`. Up to **`MAX_CUSTOM_THEMES = 8`** custom themes persist in `localStorage['odysseus-custom-themes']` and sync via `/api/prefs/custom-themes`.
- Customizer UI (`#theme-popup`, `index.html:546-782`) provides 5 core pickers, 32 advanced pickers across 6 collapsible groups with hover-to-highlight zone previews (`_THEME_ZONE_MAP`), a harmony generator (`complementary`, `analogous`, `triadic`, `monochromatic` × `dark`/`light`), JSON import/export (`odysseus_<name>.json`), and a header **Peek** toggle (`55%` translucent surface without blur so live changes behind the modal remain sharp).
- `static/js/colorPicker.js` non-invasively upgrades native `<input type="color">` into an HSV picker with EyeDropper API (plus DOM pixel-sampling fallback), 5 dynamic harmony swatches, and 12 recent colors.
- **Note on `static/js/settings/appearance.js`:** Despite its name, this module owns **UI element visibility toggles** (`data-ui-key` → `ui_visibility.js`) and the `sensitive-blur` privacy toggle — not theme colors/fonts (which live in `#theme-modal` / `theme.js`).

---

## 3. Typography & Density System

### 3.1 Self-Hosted Fonts (`static/fonts/`, 24 `.woff2` files, SIL OFL 1.1)

Odysseus loads **zero** external font CDNs. Every font is self-hosted and declared via `@font-face` (`font-display: swap`) in `static/css/00-tokens.css:158-188`:

| Font Role | Families & Weights | Usage |
| --- | --- | --- |
| **Primary Workspace & Code** | `Fira Code` (300, 400, 600; 400 & 600 preloaded in `index.html:252-253`) | Default `body` font (`var(--font-family, 'Fira Code', monospace)`), code blocks, diffs, timestamps, metrics, ASCII motifs, `login.html`, `website/index.html` |
| **Tool Modal & Dense UI Chrome** | `Inter` (400, 500, 600; also declared inline in `index.html:220-222`) | `.modal-content` (`01-agent-chat.css:6229`), `.notes-pane` (`15-notes.css:94`), structured forms and library views |
| **Accessibility Option** | `OpenDyslexic` (400, 700) | User-selectable global UI font (`opendyslexic` in `theme.js:50`) |
| **Image Editor Text Library** | `Roboto` (400, 700), `Roboto Mono` (400, 700), `Space Grotesk` (400, 700), `Playfair Display` (400, 700), `Fraunces` (400, 700), `Syne` (400, 700), `Instrument Serif` (400), `Bebas Neue` (400), `Bungee` (400), `Lobster` (400) | Bundled so Image Editor text layers render consistently across desktop and mobile devices (`static/js/editor/text-layer.js:36-40`) |
| **User-Supplied Custom Fonts** | Any `.ttf`, `.otf`, `.woff`, `.woff2` in `static/fonts/custom/` | Served via `GET /api/fonts/custom` (`routes/font_routes.py`) and injected dynamically by `theme.js:466-490` |

**Global UI Font Selector (`FONT_MAP`, `theme.js:45-57`):**
- `mono` (default): `'Fira Code', monospace`
- `sans`: `system-ui, -apple-system, 'Segoe UI', sans-serif`
- `serif`: `Georgia, 'Times New Roman', serif`
- `opendyslexic`: `'OpenDyslexic', sans-serif`
- *(Legacy `gohu` option in `index.html:699` is normalized back to `mono` by `normalizeFont()`.)*

### 3.2 Empirical Type Scale & Spacing Rhythm

Odysseus is a **compact desktop-tool interface** rather than a consumer marketing app:

| Role | Size | Weight / Tracking / Leading | Typical Usage |
| --- | --- | --- | --- |
| Micro metadata / badges / group labels | `9px–10px` | `600`, `uppercase`, `letter-spacing: 0.04em–0.06em`, `line-height: 1` | Sidebar/settings group labels, pills, counts, timestamps, keycaps |
| Dense UI chrome & code | `11px` *(most frequent: 450×)* | `400–500`, `line-height: 1.4–1.5` | `pre, code, .hljs` (`00-tokens.css:191`), compact dropdowns, toolbar buttons, card subtext |
| Standard modal body & list items | `12px` *(274×)* | `400–500`, `letter-spacing: -0.015em` (in `Inter`), `line-height: 1.35–1.45` | Modal forms, library cards, tabs, settings rows, buttons |
| Primary body / chat / composer | `13px–14px` | `400`, `line-height: 1.5` (`--line-height: 20px`) | Chat prose, `#message` textarea (`14px`), Notes editor body (`14px`, `1.65`), `.admin-card h2` (`14px`, `600`, `-0.03em`) |
| Touch input floor (iOS) | `16px !important` | Forced under `@supports (-webkit-touch-callout: none)` + `(hover: none) and (pointer: coarse)` | Prevents iOS Safari auto-zoom on focus (`17-research.css:1651-1699`) |
| Markdown headings (`03-agent-chat.css:116-150`) | `h1 1.15em`, `h2 1.1em`, `h3 1.05em`, `h4 1.02em`, `h5 1em`, `h6 0.95em` | `h1` `700`; `h2–h6` `600`; colored by `--md-heading-1..6` | Chat & document rendered prose |
| Brand display | `2.2rem` | `700`, `135deg` gradient from `--brand-color` | Welcome screen `.welcome-name`, login brand wordmark |

**Density Modes (`00-tokens.css:223-232`, toggled on `:root`):**
- Default (`comfortable`): no class on `:root`.
- `:root.density-compact`: `font-size: 13px`; `.msg { padding: 6px 10px; margin-bottom: 4px; }`; `.list-item { padding: 4px 8px; }`.
- `:root.density-spacious`: `font-size: 16px`; `.msg { padding: 14px 18px; margin-bottom: 12px; }`; `.list-item { padding: 8px 12px; }`.
- *(Legacy `ui-scale-110/125/140` classes were removed and are explicitly stripped at boot in `index.html:89-94`.)*

---

## 4. Surface, Border, Radius, Shadow & Frosted Glass Grammar

### 4.1 `color-mix()` Surface Recipes

Use these established ratios so every new surface automatically adapts to all 19 themes (both dark and light):

| Surface / State | Recommended Expression |
| --- | --- |
| Subtle card / row fill on `--bg` or `--panel` | `color-mix(in srgb, var(--fg) 3%, transparent)` to `5%` |
| Hover fill on transparent/ghost controls | `color-mix(in srgb, var(--fg) 8%, transparent)` to `10%` |
| Active / selected pill or row fill | `color-mix(in srgb, var(--red) 12%, transparent)` to `18%` |
| Tinted accent border (callout, thinking block, selected card) | `color-mix(in srgb, var(--red) 30%, transparent)` to `45%` |
| Subtle internal divider / card header rule | `color-mix(in srgb, var(--border) 40%, transparent)` to `50%` |
| Secondary / muted label ink | `color-mix(in srgb, var(--fg) 55%, transparent)` to `65%` |
| Placeholder / disabled / empty-state ink | `color-mix(in srgb, var(--fg) 35%, transparent)` to `45%` |
| Destructive subtle border / tint | `color-mix(in srgb, var(--color-error) 27%, transparent)` |
| Elevated solid neutral surface (no transparency bleed) | `color-mix(in srgb, var(--fg) 6%, var(--panel))` |

### 4.2 Border-Radius Scale

| Token Role | Radius | Observed Frequency |
| --- | --- | --- |
| Micro indicators / inline code / inputs / base buttons | `4px` | 279× |
| Standard buttons / compact cards / badges / toolbars | `6px` | 313× *(most common)* |
| Cards (`.admin-card`), callouts, toasts, menus, composer buttons | `8px` | 174× |
| Floating tool modals (`.modal-content`), dropdowns, segmented pills | `10px` | 43× |
| Chat bubbles (`.msg`), search overlay, login card | `12px` (bubbles: `18px 18px 0 18px` user / `18px 18px 18px 0` AI) | 21×+ |
| Mobile bottom sheets & full-screen mobile workspace sheets | `14px 14px 0 0` | 10× |
| Pills, chips, close/minimize circles, switches | `999px` / `50%` | 77× / 219× |
| Edge-docked windows & fullscreen studio takeovers | `0` | 42× |

### 4.3 Elevation & Shadow Tiers

No `--shadow-*` CSS variables exist on `:root`. Match these established tiers:
- **Subtle control lift:** `0 1px 4px rgba(0, 0, 0, 0.2)`
- **Popovers, dropdowns & context menus:** `0 4px 16px rgba(0, 0, 0, 0.35)`
- **Floating tool modals & panes:** `0 8px 32px rgba(0, 0, 0, 0.45)` (`01-agent-chat.css:6228`, `15-notes.css:92`)
- **Frosted modal specular rim + deep shadow (`17-research.css:1359-1362`):** `0 14px 36px rgba(0, 0, 0, 0.5), inset 0 1px 0 color-mix(in srgb, var(--fg, #fff) 14%, transparent), inset 0 -1px 0 color-mix(in srgb, #000 14%, transparent)`
- **Focus / accent halo:** `0 0 0 3px color-mix(in srgb, var(--red) 14%, transparent)`

### 4.4 Frosted / Glassmorphism Mode (`body.theme-frosted`, `17-research.css:1260-1368`)

When a user enables Frosted mode (`#theme-frosted-toggle`), top-level chrome surfaces receive:
- `background-color: color-mix(in srgb, var(--panel, var(--bg)) 32%, transparent) !important`
- Top specular gradient: `linear-gradient(180deg, color-mix(in srgb, var(--fg, #fff) 14%, transparent) 0%, color-mix(in srgb, var(--fg, #fff) 4%, transparent) 26%, transparent 55%)`
- `backdrop-filter: blur(24px) saturate(170%)`
- `border-color: color-mix(in srgb, var(--fg) 22%, transparent)`

**Critical rule for new modals/panels in Frosted mode:** Never apply a second `backdrop-filter` to sticky headers (`.modal-header`, `.sidebar-header`) or nested cards inside a frosted container — `17-research.css:1300-1348` explicitly strips nested `backdrop-filter` (`none !important`) and lowers nested card fill to `10%` to prevent double-blur seams and GPU compositing stalls. If you add a new top-level floating pane outside `.modal-content`, add its class to the `body.theme-frosted` selector list.

---

## 5. Background Effects & Shared Animation Clock

Odysseus does **not** have a global custom wallpaper feature (custom background images exist only per-event in Calendar). Instead, `theme.js` offers **11 procedural background patterns** rendered at `z-index: 0`:

| Type | Pattern Slugs | Implementation & Notes |
| --- | --- | --- |
| **CSS-only (2)** | `none`, `dots` | `dots` renders a `20×20px` radial-gradient scaled by `--bg-effect-intensity` (`01-agent-chat.css:22-71`). |
| **Hybrid CSS + Canvas (1)** | `synapse` | `24×24px` CSS grid + `#synapse-canvas` firing up to 20 grid-aligned light pulses; pauses/hides when `body.memory-disabled` is set. |
| **Canvas via `bgEffectClock.js` (6)** | `rain`, `constellations`, `petals`, `sparkles`, `embers`, `starfield-depth` | Driven by `runBgEffect()` (`static/js/bgEffectClock.js`): capped at **`BG_EFFECT_FPS = 30`**, time-stepped against a 60 Hz baseline (`MAX_K = 4`) so 120 Hz ProMotion matches 60 Hz, and settles `SETTLE_FRAMES = 90` unpainted ticks into one static frame under `prefers-reduced-motion: reduce`. |
| **Raw rAF Canvas / DOM (2)** | `perlin-flow`, `ascii-fireflies` | `perlin-flow` (`#perlin-flow-canvas`, 350 particles) and `ascii-fireflies` (`<pre id="ascii-fireflies-background">`, 23-char luminance ramp at ~15 FPS) use raw `requestAnimationFrame` with `prefers-reduced-motion: reduce` settling into a static frame (any new effect MUST use `runBgEffect`). |
