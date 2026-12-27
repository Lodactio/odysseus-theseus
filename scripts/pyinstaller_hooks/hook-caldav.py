"""Pack caldav completely: it loads its own modules by name on first use."""
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = collect_submodules("caldav")
