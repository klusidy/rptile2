# rptile2 board service

FastAPI app that runs on the RedPitaya board itself: register access
(generic + named, regmap-JSON-driven), per-module convenience endpoints
(`modules/`, one file per module with real higher-level API logic - see
"Layout on the board" below), and a Vue 3 + Quasar GUI (`../frontend/`,
built and staged into `static/`) are all implemented; see
[`../AGENTS.md`](../AGENTS.md) (section 7) for the full design.

Deployed and managed entirely by `../installer/installer.py` - not meant to
be set up by hand. See that directory for how install/status/mode work, and
[`../AGENTS.md`](../AGENTS.md) (section 9) for the installer's structure
(Mode / Service / Bitstream / Startup). Everything below has been verified
against a real board, not just written and assumed to work.

## Layout on the board (as deployed by the installer)

- `/opt/rptile2/board-service/` - `main.py` (app assembly - generic
  regmap-driven endpoints + includes each module's router), `state.py`
  (shared `RegmapIndex`/`RegisterAccess`/404-503-helpers), `requirements.txt`,
  `regmap.py`, `uio_access.py`, `modules/*.py` (one file per module with
  real convenience-API logic - `asg.py`/`io.py`/`housekeeping.py` today;
  adding a module means adding one file here and listing it, with its
  `api`, in the build's manifest), and `build/` - the build the board is
  running: `manifest.json` (modules, register windows, router blocks of the
  tiles; `build_manifest.py` reads it) and `regmap/*.json`
  (every module's address/register layout). `build/` comes from the build
  package the installer uploads together with the bitstream, so it always
  matches the bitstream that is loaded; the copy in a development checkout
  is the development build (`package_build.py --dev`, see the VS Code task
  "Sync development build from FPGA repo"). `RPTILE2_BUILD_DIR` points the
  service at another build folder.
- `/opt/rptile2/board-service/static/` - the built frontend SPA (optional:
  only pushed if `../frontend/build_and_stage.ps1` was run locally first,
  same "independent step" spirit as bitstream upload). `main.py` serves it
  at `/`, alongside every `/api/...` route on the same origin.
- `/opt/rptile2/wheels/` - `fastapi`/`uvicorn` and their dependencies,
  downloaded as `.whl` files **on the PC** (targeting the board's actual
  architecture/Python version) and pushed over SFTP, then installed
  offline. Boards are frequently deployed on an isolated board<->lab-PC-only
  LAN with no WAN access - the install does not assume the board itself can
  reach PyPI, only that the PC running the installer can.
- `/opt/rptile2/venv/` - a dedicated Python virtual environment. Deliberately
  *not* installed into system Python: Ubuntu 24.04 (the board's current OS)
  enforces PEP 668 ("externally-managed-environment") and refuses plain
  `pip install` outside a venv or `--break-system-packages`. A venv is the
  clean way around that, not a workaround.
- `/etc/systemd/system/rptile2-boardservice.service` - the main service unit.
- `/etc/systemd/system/rptile2-bitstream-autoload.service` - optional
  boot-time bitstream loader, see "Bitstream loading" below. Pushed
  alongside the main unit but only *enabled* if the installer's "Autoload
  rptile2 bitstream at boot" checkbox is on.
- `/opt/rptile2/fpga.bin` / `/opt/rptile2/fpga.dtbo` - whichever build was
  last uploaded via the installer's "Bitstream" section (fixed path -
  `overlay.sh`'s own "custom path" mode derives this from the name
  `rptile2`, not from anything the installer chooses).
- `/opt/rptile2/fpga_uploaded.timestamp` / `/opt/rptile2/fpga_loaded.timestamp` -
  the installer's own bookkeeping for which timestamped build is on the
  filesystem vs. which one it last told the FPGA to load (there's no way to
  read either of those back from the board directly - `overlay.sh`/
  `fpgautil` don't expose "which named bitstream is configured" in any
  queryable form, only whether the fpga_manager reports "operating" at all).

## The "standard operation" / "rptile2 mode" switch

The installer's top-level **Mode** switch is a master orchestration, not a
single toggle - the two directions do genuinely different things:

- **Standard operation**: stop `rptile2-boardservice.service` if running,
  start `redpitaya_nginx.service` (the vendor's own web UI) if not, disable
  `rptile2-boardservice.service` + enable `redpitaya_nginx.service` for next
  boot, and force-disable the bitstream autoload unit regardless of its
  prior state. Deliberately does **not** touch the bitstream - the vendor's
  own web UI handles that once it's running again.
- **rptile2 mode**: install the board service if not yet installed, start it
  if not running, stop `redpitaya_nginx.service` if running, upload the
  latest local build if nothing's been uploaded yet, reload the bitstream if
  what's loaded doesn't match what's uploaded, enable
  `rptile2-boardservice.service` + disable `redpitaya_nginx.service` for
  next boot, and set the autoload unit to match whatever the checkbox says.

`redpitaya_nginx` gets disabled (not just stopped) in rptile2 mode: leaving
it merely stopped would still be enabled, meaning a reboot would bring it
right back. The reason it needs to go down at all: the vendor's web UI
drives its own FPGA-bitstream switching whenever the user picks a different
app in the browser - if it's left running during rptile2 mode, nothing
stops it from loading a different bitstream over whatever rptile2 owns.

Nothing else about the vendor stack is touched - "standard operation" is a
full, faithful undo.

Below Mode, the installer also exposes each of these as independent,
narrower controls (install, start/stop, upload, reload, startup-enable,
autoload) for manual/advanced use without going through the whole
orchestrated sequence.

Port `8000` (uvicorn's default) is deliberately distinct from ports already
known to be in use by the vendor stack (nginx 80/443, SCPI 5000, streaming
manager 18900-18903).

## Bitstream loading

`redpitaya_startup.service` (enabled by default, vendor-owned, not touched
by us) loads `v0.94` unconditionally at every boot. Rather than disabling
it or editing it, `rptile2-bitstream-autoload.service` (this directory) is
a separate, dedicated systemd oneshot unit, ordered via `After=` to run
*after* it and `Before=rptile2-boardservice.service` to run before our own
service starts - so ours wins by being applied last, without touching any
vendor-owned file. It's optional (the installer's checkbox), off by
default, and toggled purely via `systemctl enable`/`disable` - fully
reversible, no shared state.

`overlay.sh` (not `fpgautil` directly) is what both the installer's manual
"Reload from board" button and this autoload unit actually call - see
[`../AGENTS.md`](../AGENTS.md) (sections 7.5 and 9) for
why (`fpgautil` alone has no cleanup step and fails with "Overlay already
exists in the live tree" if the vendor's own boot-time overlay is still
live in the same configfs region).
