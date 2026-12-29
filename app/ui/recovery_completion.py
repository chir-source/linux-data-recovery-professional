"""Recovery completion dialog (v0.1.5).

The old completion message was counts only, so "1 recovered" with no
file in the folder left the user with nowhere to look. This dialog
always shows the exact destination folder, the exact path and
verified byte count of recovered files, how many were skipped by
the size filter, and — prominently, as an error, never as success —
any file that failed verification. An "Open folder" button opens
the exact destination.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox

from ..core.sessions import FoundFile

MAX_LISTED = 20


def completion_counts(results: list[FoundFile]) -> dict[str, int]:
    return {
        "recovered": sum(1 for f in results
                         if f.status == "successfully recovered"),
        "partial": sum(1 for f in results
                       if f.status == "partially recoverable"),
        "failed": sum(1 for f in results if f.status == "failed"),
        "skipped": sum(1 for f in results
                       if f.status == "skipped (size filter)"),
    }


def build_completion_text(results: list[FoundFile], dest: str,
                          report_paths: list[Path] | None = None,
                          cancelled: bool = False,
                          report_error: str | None = None) -> str:
    counts = completion_counts(results)
    dest_exact = str(Path(dest).expanduser().absolute())
    lines = [
        ("Recovery cancelled." if cancelled else "Recovery finished."),
        f"Destination folder (exact): {dest_exact}",
        f"{counts['recovered']} recovered and verified on disk, "
        f"{counts['partial']} partially recoverable, "
        f"{counts['failed']} failed, "
        f"{counts['skipped']} skipped by the size filter (not written).",
    ]
    verified = [f for f in results
                if f.status in ("successfully recovered",
                                "partially recoverable")]
    if verified:
        lines.append("")
        lines.append("Recovered files (exact path — verified bytes):")
        for f in verified[:MAX_LISTED]:
            lines.append(f"  {f.recovered_path} — {f.verified_bytes} bytes")
        if len(verified) > MAX_LISTED:
            lines.append(f"  …and {len(verified) - MAX_LISTED} more "
                         "(full list in recovery-report.txt).")
    failed = [f for f in results if f.status == "failed"]
    if failed:
        lines.append("")
        lines.append("FAILED — these files were NOT recovered. "
                     "Do not rely on any file at these paths:")
        for f in failed[:MAX_LISTED]:
            where = f.recovered_path or "(no destination path recorded)"
            lines.append(f"  {f.path} → {where}")
            if f.notes:
                lines.append(f"      {f.notes}")
        if len(failed) > MAX_LISTED:
            lines.append(f"  …and {len(failed) - MAX_LISTED} more "
                         "(full list in recovery-report.txt).")
    if report_error:
        lines.append("")
        lines.append(f"REPORT ERROR: the recovery report could not be "
                     f"written/verified: {report_error}")
    elif report_paths:
        lines.append("")
        lines.append("Report: " + ", ".join(str(p) for p in report_paths))
    return "\n".join(lines)


def show_recovery_completion(parent, results: list[FoundFile], dest: str,
                             report_paths: list[Path] | None = None,
                             cancelled: bool = False,
                             report_error: str | None = None) -> QMessageBox:
    """Show the completion dialog; errors are critical, never success."""
    counts = completion_counts(results)
    has_error = bool(counts["failed"] or report_error)
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Critical if has_error else QMessageBox.Information)
    box.setWindowTitle(
        "Recovery finished with errors" if has_error
        else "Recovery finished — files verified")
    box.setText(build_completion_text(results, dest, report_paths,
                                      cancelled, report_error))
    open_button = box.addButton("Open folder", QMessageBox.ActionRole)
    box.addButton(QMessageBox.Close)
    box.exec()
    if box.clickedButton() is open_button:
        QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(Path(dest).expanduser().absolute())))
    return box
