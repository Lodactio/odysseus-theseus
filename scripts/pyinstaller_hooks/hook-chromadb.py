"""Pack the ChromaDB client: it loads its parts by the names in its settings.

The app only connects to a ChromaDB service, so the server is left out.
"""
from PyInstaller.utils.hooks import collect_submodules

_NOT_USED = ("chromadb.test", "chromadb.server", "chromadb.cli")

hiddenimports = collect_submodules(
    "chromadb",
    filter=lambda name: not any(name == part or name.startswith(part + ".") for part in _NOT_USED),
)
