// Source entry for static/lib/prosemirror/prosemirror.min.js, built by
// scripts/build_editor_bundles.mjs. Every ProseMirror package shares the one
// prosemirror-model / prosemirror-state instance bundled here, so callers must
// take all editor pieces from this module.
//
// Like the CodeMirror entry, the module publishes itself as
// globalThis.OdysseusProseMirror for the lazy loader in
// frontend/src/shared/platform/editorBundles.js.
import { DOMParser, DOMSerializer, Fragment, Schema, Slice } from 'prosemirror-model';
import { EditorState, NodeSelection, Plugin, PluginKey, TextSelection } from 'prosemirror-state';
import { EditorView, Decoration, DecorationSet } from 'prosemirror-view';
import {
  autoJoin, baseKeymap, chainCommands, createParagraphNear, exitCode, lift, liftEmptyBlock,
  newlineInCode, setBlockType, splitBlock, toggleMark, wrapIn,
} from 'prosemirror-commands';
import { keymap } from 'prosemirror-keymap';
import { closeHistory, history, redo, redoDepth, undo, undoDepth } from 'prosemirror-history';
import { liftListItem, sinkListItem, splitListItem } from 'prosemirror-schema-list';
import {
  addColumnAfter, addColumnBefore, addRowAfter, addRowBefore, deleteColumn, deleteRow, deleteTable,
  goToNextCell, isInTable, selectedRect, tableEditing, tableNodes,
} from 'prosemirror-tables';
import { gapCursor } from 'prosemirror-gapcursor';
import { dropCursor } from 'prosemirror-dropcursor';

/* global __ODYSSEUS_BUNDLE_VERSION__ */
export const version = __ODYSSEUS_BUNDLE_VERSION__;

const api = Object.freeze({
  version,
  DOMParser, DOMSerializer, Fragment, Schema, Slice,
  EditorState, NodeSelection, Plugin, PluginKey, TextSelection,
  EditorView, Decoration, DecorationSet,
  autoJoin, baseKeymap, chainCommands, createParagraphNear, exitCode, lift, liftEmptyBlock,
  newlineInCode, setBlockType, splitBlock, toggleMark, wrapIn,
  keymap,
  closeHistory, history, redo, redoDepth, undo, undoDepth,
  liftListItem, sinkListItem, splitListItem,
  addColumnAfter, addColumnBefore, addRowAfter, addRowBefore, deleteColumn, deleteRow, deleteTable,
  goToNextCell, isInTable, selectedRect, tableEditing, tableNodes,
  gapCursor, dropCursor,
});

globalThis.OdysseusProseMirror = api;
export default api;
