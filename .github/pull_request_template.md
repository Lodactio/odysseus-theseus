## Summary

<!-- One paragraph: what changed and why. "Fixed bug" and "Added feature" are not summaries. -->

## Target branch

- [ ] This PR targets **`dev`** of **Lodactio/odysseus-theseus**. Theseus work lands in this repository. Upstream Odysseus contributions go to [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus), not here.
- [ ] Or: this is a slice of an authorized campaign and targets that campaign's branch. Name the parent issue under **Linked Issue**, with `Part of`. See [the campaign policy](https://github.com/Lodactio/odysseus-theseus/blob/dev/docs/theseus/rules/campaigns.md).

<!-- Inherited note: the previous template also mentioned **`lab`** in a private upstream maintainer-preview repository. That route is not the Theseus workflow. -->

## Linked Issue

<!-- Link the Theseus issue this resolves, or related Theseus work, for example:
     Fixes #NNN
     Part of #NNN

     A slice of a campaign uses "Part of", also in its commit messages: a
     closing keyword there closes the issue when the commit reaches dev.

     Upstream Odysseus issues belong on odysseus-dev/odysseus, for example
     upstream modularization tracker #4071. Label those as upstream.

     The inherited description checker still looks for a #NNN reference.
-->

Part of #

## Documentation impact

<!-- Say whether this change adds, moves, renames, or edits documentation.
     If it does, update docs/theseus/documentation-inventory/ in the same PR,
     keep relative links and heading anchors valid, and run:
     python scripts/check_docs.py
     When importing upstream changes, classify new documents and confirm that
     a root plans/ directory was not reintroduced. When a Theseus plan closes,
     link the delivery evidence in docs/theseus/PROGRESS.md and remove it from
     active navigation. -->

- [ ] No documentation impact
- [ ] Documentation changed; inventory, links, and `python scripts/check_docs.py` were updated or checked

## Type of Change

- [ ] Bug fix (non-breaking — fixes a confirmed issue)
- [ ] New feature (non-breaking — adds new behaviour)
- [ ] Breaking change (changes or removes existing behaviour)
- [ ] Refactor / cleanup (behaviour unchanged)
- [ ] Documentation only
- [ ] CI / tooling / configuration

## Checklist

- [ ] I searched [Theseus pull requests](https://github.com/Lodactio/odysseus-theseus/pulls) — this is not a duplicate.
- [ ] This PR targets `dev` of Lodactio/odysseus-theseus, or the branch of the authorized campaign linked above
- [ ] My changes are limited to the scope described above — no unrelated refactors or whitespace changes mixed in.
- [ ] I actually ran the app (`docker compose up` or `uvicorn app:app`) and verified the change works end-to-end. Type-checks and unit tests are not enough.
- [ ] I did not run the app/runtime validation and stated that gap in **How to Test**. Leave this unchecked when the app-run box above is checked.

## How to Test

<!-- Step-by-step instructions a reviewer can follow to verify this works.
     Do not leave this empty — a PR without test steps will be sent back. -->

1.
2.
3.

## Visual / UI changes — REQUIRED if you touched anything that renders

**Anything that changes what the UI looks like — buttons, icons, padding, colors, fonts, spacing, layout, CSS, HTML, SVG, or any `static/js/` module that draws to the DOM — needs all of the following. PRs that change rendering without these WILL be closed.**

- [ ] **Screenshot or short clip** of the change in the running app, attached below. Mobile screenshot too if the change affects mobile.
- [ ] **Style match**: the change uses Odysseus's existing visual language. Specifically:
  - Reuse existing CSS variables (`--red`, `--fg`, `--bg`, `--card`, `--border`, etc.) — do not introduce new color values, font sizes, or spacing units.
  - Reuse existing button/input/card/border classes. Don't invent parallel styling.
  - **No Unicode emoji in UI or code.** Use inline SVG (matching the monochrome icon style already in `static/index.html`) or plain text.
  - Monospaced font (`Fira Code`) for primary UI text. Don't override.
  - Dark theme is the default; any light-mode work must be wired through the existing theme system, not hard-coded.
- [ ] **No new component patterns.** If a similar widget already exists in the app, extend it instead of writing a parallel one.
- [ ] **I am not an LLM agent submitting a bulk PR.** If you are, describe the problem in a [Theseus issue](https://github.com/Lodactio/odysseus-theseus/issues) first. Bulk auto-generated PRs that don't match the project's visual style are closed on sight, even when the underlying fix is correct.

### Screenshots / clips

<!-- Drag and drop images or a screen recording here. Required for any UI/visual change. -->
