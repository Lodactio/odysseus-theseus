# Documents editor: what to take from mature open-source editors

- **Date:** 2026-12-19.
- **Theseus base commit:** `ed0bce8` (branch `claude/project-thread-9nlofe`). All Theseus citations are `path:line` at that commit.
- **Sources** (each cloned with `git clone --depth 1` into `/tmp/oss/documents/`; read only, nothing built or run):

  | Project | URL | Commit | License | Code portable? |
  | --- | --- | --- | --- | --- |
  | CodeMirror 6 `@codemirror/merge` | https://github.com/codemirror/merge | `3bc269331394691dcce9784ba8c93b318d15535f` | MIT | yes |
  | CodeMirror 6 `@codemirror/search` | https://github.com/codemirror/search | `4db1811530f9e77239e5de8bd7bb155ffc0377e0` | MIT | yes |
  | ProseMirror `prosemirror-markdown` | https://github.com/ProseMirror/prosemirror-markdown | `6b95bfe7b1252ae04f50b3eb9577da1a866b3620` | MIT | yes |
  | ProseMirror `prosemirror-changeset` | https://github.com/ProseMirror/prosemirror-changeset | `3e1c6668116383b5bd344f3d543b7e2691c15458` | MIT | yes |
  | ProseMirror `prosemirror-collab` | https://github.com/ProseMirror/prosemirror-collab | `7736c6c9ad4407af2678112a1cad82c1d3c53dcf` | MIT | yes |
  | `@handlewithcare/prosemirror-suggest-changes` | https://github.com/handlewithcarecollective/prosemirror-suggest-changes | `653fba70ba29ef6ea6af3ad8d60244a58df7281b` | MIT | yes |
  | Tiptap (open-source monorepo, v3.30.3) | https://github.com/ueberdosis/tiptap | `8bcdaa33a636bdbca0793d94ae60f6b8af589342` | MIT (open packages only) | yes for the open packages; Pro extensions are paid and not portable |
  | Milkdown (v7.25.0) | https://github.com/Milkdown/milkdown | `4302e33df2ec18ad6fea4fda2a7b05f322edbd2e` | MIT | yes |
  | jsdiff (`diff` 9.0.0) | https://github.com/kpdecker/jsdiff | `22a52bd3b48219a2a822e81033c812d8bb6ea805` | BSD-3-Clause | yes |
  | Papa Parse 5.7.2 | https://github.com/mholt/PapaParse | `86676d17883ea5a9d21142449be1a987f22ef80e` | MIT | yes |
  | mammoth.js 1.13.1 | https://github.com/mwilliamson/mammoth.js | `1ab0bb5cb7933d05921dfcdc08d5cbee67a75868` | BSD-2-Clause | yes (Theseus already vendors 1.8.0 and uses python-mammoth) |

  Not cloned, cited for ideas only: the W3C Web Annotation Data Model `TextQuoteSelector` (a standard, no code), pandoc (GPL-2.0-or-later, only ever invoked as an external binary), pdf.js (Apache-2.0).
- **Status:** research only. Proposals need an entry in [decisions/](../decisions/) before implementation.
- **Scope note:** `routes/editor_draft_routes.py` turned out to be the *gallery image editor's* draft store (`routes/editor_draft_routes.py:1-17`), not the document editor, so it is out of scope here like `routes/editor_agent_routes.py`.

## How the editor is actually built

There is no editor library. Every surface is hand-rolled on browser primitives:

