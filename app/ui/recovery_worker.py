"""Background recovery worker with progress and cancel.

Recovery must never run on the GUI thread: Deep Scan recovery used
to copy every selected file synchronously in the button handler, so
the window froze for the whole copy (the second half of the v0.1.3
"app frozen" report). This worker runs the copy on its own thread,
reports throttled progress, and honours Cancel between files (and
between chunks for carved/icat copies).

v0.1.5: the worker is also the final verification gate. The size
filter is applied to the selection here (whatever the page showed),
every claimed success/partial is re-verified against the exact file
on disk (a success without a file is downgraded to failed), and the
exact recovered file plus its parent folders up to the destination
are handed to the invoking user — no guessed candidate paths.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ..core.filters import SizeFilter, partition_by_size
from ..core.ownership import chown_recovered, chown_to_invoking
from ..core.quickscan import QuickScanError, recover_files
from ..core.sessions import FoundFile
from ..core.verified_write import reverify_result

# Emit at most ~10 progress updates a second; a 100k-file recovery
# must not flood the GUI thread with signals.
PROGRESS_INTERVAL_SECONDS = 0.1


class RecoverWorker(QThread):
    progress = Signal(int, int, str)   # done, total, current name
    done = Signal(list)
    failed = Signal(str)

    def __init__(self, source: str, files: list[FoundFile], dest: str,
                 recover_fn=None, size_filter: SizeFilter | None = None):
        super().__init__()
        self.source = source
        self.files = files
        self.dest = str(Path(dest).expanduser().absolute())
        self.size_filter = size_filter
        self._recover_fn = recover_fn or recover_files
        self.cancel_event = threading.Event()
        self._last_emit = 0.0

    def cancel(self) -> None:
        self.cancel_event.set()

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def _report(self, done: int, total: int, name: str) -> None:
        now = time.monotonic()
        if done >= total or now - self._last_emit >= PROGRESS_INTERVAL_SECONDS:
            self._last_emit = now
            self.progress.emit(done, total, name)

    def run(self) -> None:
        try:
            Path(self.dest).mkdir(parents=True, exist_ok=True)
            chown_to_invoking(self.dest)
            # Ignore-by-size is enforced here, at write time, even if
            # the selection was made before the filter changed.
            kept, skipped = partition_by_size(self.files, self.size_filter)
            results = self._recover_fn(
                self.source, kept, self.dest,
                progress=self._report, cancel_event=self.cancel_event)
            for found in results:
                # Final gate: success must mean a verified file at an
                # exact path on disk, right now.
                reverify_result(found)
                if found.recovered_path:
                    # Exact file + parent folders up to the destination
                    # belong to the invoking user, not root.
                    chown_recovered(found.recovered_path, self.dest)
            self.done.emit(results + skipped)
        except (QuickScanError, ValueError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 — surface, never hang
            self.failed.emit(str(exc))
