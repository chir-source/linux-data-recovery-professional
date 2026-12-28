# Linux Data Recovery Professional 0.1.4 — recovery destination freeze fix

Fixes the app freezing when choosing a recovery destination (seen on
a real Linux Mint PC after a Deep Scan).

- Root cause: the app runs as root under pkexec, and Qt's native
  file dialog talks to the invoking user's xdg-desktop portal/D-Bus
  session, which root cannot reach — the dialog never appeared and
  the window stopped responding. All file dialogs now use Qt's
  built-in non-native dialog (no portal, no D-Bus).
- "Recover selected…" first offers a one-click default folder,
  `~/RecoveredFiles` in your home directory, or "Choose another…".
- Deep Scan recovery previously copied files on the GUI thread.
  Recovery now runs in the background with progress and a Cancel
  button on Deep Scan, Quick Scan and Recovery Results.
- Recovered files and reports are owned by your user, not root.

Install the .deb over 0.1.3. Recover to a different device than the
source partition (the default home folder is checked against this).

Honest limits: verified in the VM (dialog options, worker
progress/cancel, carved-copy cancel); the real Mint confirmation is
choosing a destination and recovering after a Deep Scan. Whole app
still runs under pkexec. AppImage/portable need external tools on
the host.
