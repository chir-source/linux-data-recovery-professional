"""Recovery reports.

A report is written next to recovered files (and a copy is kept in the
session record). It states plainly what was recovered, what failed and
why, and what the source was — it never claims success for files whose
bytes were not verified. Every file line carries the exact destination
path and the verified byte count (v0.1.5), so the report itself tells
the user where each file actually is. The report files are fsynced,
stat-verified and handed to the invoking user; a report that cannot
be verified raises instead of being silently claimed.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .ownership import chown_recovered
from .sessions import FoundFile, Session
from .verified_write import fsync_stream


def build_report_data(
    session: Session, files: list[FoundFile], destination: str
) -> dict:
    recovered = [f for f in files if f.status == "successfully recovered"]
    failed = [f for f in files if f.status == "failed"]
    partial = [f for f in files if f.status == "partially recoverable"]
    skipped = [f for f in files if f.status == "skipped (size filter)"]
    return {
        "application": "Linux Data Recovery Professional",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "session_id": session.id,
        "session_name": session.name,
        "source": session.source_path,
        "scan_type": session.scan_type,
        "destination": str(Path(destination).expanduser().absolute()),
        "summary": {
            "total_selected": len(files),
            "successfully_recovered": len(recovered),
            "partially_recoverable": len(partial),
            "failed": len(failed),
            "skipped_size_filter": len(skipped),
        },
        "files": [
            {
                "path": f.path,
                "name": f.name,
                "size": f.size,
                "inode": f.inode,
                "deleted": f.deleted,
                "status": f.status,
                "sha256": f.sha256,
                "recovered_path": f.recovered_path,
                "verified_bytes": f.verified_bytes,
                "notes": f.notes,
            }
            for f in files
        ],
    }


def _render_text(data: dict) -> str:
    lines = [
        "Linux Data Recovery Professional — Recovery Report",
        f"Generated: {data['generated_at']}",
        f"Session: #{data['session_id']} {data['session_name']} ({data['scan_type']} scan)",
        f"Source: {data['source']}",
        f"Destination folder (exact): {data['destination']}",
        "",
        "Summary:",
        f"  Selected: {data['summary']['total_selected']}",
        f"  Successfully recovered (verified on disk): "
        f"{data['summary']['successfully_recovered']}",
        f"  Partially recoverable (verified partial bytes): "
        f"{data['summary']['partially_recoverable']}",
        f"  Failed: {data['summary']['failed']}",
        f"  Skipped by size filter (not written): "
        f"{data['summary']['skipped_size_filter']}",
        "",
        "Files (exact destination path and verified bytes for each):",
    ]
    for f in data["files"]:
        lines.append(
            f"  [{f['status']}] {f['path']} "
            f"({f['size'] if f['size'] is not None else '?'} bytes expected"
            + (f", sha256 {f['sha256']}" if f.get("sha256") else "")
            + ")"
        )
        if f.get("recovered_path"):
            verified = f.get("verified_bytes")
            lines.append(
                f"      recovered to: {f['recovered_path']}"
                + (f"  (verified {verified} bytes on disk)"
                   if verified is not None
                   else "  (NOT VERIFIED — do not rely on this file)")
            )
        else:
            lines.append("      recovered to: — (no file was written)")
        if f.get("notes"):
            lines.append(f"      note: {f['notes']}")
    lines.append("")
    lines.append(
        "Note: 'successfully recovered' means the file was closed, "
        "fsynced, then checked on disk at the exact path above: it "
        "exists, is a regular file, and its size matches the expected "
        "size. 'Partially recoverable' means the verified bytes above "
        "are on disk but are fewer than expected. Files marked "
        "'failed' or 'skipped (size filter)' were not recovered."
    )
    return "\n".join(lines) + "\n"


def _write_verified(path: Path, text: str) -> None:
    data = text.encode("utf-8")
    with open(path, "wb") as out:
        out.write(data)
        fsync_stream(out)
    info = os.lstat(path)
    if not path.is_file() or info.st_size != len(data):
        raise OSError(
            f"Report verification failed: {path} is {info.st_size} bytes "
            f"on disk, expected {len(data)}.")


def write_recovery_report(
    session: Session, files: list[FoundFile], destination: str
) -> list[Path]:
    """Write recovery-report.txt/.json into ``destination``, verified.

    Raises OSError if either report cannot be written and verified
    on disk — callers must show that as an error, never claim a
    report was written when it was not.
    """
    dest = Path(destination).expanduser().absolute()
    dest.mkdir(parents=True, exist_ok=True)
    data = build_report_data(session, files, str(dest))
    txt_path = dest / "recovery-report.txt"
    json_path = dest / "recovery-report.json"
    _write_verified(txt_path, _render_text(data))
    _write_verified(json_path, json.dumps(data, indent=2))
    for path in (txt_path, json_path):
        chown_recovered(path, dest)
    return [txt_path, json_path]
