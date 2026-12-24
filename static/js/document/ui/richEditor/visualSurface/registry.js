// ui/richEditor/visualSurface/registry.js
/**
 * Which visual editors currently run on ProseMirror. Kept free of imports so
 * every rich-editor module can ask without an import cycle. A surface that is
 * not registered is the classic contenteditable editor.
 */
const surfaces = new WeakMap();

/** The live ProseMirror surface of a rich body, or null. */
export function visualSurfaceFor(rich) {
  return (rich && surfaces.get(rich)) || null;
}

export function registerVisualSurface(rich, surface) {
  surfaces.set(rich, surface);
}

/** Take ProseMirror off a rich body; its content is cleared. */
export function releaseVisualSurface(rich) {
  const surface = visualSurfaceFor(rich);
  if (!surface) return;
  surfaces.delete(rich);
  surface.destroy();
}

/** queryCommandState() for whichever engine is live. */
export function richCommandState(rich, command) {
  const surface = visualSurfaceFor(rich);
  return surface ? surface.commandState(command) : document.queryCommandState(command);
}