- **Source / code view** is a plain `<textarea>` with a highlight.js-rendered `<code>` layer behind it and a separate line-number gutter (`frontend/src/features/documents/ui/editor/sourceEditor.js`, `sourceEditorBinding.js`). Edits go through `document.execCommand('insertText')` to keep the browser's native undo stack, with a manual splice fallback for mobile browsers where that command no-ops (`ui/editor/sourceEditor.js:35-52`).
- **Rich text** (`richtext` and `email` documents) is a `contenteditable` div, `#doc-email-richbody`, driven by `document.execCommand` (80 call sites across the feature: `formatBlock`, `insertHTML`, `fontName`, `foreColor`, `insertUnorderedList`, `styleWithCSS`, and so on). After every change, the sanitized `innerHTML` is copied back into the hidden textarea, which is still the source of truth for saving (`ui/richEditor/richBodySync.js:24-56`, `:76-84`). Rich documents are stored as HTML.
- **Visual Markdown** uses the same `contenteditable` surface over Markdown documents. A hand-written codec renders a supported subset of Markdown to HTML and serializes the DOM back (`domain/markdownVisualCodec.js`, 1,652 lines). A compatibility inspector refuses Visual mode for any document the codec can't round-trip (`domain/markdownVisualCodec.js:260`). A source-fidelity layer rewrites only the blocks that changed (`domain/sourceFidelity.js`, `domain/sourceSegmentation.js`, `ui/richEditor/markdownVisualSync.js:1-17`). These four files total about 4,070 lines. A *second* hand-written Markdown renderer, `static/js/markdown.js` (2,433 lines; `mdToHtml` at `:1473`), is used for previews and chat, and the codec has to agree with it.
- **Tables** in rich mode are edited by cloning the table, changing the clone and swapping it back in with `execCommand('insertHTML')`, so the swap lands on the native undo stack (`ui/richTables.js:89-105`).
- **Undo/redo** is the browser's native stack (`ui/header/headerActions.js:596-637`). Any programmatic `textarea.value = …` or `innerHTML = …` (AI updates, version restore, diff exit) silently clears that stack.

To be fair to the existing work, the visual-Markdown layer is careful engineering. It refuses to open documents it would rewrite, and it preserves the exact source bytes of untouched blocks. Most off-the-shelf Markdown WYSIWYG editors (Milkdown, Tiptap Markdown) do **not** do the second part; they re-serialize the whole document. The weaknesses are mostly around it: execCommand fragility, a subset-only Markdown model, and the surrounding diff, version, suggestion, CSV and export plumbing.

## Where Theseus stands today

