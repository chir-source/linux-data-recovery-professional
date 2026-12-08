"""Filter, search and sort found files (Phase 7).

Filters are pure functions over ``FoundFile`` lists so the UI and the
tests share exactly the same behaviour. A file matches only when it
passes every active filter. Files with no recorded size or date are
never silently dropped by a filter that does not apply to them — but
a size or date filter *does* hide files that have no size/date to
compare, and the counts say so (see ``FilterResult``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .sessions import FoundFile

# Extension groups shown in the filter UI.
TYPE_GROUPS: dict[str, set[str]] = {
    "Images": {"jpg", "jpeg", "png", "gif", "bmp", "tiff", "tif", "cr2", "webp"},
    "Documents": {"pdf", "doc", "docx", "odt", "rtf", "xls", "xlsx", "ppt", "pptx", "txt", "md"},
    "Audio": {"mp3", "wav", "flac", "ogg", "m4a"},
    "Video": {"mp4", "mov", "avi", "mkv", "webm"},
    "Archives": {"zip", "rar", "7z", "tar", "gz"},
    "Text": {"txt", "md", "csv", "log", "json", "xml", "html"},
}

ALL_STATUSES = [
    "metadata found", "signature found", "partially recoverable",
    "successfully recovered", "failed",
]


def file_extension(found: FoundFile) -> str:
    """Lowercase extension without the dot, or '' when there is none."""
    if "." not in found.name:
        return ""
    return found.name.rsplit(".", 1)[-1].lower()


def file_type_group(found: FoundFile) -> str:
    """The first TYPE_GROUPS group containing the file's extension."""
    ext = file_extension(found)
    for group, exts in TYPE_GROUPS.items():
        if ext in exts:
            return group
    return "Other"


@dataclass
class FileFilter:
    type_group: str | None = None  # one of TYPE_GROUPS keys, or "Other"
    extension: str | None = None  # exact extension, e.g. "jpg"
    name_contains: str | None = None  # case-insensitive substring
    min_size: int | None = None  # bytes
    max_size: int | None = None  # bytes
    date_from: int | None = None  # Unix timestamp (inclusive)
    date_to: int | None = None  # Unix timestamp (inclusive)
    statuses: set[str] = field(default_factory=set)
    deleted_only: bool | None = None  # True: deleted only; False: live only

    def is_active(self) -> bool:
        return any([
            self.type_group, self.extension, self.name_contains,
            self.min_size is not None, self.max_size is not None,
            self.date_from is not None, self.date_to is not None,
            bool(self.statuses), self.deleted_only is not None,
        ])


@dataclass
class FilterResult:
    files: list[FoundFile]
    total: int
    hidden_no_size: int = 0  # hidden by a size filter for lack of a size
    hidden_no_date: int = 0  # hidden by a date filter for lack of a date


def apply_filter(files: list[FoundFile], filt: FileFilter) -> FilterResult:
    """Return the files matching ``filt``, plus honest hidden counts."""
    matched: list[FoundFile] = []
    hidden_no_size = 0
    hidden_no_date = 0
    needle = filt.name_contains.lower() if filt.name_contains else None
    for f in files:
        if filt.type_group and file_type_group(f) != filt.type_group:
            continue
        if filt.extension and file_extension(f) != filt.extension.lower():
            continue
        if needle and needle not in f.name.lower() and needle not in f.path.lower():
            continue
        if filt.min_size is not None or filt.max_size is not None:
            if f.size is None:
                hidden_no_size += 1
                continue
            if filt.min_size is not None and f.size < filt.min_size:
                continue
            if filt.max_size is not None and f.size > filt.max_size:
                continue
        if filt.date_from is not None or filt.date_to is not None:
            if f.mtime is None:
                hidden_no_date += 1
                continue
            if filt.date_from is not None and f.mtime < filt.date_from:
                continue
            if filt.date_to is not None and f.mtime > filt.date_to:
                continue
        if filt.statuses and f.status not in filt.statuses:
            continue
        if filt.deleted_only is True and not f.deleted:
            continue
        if filt.deleted_only is False and f.deleted:
            continue
        matched.append(f)
    return FilterResult(matched, len(files), hidden_no_size, hidden_no_date)


def sort_files(files: list[FoundFile], key: str = "name",
               reverse: bool = False) -> list[FoundFile]:
    """Sort by name, size, date (mtime) or status. Files without a
    size/date sort last on that key (ascending) so they are not lost."""
    if key == "size":
        return sorted(files, key=lambda f: (f.size is None, f.size or 0), reverse=reverse)
    if key == "date":
        return sorted(files, key=lambda f: (f.mtime is None, f.mtime or 0), reverse=reverse)
    if key == "status":
        return sorted(files, key=lambda f: f.status, reverse=reverse)
    return sorted(files, key=lambda f: (f.path.lower(), f.name.lower()), reverse=reverse)
