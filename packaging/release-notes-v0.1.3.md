# Linux Data Recovery Professional 0.1.3 — Deep Scan responsiveness fix

Fixes the window stopping responding during Deep Scan with many
results (seen on a real 279 GiB Linux Mint partition: 13,680 files
found at 1.56%, "not responding" dialog).

- Results tables (Deep Scan + Recovery Results) are now virtualised:
  only visible rows are rendered, no per-row widgets. Tested with a
  synthetic 100,000-result flood; every GUI drain tick stays bounded.
- Pause no longer blocks the window while the scanner stops.
- Progress updates are coalesced and never queue behind file events.
- Session database writes are bulk inserts in larger batches.

Install the .deb over 0.1.2 and re-run Deep Scan from the start
(checkpoint resume across versions is not offered in the UI).
Recover to a different device than the source partition.

Honest limits: verified in the VM with synthetic images and a
100k-result simulation; the real-partition confirmation is the
Mint PC re-scan. Whole app still runs under pkexec (per-operation
privilege separation is future work). AppImage/portable need the
external tools on the host.