| Sub-feature | Today (file:line) | Verdict |
| --- | --- | --- |
| Source editing | textarea + hljs overlay + gutter (`ui/editor/sourceEditor.js`, `sourceEditorBinding.js`) | Works for small docs. No folding, multi-cursor, bracket matching or virtualized rendering; the whole file is re-highlighted on a debounce. Replaceable by CodeMirror 6. |
| Rich text | contenteditable + 80 `execCommand` calls (`ui/richEditor/*.js`) | `execCommand` is deprecated and inconsistent across browsers (the code itself documents several browser-specific workarounds, e.g. `ui/richEditor/formatting.js:129-140`). It is the main long-term risk. |
| Visual Markdown | own codec + inspector + source-fidelity (`domain/markdownVisualCodec.js:260`, `:759`, `:1618`) | Careful but subset-only: footnotes, reference links, titled links/images, raw HTML and math all force Source mode (`domain/markdownVisualCodec.js:30-43`). Keep the fidelity idea; long term, replace the model. |
| Undo | native browser stack (`ui/header/headerActions.js:596-637`) | Lost after any programmatic content swap (AI edit, restore, diff exit). There is no document-model history. |
| AI edits | server applies exact-unique FIND/REPLACE (`src/agent_tools/document_tools.py:314-338`, `:942-970`) and writes a version; client animates a 2.5 s overlay (`ui/aiUpdates/documentUpdate.js:156`) | Exact-unique anchoring is safe but brittle: a whitespace or entity difference fails the edit. The repair hints help (`:741-800`). |
| AI suggestions | `<<<FIND>>>/<<<SUGGEST>>>/<<<REASON>>>` blocks (`document_tools.py:341-362`); queue stored only in `localStorage` (`ui/suggestions.js:120-135`) | Not synced across devices or browsers, and lost when storage is cleared. Anchored by `indexOf(find)`. The card is positioned by counting `\n` before the match (`ui/suggestions.js:285-292`), which is wrong whenever lines soft-wrap. |
| Diff review | O(m·n) LCS on lines with `Uint16Array` DP, capped at 500,000 cells; above the cap the whole middle becomes one delete+insert chunk (`ui/diffViewer.js:76-138`, `:142-153`) | Line-level only, with no intra-line word highlighting. Large rewrites degrade to "everything changed". Reconstruction re-diffs on every resolve (`:520-548`). |
| Version list summaries | positional line compare (`domain/documentKinds.js:35-59`) | **Wrong output:** inserting one line near the top marks every later line as changed. |
| Version storage | full snapshot per version, no unique `(document_id, version_number)` (`core/database.py:424-434`); `version_count + 1` computed in Python in five places (`routes/document/document_routes.py:919`, `:1119`; `src/agent_tools/document_tools.py:713`, `:867`, `:971`) | Two concurrent writers (an AI tool call and an autosave) can create duplicate version numbers. |
| Version list API | `GET /versions` returns `content` for every version (`routes/document/document_routes.py:1056-1076`); the client then diffs all adjacent pairs (`ui/history/versionHistory.js:100-109`) | Payload grows as versions × document size. |
| Save concurrency | `PUT` has no base version (`routes/document/document_helpers.py:35-38`, `application/persistence.js:262-270`) | Last writer wins. A stale autosave can overwrite an AI edit that landed in between. |
| Checkpoint coalescing | autosave within 60 s overwrites the latest `source="user"` version in place (`routes/document/document_routes.py:898-913`) | **Bug:** an explicit "Save version" checkpoint (`force_version`, summary "Saved version") is itself `source="user"`, so the next autosave within 60 s rewrites the checkpoint's content. The same happens to a "Restored from vN" row. The spec calls versions "immutable snapshots". |
| Find/replace | literal, always case-insensitive (`ui/findReplace.js:79-128`, `:231-249`) | No regex, case or whole-word options. **Bug:** offsets found in `toLocaleLowerCase()` text are applied to the original string, which breaks when lowercasing changes length (e.g. `İ` → `i̇`). |
| CSV view | hand-rolled parser (`ui/previewModes.js:343-368`); table edits re-serialize the whole file (`:380-396`) | Comma only (no TSV, `;` or delimiter sniffing). Blank or whitespace-only rows are dropped, `\r\n` becomes `\n`, short rows are padded, and fields containing `\r` aren't quoted. The first cell edit silently rewrites the file. The whole table goes into the DOM, unvirtualized. |
| DOCX export | Rich: HTML walker → `docx` 8.5.0 (`ui/exportDocx.js:1021-1060`). Markdown/docx-language: a per-line regex that only knows `#` headings, `**bold**` and `*italic*` (`ui/exportDocx.js:1062-1084`, chosen at `:1117-1119`) | **Weak:** Markdown export drops lists, tables, links, code, quotes and images. An imported DOCX (stored as extracted Markdown) exports back as headings plus paragraphs. |
| DOCX import/preview | MarkItDown → Markdown; python-mammoth HTML preview (`routes/document/document_routes.py:345-421`, `:423-451`) | Sound. Images inside the DOCX are not carried into the editable text. |
| DOCX↔PDF conversion | LibreOffice subprocess (`routes/document/document_routes.py:453-532`) with `_CONVERSION_TIMEOUT_SECONDS = 120` (`:27`) | Works, but the timeout is a hardcoded, hardware-dependent constant (**project-rule flag**). |
| Outline | `static/js/documentOutline.js` (ATX + fences) | Fine for its job. A parser-backed outline would come free with a real Markdown AST. |
| Stats | `static/js/documentStats.js` (`Intl.Segmenter`) | Good: Unicode-correct with a fallback. Keep. |
| Code view / HTML preview | hljs, sanitized iframe (`ui/previewModes.js`) | Fine. |

## Reference projects

