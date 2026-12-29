"""Invoking-user helpers for runs under pkexec/sudo.

The whole app currently runs as root so it can read partitions. Two
things must still belong to the human who launched it: the default
recovery folder (their home, not /root) and the recovered files
(otherwise the user cannot open/delete their own recovered data
without sudo).
"""

from __future__ import annotations

import os
import pwd
from pathlib import Path


def invoking_user(environ: dict | None = None) -> tuple[int, int, Path] | None:
    """(uid, gid, home) of the user who launched us via pkexec/sudo."""
    env = os.environ if environ is None else environ
    uid_text = env.get("PKEXEC_UID") or env.get("SUDO_UID")
    if not uid_text:
        return None
    try:
        entry = pwd.getpwuid(int(uid_text))
    except (ValueError, KeyError):
        return None
    if entry.pw_uid == 0:
        return None
    return entry.pw_uid, entry.pw_gid, Path(entry.pw_dir)


def default_recovery_dir(environ: dict | None = None) -> Path:
    """Pre-chosen recovery destination in the invoking user's home."""
    user = invoking_user(environ)
    home = user[2] if user else Path.home()
    return home / "RecoveredFiles"


def chown_to_invoking(path: str | Path, environ: dict | None = None) -> None:
    """Best-effort chown of a recovered file/folder to the invoking
    user. Never raises: ownership is a convenience, recovery is not
    failed because of it."""
    user = invoking_user(environ)
    if user is None or os.geteuid() != 0:
        return
    try:
        os.chown(path, user[0], user[1])
    except OSError:
        pass


def chown_recovered(path: str | Path, dest_root: str | Path,
                    environ: dict | None = None) -> None:
    """Chown an exact recovered file and its parent folders.

    Walks from ``path`` up to and including ``dest_root`` (never
    above it, so the user's home itself is untouched), handing each
    to the invoking user. v0.1.4 guessed candidate paths from the
    file name instead of using the exact written path, so nested
    recovered files could stay owned by root.
    """
    root = Path(dest_root).absolute()
    current = Path(path).absolute()
    while True:
        chown_to_invoking(current, environ)
        if current == root or root not in current.parents:
            break
        current = current.parent
