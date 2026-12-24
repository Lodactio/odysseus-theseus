"""Special-use flags and usual names of the mail folders with a role.

The web app and the agent's mail server look for a role's folder by flag
first, then by these names in order.
"""

from __future__ import annotations

FOLDER_ROLE_FLAGS = {
    "trash": ("\\Trash",),
    "archive": ("\\Archive", "\\All"),
    "junk": ("\\Junk",),
    "sent": ("\\Sent",),
    "drafts": ("\\Drafts",),
    "starred": ("\\Flagged",),
}

FOLDER_ROLE_CANDIDATES = {
    "trash": ("Trash", "[Gmail]/Trash", "[Google Mail]/Trash", "Bin", "[Gmail]/Bin", "Deleted Messages", "Deleted Items"),
    "archive": ("Archive", "Archives", "[Gmail]/All Mail", "[Google Mail]/All Mail", "All Mail"),
    "junk": ("Junk", "Spam", "[Gmail]/Spam", "[Google Mail]/Spam"),
    "sent": ("Sent", "[Gmail]/Sent Mail", "[Google Mail]/Sent Mail", "Sent Mail", "Sent Items", "INBOX.Sent"),
    "drafts": ("Drafts", "[Gmail]/Drafts", "[Google Mail]/Drafts", "Draft", "INBOX.Drafts"),
    "starred": ("Starred", "[Gmail]/Starred", "[Google Mail]/Starred", "Flagged"),
}
