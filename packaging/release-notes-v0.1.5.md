# Linux Data Recovery Professional 0.1.5 — verified recovery + ignore by size

Fixes recovery reporting success when no file was in the destination
folder (seen on a real Linux Mint PC with v0.1.4: nothing in
`~/RecoveredFiles` or `/root`), and adds ignoring files by size.

## Verified recovery — success now means a file on disk

- Every recovery path (carved Deep Scan, Quick Scan/icat, FAT,
  exFAT, ext4, Recovery Results) records the **exact destination
  path**, fsyncs the file, then verifies on disk after close: the
  file exists, is a regular file, and its size matches the written
  and expected bytes.
- Missing, size-mismatched, or zero-byte results are a **loud
  failure, never a success** (a genuinely empty original file is
  the only zero-byte success). The recovery worker re-verifies
  every result as a final gate, so a success without a file is
  impossible.
- The exact recovered file and its parent folders up to the
  destination are handed to your user (v0.1.4 guessed paths, so
  nested files could stay owned by root).
- The completion dialog shows the **exact destination folder**,
  each recovered file's exact path and verified byte count, skipped
  count, and an **Open folder** button. Failures are shown as an
  error with the exact path checked.
- `recovery-report.txt` / `recovery-report.json` carry the same
  exact paths, verified bytes, skipped count and notes, and are
  themselves written, fsynced and verified. Recovery Results now
  writes a report too, and uses carved recovery for Deep Scan
  sessions.

## New: ignore files by size

- Quick Scan, Deep Scan and Recovery Results share an **Ignore by
  size** filter: presets (ignore under 10 KB / 100 KB / 1 MB /
  10 MB, ignore over 10 MB / 100 MB / 1 GB, keep only
  100 KB–10 MB) or a custom minimum/maximum in KB/MB.
- The choice is remembered between runs. Outside-range files are
  counted as **skipped** in scan results and are **never written**
  during recovery (enforced again at write time).
- Honest limit: a Deep Scan still reads the whole source — a carved
  file's size is only known once found — so the filter ignores
  results; it cannot skip parts of the disk. Files with unknown
  size are skipped while a filter is active, and counted.

Install the .deb over 0.1.4. Recover to a different device than the
source partition (the default home folder is checked against this),
then use **Open folder** in the completion dialog — the recovered
files are at the exact paths listed there and in
`recovery-report.txt`.

Honest limits: verified in the VM (26 new regression tests plus the
full suite on test images; a recovery function that claims success
without writing a file is downgraded to failed). The real Mint
confirmation is recovering after a Deep Scan and opening the exact
folder shown. Whole app still runs under pkexec. AppImage/portable
need external tools on the host.
