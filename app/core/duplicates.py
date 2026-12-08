"""Duplicate detection (Phase 8).

Find identical files inside a folder (typically a recovery
destination): files with the same size and the same SHA-256 are
duplicates. Hashing is chunked so a large file never loads into RAM.
Symlinks are skipped (they are not data). Unreadable files are counted
and skipped, never fatal.

This is a post-recovery tool: it works on files that exist on disk,
not on found-but-not-yet-recovered files (those have no hash yet).
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from .logging_config import get_logger

log = get_logger(__name__)

CHUNK_SIZE = 1024 * 1024  # 1 MiB


@dataclass
class DuplicateGroup:
    size: int
    sha256: str
    paths: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.paths)

    @property
    def wasted_bytes(self) -> int:
        """Bytes that could be freed by keeping one copy."""
        return self.size * (len(self.paths) - 1)


@dataclass
class DuplicateResult:
    groups: list[DuplicateGroup]
    files_scanned: int
    unreadable: int


def _hash_file(path: Path) -> str | None:
    hasher = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
    except OSError:
        return None
    return hasher.hexdigest()


def find_duplicates(root: str, recursive: bool = True) -> DuplicateResult:
    """Find groups of identical files under ``root``."""
    root_path = Path(root)
    if not root_path.is_dir():
        raise ValueError(f"Not a directory: {root}")
    by_size: dict[int, list[Path]] = {}
    scanned = 0
    unreadable = 0
    if recursive:
        walker = os.walk(root_path)
    else:
        walker = [(str(root_path), [], [p.name for p in root_path.iterdir() if p.is_file()])]
    for dirpath, _dirnames, filenames in walker:
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            try:
                size = path.stat().st_size
            except OSError:
                unreadable += 1
                continue
            scanned += 1
            by_size.setdefault(size, []).append(path)
    groups: list[DuplicateGroup] = []
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        by_hash: dict[str, list[str]] = {}
        for path in paths:
            digest = _hash_file(path)
            if digest is None:
                unreadable += 1
                continue
            by_hash.setdefault(digest, []).append(str(path))
        for digest, dup_paths in by_hash.items():
            if len(dup_paths) >= 2:
                groups.append(DuplicateGroup(size=size, sha256=digest, paths=sorted(dup_paths)))
    groups.sort(key=lambda g: g.wasted_bytes, reverse=True)
    log.info("Duplicate scan of %s: %d files, %d duplicate groups",
             root, scanned, len(groups))
    return DuplicateResult(groups, scanned, unreadable)
