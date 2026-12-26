"""Existing sensitive-path policy shared by tools and evidence observation.

This is a deny predicate, not an authorization grant or a workspace scope.
"""
import re

_SENSITIVE_BASENAMES: set[str] = {
    ".ssh", ".gnupg", ".gitconfig",
    ".bashrc", ".bash_profile", ".bash_logout",
    ".zshrc", ".zprofile", ".zshenv",
    ".profile", ".tcshrc", ".cshrc", ".env", ".netrc",
    ".app_key", "local_access_key", ".initial_admin_password", "mcp_oauth",
    # Cloud, cluster and package-manager credentials. A directory name here
    # denies the whole subtree wherever it appears in the path.
    ".aws", ".azure", ".kube",
    ".npmrc", ".pypirc", ".git-credentials",
}
_SENSITIVE_FILE_PATTERNS: tuple[str, ...] = (
    "authorized_keys", "id_rsa", "id_dsa", "id_ed25519", "id_ecdsa",
    "id_ed25519_sk", "id_ecdsa_sk",
    "known_hosts", "auth.json", "sessions.json", "vault.json",
    "embedding_endpoint.json", "cookbook_state.json", "integrations.json",
    "app.db", "app.db-wal", "app.db-shm", "app.db-journal",
    "odysseus.db", "odysseus.db-wal", "odysseus.db-shm", "odysseus.db-journal",
    "settings.json",
)
# Credential files whose name alone is too generic to deny (config.json,
# hosts.yml, credentials), so they are matched as a contiguous run of path
# components. A run that names a directory denies its whole subtree.
_SENSITIVE_PATH_SEQUENCES: tuple[tuple[str, ...], ...] = (
    (".docker", "config.json"),
    (".config", "gcloud"),
    (".config", "gh", "hosts.yml"),
    (".config", "gh", "hosts.yaml"),
    (".config", "git", "credentials"),
)
# Private keys, certificate bundles and password databases. Applied to the
# final path component only, on every path the agent's file tools resolve
# (reads, writes, directory walks, inside workspaces and the data dir alike):
# the predicate is a single deny shared by all of them, and a key file a
# project carries (test fixture, deploy key) is exactly what an injected
# prompt would try to exfiltrate. Public keys (*.pub, *.crt) stay readable.
_SENSITIVE_EXTENSIONS: tuple[str, ...] = (".pem", ".key", ".p12", ".pfx", ".kdbx")
_SAFE_ENV_TEMPLATES_CF = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
})
_SENSITIVE_BASENAMES_CF = frozenset(b.casefold() for b in _SENSITIVE_BASENAMES)
_SENSITIVE_FILE_PATTERNS_CF = frozenset(p.casefold() for p in _SENSITIVE_FILE_PATTERNS)
_SENSITIVE_PATH_SEQUENCES_CF = tuple(
    tuple(part.casefold() for part in seq) for seq in _SENSITIVE_PATH_SEQUENCES
)
_SENSITIVE_EXTENSIONS_CF = tuple(ext.casefold() for ext in _SENSITIVE_EXTENSIONS)


def _contains_sequence(parts: list[str], seq: tuple[str, ...]) -> bool:
    width = len(seq)
    return any(tuple(parts[i:i + width]) == seq for i in range(len(parts) - width + 1))


def _is_sensitive_path(resolved: str) -> bool:
    # Split on both POSIX '/' and Windows '\' regardless of host OS so foreign
    # separators cannot smuggle sensitive components past the deny policy.
    # Strip trailing dots/spaces per segment for Windows filename normalization,
    # and case-fold even on POSIX (default macOS volumes are case-insensitive).
    raw_parts = re.split(r"[/\\]+", str(resolved or ""))
    parts = [p.rstrip(". ").casefold() for p in raw_parts if p]
    if not parts:
        return False
    filename = parts[-1]
    if any(part in _SENSITIVE_BASENAMES_CF for part in parts):
        return True
    if filename in _SENSITIVE_FILE_PATTERNS_CF:
        return True
    if filename.startswith(".env.") and filename not in _SAFE_ENV_TEMPLATES_CF:
        return True
    if filename.endswith(_SENSITIVE_EXTENSIONS_CF):
        return True
    if any(_contains_sequence(parts, seq) for seq in _SENSITIVE_PATH_SEQUENCES_CF):
        return True
    return False
