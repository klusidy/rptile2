# rptile2 installer

Tkinter GUI (`installer.py`) that deploys `../board-service` onto a
RedPitaya board over SSH and toggles it on/off. First version - kept
deliberately minimal (no confirmation dialogs, no packaging into a
standalone executable yet).
Every mechanism described below has been run against a real board, not just
written and assumed to work.

## Setup

```
pip install -r requirements.txt
python installer.py
```

`paramiko` is the only third-party dependency; `tkinter` is stdlib. Needs
the machine running the installer to have internet access (see "Install",
below) - the board itself does not need any.

## What it does

- **Connect**: opens an SSH/SFTP session (default credentials `root`/`root`,
  matching the stock board image) and detects the board's current state -
  whether `rptile2-boardservice.service` is installed and, if so, whether
  it's enabled - plus the vendor `redpitaya_nginx.service`'s actual current
  state, shown side by side so any drift from manual changes outside this
  tool is visible rather than silently assumed.
- **Install / update board service**: copies `board-service/main.py` and
  `requirements.txt` to `/opt/rptile2/board-service/`, creates a dedicated
  Python venv at `/opt/rptile2/venv/`, copies the systemd unit, and runs
  `systemctl daemon-reload`. Leaves the service disabled - installing does
  not switch the board into rptile2 mode by itself.

  Dependency install is **offline on the board's side**: rather than
  running `pip install` on the board (which would need the board itself to
  reach PyPI - not a safe assumption, boards are often deployed on an
  isolated board<->lab-PC-only LAN), the installer runs `pip download` here
  on the PC, targeting the board's actual architecture and Python version
  (queried live over SSH, not hardcoded), pushes the resulting wheels over
  SFTP, and installs them on the board with `pip install --no-index
  --find-links=...`. Verified end-to-end against a real board, including
  the one genuinely platform-specific dependency in this chain
  (`pydantic-core`'s compiled `armv7l` wheel).
- **Mode box** (top right): the radio buttons show the board's mode and
  switch it - Standard operation or rptile2 mode - after a confirmation
  prompt (declining puts the radio back). Switching to standard stops the
  board service and starts the vendor web UI; switching to rptile2 does
  whatever is not in place yet - install, stop the vendor web UI, upload
  and load the chosen build, start the board service, set the startup
  mode. In rptile2 mode the drop-down chooses the build and the button runs
  it; its text says which case it is: **Start** (service not running or
  nothing of ours loaded), **Load** (another build than the loaded one is
  selected), **Reload** (the loaded build again: forces a bitstream reload,
  which also restarts the board service). In standard mode the button is
  disabled. Every run finishes by asking the board service `GET /api/build`
  until it reports the selected build (id, version, package timestamp), and
  fails with what the board does serve if that does not happen within a
  minute - so after the wait a browser refresh (F5; the GUI reads the build
  once per page load) shows the chosen version. The line under the button
  shows the loaded build, the service state and the FPGA state.
  **Diagnostics** folds out the individual controls (Service, Bitstream,
  DMA, Daemon, Startup) in two columns.
- **Board clock**: the board has no battery-backed clock and comes up hours off. Install and Update set it from this PC
  (UTC, only when it is more than two minutes off); the log notes when it is off.
- **Capture daemon** (Diagnostics): the scope's DMA buffer program
  (`../capture-daemon/src/main.cpp`, run by the board service once per
  capture) is built **on the board** with its own `g++`. The installer
  shows whether the binary is up to date - "version" is the sha256 of the
  source (line endings normalised), recorded next to the binary as
  `capture_daemon.built_from` after every build - and has two buttons:
  **Upload source** (copies `main.cpp`, checks the copy by hash) and
  **Build on board** (compiles to a temporary name, then moves it into
  place; the previous binary stays as `capture_daemon.prev`; a failed
  compile leaves the working binary alone). **Install**, **Update** and the
  rptile2 mode switch do both automatically whenever the binary was not
  built from this checkout's source; a failure there is logged as a
  warning and does not abort the update. A binary without a build record
  (built by hand) counts as out of date.
- **Standard operation / rptile2 mode toggle**: two radio buttons that
  toggle `rptile2-boardservice.service` and `redpitaya_nginx.service`
  (the vendor's web UI) in opposite directions - see
  `../board-service/README.md` for exactly why nginx needs to go down too
  (it drives its own FPGA-bitstream switching) and why "standard operation"
  is a full, faithful undo rather than just stopping our own service.

The toggle reflects whatever state is auto-detected on connect, and updates
again after every install/toggle action - it isn't just an untethered
switch, it always mirrors the board's actual systemd state.
