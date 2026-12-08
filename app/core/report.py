"""Recovery reports.

A report is written next to recovered files (and a copy is kept in the
session record). It states plainly what was recovered, what failed and
why, and what the source was — it never claims success for files whose
bytes were not verified.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .sessions import FoundFile, Session


def build_report_data(
    session: Session, files: list[FoundFile], destination: str
) -> dict:
    recovered = [f for f in files if f.status == "successfully recovered"]
    failed = [f for f in files if f.status == "failed"]
    partial = [f for f in files if f.status == "partially recoverable"]
    return {
        "application": "Linux Data Recovery Professional",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "session_id": session.id,
        "session_name": session.name,
        "source": session.source_path,
        "scan_type": session.scan_type,
        "destination": destination,
        "summary": {
            "total_selected": len(files),
            "successfully_recovered": len(recovered),
            "partially_recoverable": len(partial),
            "failed": len(failed),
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
        f"Destination: {data['destination']}",
        "",
        "Summary:",
        f"  Selected: {data['summary']['total_selected']}",
        f"  Successfully recovered: {data['summary']['successfully_recovered']}",
        f"  Partially recoverable: {data['summary']['partially_recoverable']}",
        f"  Failed: {data['summary']['failed']}",
        "",
        "Files:",
    ]
    for f in data["files"]:
        lines.append(
            f"  [{f['status']}] {f['path']} "
            f"({f['size'] if f['size'] is not None else '?'} bytes"
            + (f", sha256 {f['sha256']}" if f.get("sha256") else "")
            + ")"
        )
    lines.append("")
    lines.append(
        "Note: 'successfully recovered' means the recovered bytes were read "
        "back and their size verified. Files marked 'failed' or 'partially "
        "recoverable' were not fully recovered."
    )
    return "\n".join(lines) + "\n"


def write_recovery_report(
    session: Session, files: list[FoundFile], destination: str
) -> list[Path]:
    """Write recovery-report.txt and recovery-report.json into ``destination``."""
    dest = Path(destination)
    dest.mkdir(parents=True, exist_ok=True)
    data = build_report_data(session, files, destination)
    txt_path = dest / "recovery-report.txt"
    json_path = dest / "recovery-report.json"
    txt_path.write_text(_render_text(data), encoding="utf-8")
    json_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return [txt_path, json_path]
