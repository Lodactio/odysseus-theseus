"""Isolate the process-wide upload handler around ``import app``.

Importing the application registers ``src.tool_utils``'s shared
UploadHandler. A later test that never imported the app then reserves
document uploads against that handler. In the pytest runtime the live
``uploads.json`` is often missing, so reservation fails and document
follow-up tests lose their success payload.

Use :func:`preserve_upload_handler` around any test or fixture that imports
``app``. Call :func:`bind_app_upload_handler` after a cached re-import so the
application's handler is registered for the duration of that test.
"""

from contextlib import contextmanager

from src.tool_utils import get_upload_handler, set_upload_handler


def bind_app_upload_handler(app_module):
    """Register the application's handler when a cached import left it unset."""
    handler = getattr(app_module, "upload_handler", None)
    if get_upload_handler() is None and handler is not None:
        set_upload_handler(handler)
    return app_module


@contextmanager
def preserve_upload_handler():
    """Restore the upload-handler singleton after the caller imports ``app``."""
    previous = get_upload_handler()
    try:
        yield
    finally:
        set_upload_handler(previous)