**CodeMirror 6 (`@codemirror/merge`, `@codemirror/search`; MIT).** The standard browser code editor (used by Chrome DevTools, Replit and Obsidian's source mode). It is relevant because Theseus's source mode, diff review and find/replace are hand-rolled versions of things CodeMirror ships as maintained packages. `unifiedMergeView` renders an inline diff against an "original" document with per-chunk Accept/Reject buttons (`merge/src/unified.ts:60-90`, `acceptChunk` `:221`, `rejectChunk` `:239`). Its diff is a diff-match-patch-style algorithm with prefix/suffix trimming, half-match splitting, and a `scanLimit`/`timeout` that degrades to a coarser but still useful diff rather than "all changed" (`merge/src/diff.ts:24-100`, `:451-480`). `presentableDiff` cleans the result for display. The search package offers literal/regex/case-sensitive/whole-word queries with `$1`/`$&` replacement (`search/src/search.ts:87-126`, `:330-334`). Its `SearchCursor` normalizes each code point separately and maps matches back to original positions, which avoids Theseus's case-folding offset bug (`search/src/cursor.ts:66-90`).

**ProseMirror (`prosemirror-markdown`, `prosemirror-changeset`, `prosemirror-collab`; MIT).** The document-model editor underneath Tiptap, Milkdown, BlockNote, Atlassian and the NYT. It replaces `execCommand` with a schema-checked document tree, transactions, and a real undo history that survives programmatic edits. `prosemirror-markdown` parses with markdown-it and serializes with configurable escaping and tight-list handling (`prosemirror-markdown/src/to_markdown.ts:193-200`, `esc` at `:434-445`; token mapping in `from_markdown.ts:93-140`). `prosemirror-changeset` computes document-level diffs. `prosemirror-collab` shows the minimal version-number protocol: a client's steps are accepted only against the current authority version (`prosemirror-collab/src/collab.ts:36-40`, `receiveTransaction` `:102-122`).

**`@handlewithcare/prosemirror-suggest-changes` (MIT).** A free, Google-Docs-style suggestion mode for ProseMirror. Four marks (`insertion`, `deletion`, `modification`, `blockBoundarySuggestion`) plus a `dispatchTransaction` decorator turn ordinary edits into suggestions, with `applySuggestion(s)` and `revertSuggestion(s)` commands (`README.md:178-208`; `src/withSuggestChanges.ts`, `src/commands.ts`, `src/schema.ts`). This is what the AI "suggest" flow wants: suggestions live *inside* the document, survive reloads when saved, and need no text search to re-anchor.

**Tiptap (open packages MIT; Pro paid).** A headless ProseMirror wrapper with a large MIT extension set. The cloned repo includes MIT `extension-find-and-replace`, `extension-table`, `extension-table-of-contents`, `extension-unique-id`, `markdown` (based on `marked`) and `static-renderer`. Its open `packages/ai-toolkit` (0.4.0, MIT) contains only a server-side helper that stamps a stable `_hash` attribute on every block node (`tiptap/packages/ai-toolkit/src/hash-extension/server-ai-toolkit-hash-extension.ts:1-110`), so AI edits can target blocks by id, plus a Yjs-based streaming-reveal effect (`src/streaming-reveal.ts`). **Paid, not portable:** per tiptap.dev, Tracked Changes (`@tiptap-pro/extension-tracked-changes`, alpha), Comments, the client AI Toolkit and agents, and the DOCX import/export conversion are separately licensed Pro/cloud products. Don't build a plan that depends on them.

**Milkdown (MIT).** A Markdown-first WYSIWYG editor on ProseMirror plus remark. Its two newest plugins match Theseus's AI flow almost exactly:
- `plugin-streaming` buffers LLM Markdown tokens, re-parses on a throttle, and applies only the diff to the live document (`milkdown/packages/plugins/plugin-streaming/src/flush.ts:15-60`). It supports replace-whole-doc, insert-at-cursor and replace-selection modes (`src/types.ts`), and can hand off to diff review when it ends (`diffReviewOnEnd`).
- `plugin-diff` keeps a pending "new doc", recomputes changes after each accept, and records rejections as ranges (`milkdown/packages/plugins/plugin-diff/src/diff-plugin.ts:14-120`). It uses a structural doc diff with an LCS cap and a single-step fallback (`milkdown/packages/prose/src/toolkit/diff/diff-compute.ts:29-33`, `:622`).

**jsdiff (BSD-3).** A Myers O(ND) diff for lines, words, words-with-space, sentences and characters. It takes `maxEditLength` and `timeout` options (`jsdiff/src/diff/base.ts:145-149`) and has unified patch create/apply/reverse (`jsdiff/src/patch/`). It's the drop-in library for the diff viewer and version summaries with no editor change, and it ships a UMD build like the libraries Theseus already vendors.

**Papa Parse (MIT).** The de-facto CSV parser: delimiter and newline sniffing, `skipEmptyLines` as an *option* rather than forced, quoting control on unparse, and `escapeFormulae` against spreadsheet formula injection (`PapaParse/papaparse.js:179-300`, `:366-395`).

**mammoth (BSD-2).** Already in use (python-mammoth server-side; `static/lib/mammoth.browser.min.js` 1.8.0 vendored). Its `styleMap` and `convertImage` options (`mammoth.js/README.md:190-300`) are the unused levers for better import fidelity.

## Pattern map

### 1. Rich editing on `execCommand`
- **Reference:** ProseMirror's transaction model (any `prosemirror-*`), Tiptap's MIT StarterKit/Table/Link/TextAlign/Highlight/Color/FontFamily extensions (`tiptap/packages/extension-*`).
- **Recommendation:** adopt a library (ProseMirror via Tiptap core, MIT) in a later phase, behind a decision record. The rich-text action vocabulary in `ui/richEditor/formatting.js:14-44` maps almost one-to-one onto Tiptap commands. **Needs owner sign-off** (a new editor surface, even if the toolbar stays). Also see the vendoring cost under recommendation 10.

### 2. Visual Markdown codec (subset only, two Markdown parsers to keep in agreement)
- **Reference:** `prosemirror-markdown` (markdown-it based; `src/from_markdown.ts`, `src/to_markdown.ts`), Milkdown's remark transformer (`milkdown/packages/transformer/`), Tiptap `packages/markdown` (marked).
- **What they do better:** a full CommonMark/GFM parse into a schema, so footnotes, reference links and raw HTML become nodes instead of "refuse Visual mode".
- **What Theseus does better:** byte-exact preservation of untouched blocks. None of the three references does this. Milkdown and Tiptap re-serialize everything.
- **Recommendation:** when the editor moves to ProseMirror, keep `domain/sourceSegmentation.js`/`sourceFidelity.js` as the "only re-emit changed top-level blocks" layer on top of `prosemirror-markdown`'s serializer. This idea is worth more than the codec itself. Don't port Milkdown's transformer wholesale.

### 3. Diff review and version summaries
- **Reference:** jsdiff `diffLines` + `diffWordsWithSpace` (`jsdiff/src/diff/line.ts`, `word.ts`, options at `base.ts:145-149`). CodeMirror's `presentableDiff` and `unifiedMergeView` (`merge/src/diff.ts:479`, `merge/src/unified.ts:60-250`). Milkdown `plugin-diff` for the rich side.
- **Recommendation, step 1 (adopt library, no UI change):** vendor jsdiff's UMD build. Replace `diffLines` in `ui/diffViewer.js:76-138` and `_buildDiffSummary` in `domain/documentKinds.js:35-59` with jsdiff, and add word-level highlighting inside changed lines. Use jsdiff's `timeout` instead of the all-or-nothing `maxCells` fallback. The diff time budget is hardware-dependent, so expose it as a setting with a default (**project-rule flag**).
- **Step 2:** if the source editor moves to CodeMirror (recommendation 8), `unifiedMergeView` replaces `ui/diffViewer.js` almost entirely. Its accept/reject-per-chunk model is exactly what `_resolveChunk` (`ui/diffViewer.js:478-518`) reimplements.

### 4. Lost updates and duplicate version numbers
- **Reference:** `prosemirror-collab`'s version check (`src/collab.ts:102-122`): steps based on a stale version are rejected and the client rebases. The same shape as HTTP `If-Match`/ETag.
- **Recommendation (idea only, our own code):**
  - Add `base_version` to `DocumentUpdate` (`routes/document/document_helpers.py:35-38`). Return 409 with the current version and content when it doesn't match `doc.version_count`, and have `application/persistence.js:262` send it. On 409 the client shows the existing diff review (old = server, new = local) instead of overwriting.
  - Add a unique index on `(document_id, version_number)`.
  - Allocate numbers with a conditional `UPDATE documents SET version_count = version_count + 1 WHERE id = ? AND version_count = ?`, the same compare-and-swap pattern `patch_document` already uses for titles (`routes/document/document_routes.py:953-985`).
  - Centralize the five `version_count + 1` sites into one helper.

### 5. Checkpoint coalescing overwrites explicit versions (bug)
- **Reference:** none needed. This is a local bug.
- **Recommendation:** coalesce only into rows marked as autosave. Either add a `kind` column (`autosave`/`checkpoint`/`restore`/`ai`) to `DocumentVersion`, or at minimum skip coalescing when `latest_ver.summary` isn't "Manual edit". Fix at `routes/document/document_routes.py:898-913`. Add a regression test: force a version, autosave within 60 s, and assert the checkpoint content is unchanged.

### 6. Version list payload
- **Reference:** Etherpad, Google Docs and Tiptap's (paid) history all list metadata and load content lazily. Idea only.
- **Recommendation:** have `GET /versions` return metadata plus server-computed `added/removed` line counts (Python `difflib` at write time, stored on the row). Fetch content only via the existing `GET /version/{num}` (`routes/document/document_routes.py:1081`). Optionally add a retention setting (keep all checkpoints, thin autosaves older than N days). Retention counts are a user preference, not a model limit.

### 7. AI suggestions and edit anchoring
- **Reference:**
  - Tiptap MIT `ai-toolkit` `_hash` block ids (`server-ai-toolkit-hash-extension.ts:58-110`) and Tiptap `extension-unique-id`: anchor by block id, not text.
  - `prosemirror-suggest-changes`: suggestions as marks in the document.
  - W3C Web Annotation `TextQuoteSelector` (`exact` + `prefix` + `suffix`): text anchoring that survives nearby edits and disambiguates repeats.
- **Recommendation, near term (idea, our code):**
  - Store suggestions server-side in a small `document_suggestions` table (doc id, base version, find, replace, reason, prefix/suffix context, status) instead of `localStorage` (`ui/suggestions.js:120-135`), so they roam with the document and survive cache clears. The spec already worries about cross-device durability for other features.
  - In `parse_suggest_blocks`/`edit_document`, when an exact FIND isn't unique, accept a match that is unique once ±N characters of context are considered, rather than failing.
  - Position cards from a DOM `Range` (`getBoundingClientRect` on a mirror element) instead of counting newlines (`ui/suggestions.js:285-292`).
- **Long term (adopt library):** with a ProseMirror editor, render AI suggestions with `prosemirror-suggest-changes`. The model's FIND/REPLACE is applied as a suggest-mode transaction, and the user's accept/reject is `applySuggestion`/`revertSuggestion`.

### 8. Source editor
- **Reference:** CodeMirror 6 core plus `@codemirror/search`, `@codemirror/merge` and language packages.
- **Recommendation:** adopt the library. It replaces `ui/editor/sourceEditor.js`, `sourceEditorBinding.js`, most of `ui/findReplace.js` and `ui/diffViewer.js`, and the highlight overlay, while keeping the same pane and toolbar (CodeMirror is themeable to the current look). **Needs owner sign-off.** The visible look can stay, but the textarea id that many modules query (`doc-editor-textarea`, e.g. `ui/suggestions.js:22`, `ui/diffViewer.js:27`) becomes an adapter, which touches dozens of files. Undo becomes a real history that survives AI updates (dispatch the AI change as a transaction, not `value =`).

### 9. Find/replace
- **Reference:** `search/src/search.ts:87-126` (query options), `:330-334` (regex replacement with `$&`/`$n`), `search/src/cursor.ts:66-90` (per-code-point normalization with original offsets).
- **Recommendation:** if CodeMirror isn't adopted soon, port the cursor approach (MIT, keep the notice) into `ui/findReplace.js` to fix the case-fold offset bug at `:109-110` and `:233-234`. Add case-sensitive, whole-word and regex toggles. The toggles are small UI additions and need owner sign-off on placement. Tiptap's MIT `extension-find-and-replace` is the rich-text counterpart for later.

### 10. CSV view
- **Reference:** Papa Parse `parse` (delimiter/newline detection) and `unparse` (`papaparse.js:179-300`, `escapeFormulae` `:296-299`, `:384-386`).
- **Recommendation:** adopt the library (vendor `papaparse.min.js`, MIT). Parse with the detected delimiter and newline and keep them for re-serialization. Stop dropping blank rows (`ui/previewModes.js:359`, `:366`). Do a minimal re-serialize: replace only the edited row's line when the row had no multiline quoted fields, so viewing plus one edit doesn't rewrite the whole file. Note that SheetJS (`static/lib/xlsx.full.min.js`) is already vendored and can parse CSV, but it normalizes more aggressively. Papa Parse is the better fit for round-tripping.

### 11. DOCX export from Markdown
- **Reference:** none needed for the fast fix. For the high-fidelity option, pandoc (GPL-2.0-or-later) as an optional external binary, like LibreOffice already is (`routes/document/document_routes.py:501-503`).
- **Recommendation, fast (our code):** in `exportAsDocx` (`ui/exportDocx.js:1101-1137`), render Markdown through the app's existing `mdToHtml` (`static/js/markdown.js:1473`) and feed the result to the existing `_richTextToDocxChildren` HTML walker (`ui/exportDocx.js:1052`), which already handles lists, tables, images and links. Delete `_markdownToDocxChildren`. Also teach `_docxBlocksFromNodes` (`:1021-1050`) about `PRE` (preserve line breaks, monospace run) and `BLOCKQUOTE` (indent).
- **Optional server path:** `POST /api/document/{id}/export-docx?engine=pandoc` when `pandoc` is on PATH, with `--reference-doc` styling. The subprocess timeout must be a setting (**project-rule flag**).

### 12. DOCX import fidelity
- **Reference:** mammoth `styleMap` and `convertImage` (`mammoth.js/README.md:190-300`; `lib/images.js`).
- **Recommendation (adopt existing dependency):** import with python-mammoth directly (it is already the preview dependency). Use a `convert_image` hook that stores each embedded image through `UploadHandler` and emits an upload reference. Then convert the HTML to Markdown, or store it as a `richtext` document. The `styleMap` should map common "Title"/"Subtitle"/"Quote" styles. MarkItDown stays as the fallback.

### 13. Hardcoded conversion timeout
- **Recommendation:** move `_CONVERSION_TIMEOUT_SECONDS` (`routes/document/document_routes.py:27`) into settings with 120 s as the default (**project-rule flag**: conversion time depends on host hardware and document size). Leave `DIFF_DISPLAY_MS` (`ui/aiUpdates/documentUpdate.js:156`) alone; it is a UI animation constant, not a hardware limit.

### 14. AI streaming into the document
- **Reference:** Milkdown `plugin-streaming` (`flush.ts:15-60`; throttle, insert strategies, `diffReviewOnEnd`).
- **Recommendation (idea only for now):** the "parse the partial buffer, diff against the original, apply only the changes, then hand off to diff review" loop is the right model for AI edits once a structured editor exists. Today `ui/aiUpdates/liveStream.js` writes the textarea directly. Make the throttle interval a setting if adopted.

## Ranked recommendations

1. **Fix checkpoint coalescing (bug).** Explicit "Save version" and "Restored from vN" rows are overwritten by the next autosave within 60 s. Effort S. Risk low. License route: own code. Touches `routes/document/document_routes.py:898-913`, optionally `core/database.py:424-434` (a `kind` column plus migration), and tests.
2. **Markdown → DOCX export through the existing HTML walker.** Lists, tables, links, images and code survive export, including round-trips of imported DOCX. Effort S. Risk low (same `docx` 8.5.0 library). License route: own code. Touches `frontend/src/features/documents/ui/exportDocx.js:1021-1137`.
3. **Optimistic concurrency and version-number integrity.** Add `base_version` with 409 on `PUT`, a unique `(document_id, version_number)` index, a CAS-allocated version number, and one helper for all five writers. Effort M. Risk medium (needs the client 409 path, which can reuse diff review). License route: idea from `prosemirror-collab` (MIT), our own code. Touches `routes/document/document_helpers.py`, `routes/document/document_routes.py:869-940`, `:1102-1140`, `src/agent_tools/document_tools.py:713`, `:867`, `:971`, `core/database.py`, `frontend/src/features/documents/application/persistence.js`.
4. **Replace the hand-rolled diffs with jsdiff.** Line diff, word-level intra-line highlighting, correct version summaries, and a time budget instead of "everything changed". Effort S–M. Risk low. License route: adopt the library (BSD-3, vendored UMD with a `THIRD_PARTY_PROVENANCE.json` entry). Touches `ui/diffViewer.js:76-153`, `domain/documentKinds.js:35-59`, `ui/history/versionHistory.js:100-109`, `static/lib/`. **Project-rule flag:** make the diff time budget a setting.
5. **Fix find/replace and add options.** Fix the case-fold offset bug by porting CodeMirror `SearchCursor`'s per-code-point mapping. Add case/whole-word/regex toggles. Effort S (fix) to M (options). Risk low. License route: port from `search/src/cursor.ts` and `search/src/search.ts` (MIT, keep the notice). Touches `ui/findReplace.js`. The new toggles **need owner sign-off** on placement.
6. **CSV view on Papa Parse with minimal re-serialization.** Effort S–M. Risk low. License route: adopt the library (MIT). Touches `ui/previewModes.js:339-460`, `static/lib/`.
7. **Server-side suggestions with context anchoring.** Add a `document_suggestions` table, store prefix/suffix context, position cards by DOM range, and accept context-unique matches in the AI tools. Effort M. Risk medium (schema plus migration; SSE payload gains fields). License route: idea from the W3C TextQuoteSelector, Tiptap `_hash`, and `prosemirror-suggest-changes`; our own code. Touches `src/agent_tools/document_tools.py:341-372`, `routes/document/`, `core/database.py`, `ui/suggestions.js`.
8. **Lighter versions API plus a retention setting.** Effort S–M. Risk low. License route: own code. Touches `routes/document/document_routes.py:1056-1100`, `ui/history/versionHistory.js`.
9. **DOCX import via python-mammoth with images and a style map.** Settings-driven timeout for LibreOffice/pandoc. Effort M. Risk low–medium. License route: existing dependency (BSD-2). Touches `routes/document/document_routes.py:27`, `:345-421`, `src/office_doc.py`, settings. **Project-rule flag** for the timeouts.
10. **Source editor on CodeMirror 6** (`@codemirror/view`, `state`, `commands`, `search`, `merge`, language packs). This replaces the textarea overlay, find/replace and diff review, and gives a real undo history. Effort L. Risk medium–high: many modules address `#doc-editor-textarea` directly, and mobile behaviour must be re-verified. License route: adopt the library (MIT). Theseus has no bundler, so this needs a one-time prebuilt ESM bundle under `static/lib/` with provenance, in the same way `docx` and `mammoth` are vendored. CodeMirror packages must share one `@codemirror/state` instance, so ship one bundle, not several. **Needs owner sign-off** and a decision record.
11. **Rich and visual-Markdown editor on ProseMirror** (Tiptap core MIT, `prosemirror-markdown`, `prosemirror-suggest-changes`), keeping Theseus's block-level source-fidelity layer. Track changes, AI streaming and diff review follow Milkdown's `plugin-streaming`/`plugin-diff` designs. Effort XL. Risk high: the email composer shares the same surface (`ui/richEditor/richBodySync.js:76-104`), and stored rich HTML must parse into a schema without loss. License route: adopt the libraries (MIT) and port ideas from Milkdown (MIT). Avoid Tiptap Pro packages. **Needs owner sign-off** and a decision record. Do it after recommendation 10, so the bundling approach is proven on a smaller surface.

## Not worth taking

- **Tiptap Pro (Tracked Changes, Comments, AI Toolkit client/agents, DOCX conversion, Collaboration History).** These are paid, proprietary-licensed packages and services, incompatible with a self-hosted AGPL product. The MIT alternatives above cover the need.
- **Yjs / collaborative editing (`y-prosemirror`, Hocuspocus, Etherpad).** Theseus documents are single-owner, so the real problem is AI-vs-autosave races, which recommendation 3 solves with a version check. CRDT state is also opaque to the model, which needs plain text. Worth reconsidering only if multi-user co-editing becomes a goal.
- **Milkdown as the editor itself.** Its plugins are good references, but its Markdown pipeline (remark) re-serializes whole documents and would lose Theseus's byte-exact fidelity guarantee. Its Crepe UI would also be a redesign. Take the ideas, not the editor.
- **Lexical.** MIT and capable, but its Markdown and track-changes ecosystem is thinner than ProseMirror's, and no suggest-changes plugin of comparable maturity was found. One document-model family (ProseMirror) for rich, Markdown and suggestions is simpler.
- **BlockNote / AFFiNE (BlockSuite) / Novel / Plate.** These are block-UI products (Notion-style) built around React. Adopting them would be a frontend redesign and add a React runtime to a vanilla-JS app. BlockNote's AI and XL packages are also not all MPL/MIT (it uses a dual license for some packages). Ideas such as slash menus and drag handles already exist in Theseus (`ui/richEditor/slashMenu.js`).
- **OnlyOffice / Collabora.** These are AGPL document servers. They could embed real Word editing, but they bring a heavy separate service and a separate document model the AI can't edit as text. Out of proportion for this app; ideas only.
- **pdf.js for client rendering.** Theseus already renders pages server-side with PyMuPDF, and PDF forms work through that path. pdf.js (Apache-2.0) would add a client text layer, but it is low value relative to the items above.
- **SheetJS for CSV.** It is already vendored, but it is tuned for spreadsheet semantics (type coercion, normalization) rather than faithfully round-tripping a text file. Papa Parse fits the "CSV is a text document" model better.
- **Replacing `static/js/documentStats.js`.** It is already correct and Unicode-aware.
