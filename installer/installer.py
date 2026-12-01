"""rptile2 installer - Tkinter GUI to deploy/toggle the board service.

Connects to a RedPitaya board over SSH (default credentials root/root,
matching the stock image), deploys ../board-service onto it, and manages
it through two layers:

  - "Mode" (top right): for ordinary, day-to-day use. The radio buttons
    switch the board between standard and rptile2 operation (each switch
    asks for confirmation first); in rptile2 mode the build drop-down and
    the button (Start / Load / Reload, named for what it will do) run a
    build: install if needed, stop the vendor web UI, upload + load the
    chosen build if it is not the loaded one, start the service, flip the
    startup config - and then wait until the board service answers
    /api/build with that build, so a browser refresh afterwards shows the
    version that was picked. In standard mode the button is disabled.
  - "Service" / "Bitstream" / "Startup": the individual, narrower controls
    Mode's orchestration is built from - each shows its own status and can
    be operated independently for manual/advanced control (e.g. reloading
    the bitstream without going through the whole Mode sequence, or
    picking an older build than "latest").

See ../board-service/README.md for exactly what changes on the board and
how to fully undo it (switch back to "standard").
"""
import datetime
import glob
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import webbrowser
from tkinter import ttk, messagebox, scrolledtext

import paramiko

SERVICE_NAME = "rptile2-boardservice.service"
# The board service's own web GUI / API (board-service/rptile2-boardservice.service). After a build is loaded the
# installer asks GET /api/build here until the service answers with that build - see wait_for_build_served.
BOARD_SERVICE_PORT = 8000
# The board's clock is set from this PC (install / update) when it is further off than this many seconds.
CLOCK_TOLERANCE_S = 120
# Width (in characters) shared by the three buttons of the Mode box.
MODE_BUTTON_WIDTH = 18
AUTOLOAD_UNIT_NAME = "rptile2-bitstream-autoload.service"
# The vendor's own web UI (redpitaya_nginx.service, confirmed by inspecting
# a live board) drives its own FPGA-bitstream switching whenever the user
# picks a different app - if it's left running during rptile2 mode, nothing
# stops someone from loading over whatever bitstream rptile2 owns.
VENDOR_WEB_SERVICE = "redpitaya_nginx.service"
# Loads the vendor's default v0.94 bitstream at every boot, unconditionally
# - nothing here disables it; the autoload unit above is instead ordered to
# run *after* it, so ours wins by being applied last (see the .service
# file's own After=/Before= comments).
STARTUP_SERVICE = "redpitaya_startup.service"

REMOTE_INSTALL_DIR = "/opt/rptile2"
REMOTE_SERVICE_DIR = f"{REMOTE_INSTALL_DIR}/board-service"
REMOTE_VENV_DIR = f"{REMOTE_INSTALL_DIR}/venv"
REMOTE_WHEELHOUSE_DIR = f"{REMOTE_INSTALL_DIR}/wheels"
REMOTE_SERVICE_UNIT_PATH = f"/etc/systemd/system/{SERVICE_NAME}"
REMOTE_AUTOLOAD_UNIT_PATH = f"/etc/systemd/system/{AUTOLOAD_UNIT_NAME}"
REMOTE_INSTALLED_MARKER = f"{REMOTE_SERVICE_DIR}/.installed_at"

# Boards are frequently deployed on an isolated board<->lab-PC-only LAN with
# no WAN access at all - so board-side "pip install" can't be relied on to
# reach PyPI. Instead, download wheels *here* on the PC (assumed to have
# internet - the common workaround for fully isolated setups is provisioning
# once from a laptop that does) targeting the board's actual architecture,
# push them over SFTP, and install offline on the board. All Zynq-7000
# RedPitaya models (Z10/Z20/Z20_250/etc.) share the same Cortex-A9/armv7l
# PS side, so this doesn't need to vary per FPGA model.
WHEEL_PLATFORM_TAGS = ["manylinux_2_17_armv7l", "manylinux2014_armv7l"]

LOCAL_BOARD_SERVICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "board-service")

# Each build (VS Code task "FPGA: Build", step all/finish -> prj/rptile2/tools/package_build.py) archives a package
# folder here, <build id>_<MMdd_HHmm>/, holding the bitstream (fpga.bin), the device-tree overlay
# (fpga.dtbo), the build's manifest.json and the regmap JSONs of its modules - never overwritten, so
# several recent builds (of the same or of different builds) can sit side by side and the installer can pick
# between them. Nothing prunes old ones automatically; delete stale packages by hand.
LOCAL_BITSTREAMS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bitstreams")
# Fixed paths overlay.sh's own "custom" mode expects - it derives these from
# $1 ("rptile2") regardless of what's literally passed as $2/$3, so the
# files must land here, not in some path of our own choosing.
REMOTE_BITSTREAM_PATH = f"{REMOTE_INSTALL_DIR}/fpga.bin"
REMOTE_DTBO_PATH = f"{REMOTE_INSTALL_DIR}/fpga.dtbo"
# The build (manifest.json + regmap/) the board service runs is a copy of the staged one, made whenever the
# bitstream is loaded (reload_bitstream, and the autoload unit at boot) - so the service never reads a
# regmap that does not belong to the bitstream actually in the FPGA, whatever was uploaded in between.
REMOTE_STAGED_BUILD_DIR = f"{REMOTE_INSTALL_DIR}/staged_build"
REMOTE_BUILD_DIR = f"{REMOTE_SERVICE_DIR}/build"
REMOTE_OVERLAY_SH = "/opt/redpitaya/sbin/overlay.sh"

# --- Scope DMA reservation (Plan.md decision #10 / rptile2/Scope module.md) ---
# `buffer@2000000_b` already exists in the stock image's device tree and is
# already honored by the kernel's own generic reserved-memory binding with
# no `mem=` bootarg needed (confirmed on real hardware - see Scope module.md's
# "On-board verification" section). Resizing it means patching this one
# `reg` line and recompiling with dtc - exactly what the vendor's own
# resizeDMA.sh does, at
# /opt/redpitaya/www/apps/main_menu/scripts/resizeDMA.sh (present, unmodified,
# confirmed on this hardware). Replicated directly here rather than shelling
# out to that script: it depends on `monitor -d` and `rw`/`ro` helpers
# resolving via an interactive login shell's PATH, which paramiko's
# non-interactive exec_command (what self.run below uses, same as
# resizeDMA.sh would see if invoked this way) does not have - confirmed
# empirically, not assumed. Full paths and an explicit `mount -o remount`
# sidestep that entirely.
DMA_RESERVATION_NODE_SYSFS_PATH = "/sys/firmware/devicetree/base/reserved-memory/buffer@2000000_b/reg"
# This project only ever targets the STEM-125-14 v1.0 carrier (confirmed via
# `fw_printenv hw_rev` on real hardware) - not the vendor's general
# multi-board installer, so this is a fixed constant rather than detected
# per-board via `monitor -d`.
DMA_RESERVATION_DTS_VERSION = "z10_125"
DMA_RESERVATION_DTS_PATH = f"/opt/redpitaya/dts/{DMA_RESERVATION_DTS_VERSION}/dtraw.dts"
DMA_RESERVATION_DTB_PATH = f"/opt/redpitaya/dts/{DMA_RESERVATION_DTS_VERSION}/devicetree.dtb"
DMA_RESERVATION_MOUNT_POINT = "/opt/redpitaya"  # same partition as /boot - see Scope module.md
DMA_RESERVATION_SIZES_MB = (32, 64, 128, 256)
# Our own bookkeeping - overlay.sh/fpgautil don't expose "which named
# bitstream is currently configured" in any readable form, so these record
# our own last-known-good upload/reload actions instead. UPLOADED reflects
# what's on the filesystem; LOADED reflects what we last told the FPGA to
# load - they can legitimately diverge (upload without reloading yet, or
# reload of an already-uploaded build) and both are shown so that's visible
# rather than assumed in sync.
REMOTE_UPLOADED_MARKER = f"{REMOTE_INSTALL_DIR}/fpga_uploaded.timestamp"
REMOTE_LOADED_MARKER = f"{REMOTE_INSTALL_DIR}/fpga_loaded.timestamp"

# overlay.sh (whoever calls it - us, or the vendor's own web UI switching
# apps) always records what it just loaded in /tmp/loaded_fpga.inf, as
# "$1_$2_$3" from however it was invoked. Since we always call it as
# `overlay.sh rptile2 rptile2 rptile2`, our own label is fixed - if this
# file's content is anything else, something other than us loaded the FPGA
# more recently than our own fpga_loaded.timestamp marker would suggest,
# and that marker should not be trusted until we reload ourselves.
REMOTE_OVERLAY_LABEL_FILE = "/tmp/loaded_fpga.inf"
OUR_OVERLAY_LABEL = "rptile2_rptile2_rptile2"


# --- capture daemon (../capture-daemon/src/main.cpp) ---
# The scope's DMA buffer daemon is a small C++ program the board service spawns once per capture. It is
# built ON the board (the stock image has g++), from the source this installer uploads: nothing else
# ships it, and a stale binary silently breaks multi-chunk captures (it did, for two months). The version
# is the sha256 of the source (line endings normalised, so a Windows checkout and the board agree):
# after a build the board holds it in BUILT_FROM, next to the binary, which is how "up to date" is known.
LOCAL_CAPTURE_DAEMON_SRC = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "capture-daemon", "src", "main.cpp")
REMOTE_DAEMON_DIR = f"{REMOTE_INSTALL_DIR}/capture-daemon"
REMOTE_DAEMON_SRC = f"{REMOTE_DAEMON_DIR}/src/main.cpp"
REMOTE_DAEMON_BIN = f"{REMOTE_DAEMON_DIR}/bin/capture_daemon"  # the path board-service/modules/scope.py runs
REMOTE_DAEMON_BUILT_FROM = f"{REMOTE_DAEMON_BIN}.built_from"
# Compiled to a temporary name and moved into place only when it succeeded; the previous binary stays as
# capture_daemon.prev.
DAEMON_BUILD_CMD = "g++ -std=c++17 -O2 -Wall -o bin/capture_daemon.new src/main.cpp"


def read_local_daemon_source():
    """The daemon source as it is uploaded: bytes with LF line endings. None if this checkout has no source."""
    try:
        with open(LOCAL_CAPTURE_DAEMON_SRC, "rb") as f:
            return f.read().replace(b"\r\n", b"\n")
    except OSError:
        return None


def local_daemon_info():
    """(sha256 hex of the local source, its modification time as text), or (None, None) without a source."""
    data = read_local_daemon_source()
    if data is None:
        return None, None
    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(LOCAL_CAPTURE_DAEMON_SRC)).strftime("%Y-%m-%d %H:%M")
    return hashlib.sha256(data).hexdigest(), mtime


def daemon_state(local_sha, bin_date, built_from):
    """"none" (no binary on the board), "current" (built from this checkout's source) or "outdated"
    (built from other source, or by hand - no build record)."""
    if not bin_date:
        return "none"
    if local_sha and built_from == local_sha:
        return "current"
    return "outdated"


def list_local_builds():
    """The build packages in LOCAL_BITSTREAMS_DIR, newest first: a list of
    {"name": folder name, "label": what the drop-down shows, "dir": path}. A package is listed once it has
    all four parts (fpga.bin, fpga.dtbo, manifest.json, regmap/) - the overlay only exists once dtc has run."""
    if not os.path.isdir(LOCAL_BITSTREAMS_DIR):
        return []
    found = []
    for name in os.listdir(LOCAL_BITSTREAMS_DIR):
        pkg = os.path.join(LOCAL_BITSTREAMS_DIR, name)
        manifest_path = os.path.join(pkg, "manifest.json")
        if not (os.path.isdir(pkg) and os.path.isfile(manifest_path)
                and os.path.isfile(os.path.join(pkg, "fpga.bin"))
                and os.path.isfile(os.path.join(pkg, "fpga.dtbo"))
                and os.path.isdir(os.path.join(pkg, "regmap"))):
            continue
        try:
            with open(manifest_path, encoding="utf-8") as f:
                manifest = json.load(f)
            build = manifest["build"]
            stamp = manifest.get("package", {}).get("timestamp") or name
            label = f"{build['title']} {build['version']}  ({stamp})"
        except (OSError, ValueError, KeyError):
            continue
        found.append({"name": name, "label": label, "dir": pkg, "sort": (stamp, name)})
    found.sort(key=lambda b: b["sort"], reverse=True)
    return found


def _none_if_blank(value):
    return None if value in (None, "", "NONE") else value


# The IP address of the last board a connection succeeded with, kept in the user's home folder (never the
# password) so the next start of the installer has it filled in already.
SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".rptile2_installer.json")


def load_last_ip():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return str(json.load(f).get("last_ip", "")).strip()
    except (OSError, ValueError, AttributeError):
        return ""


def save_last_ip(ip):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"last_ip": ip}, f)
    except OSError:
        pass          # a convenience only: never let it get in the way of connecting


class BoardConnection:
    """Wraps a paramiko SSH/SFTP session with the small set of remote
    operations the installer needs."""

    def __init__(self, host, username, password):
        self.client = paramiko.SSHClient()
        # Boards are on an isolated lab network with no fixed host keys -
        # auto-accepting is the right tradeoff here, not an oversight.
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.client.connect(host, username=username, password=password, timeout=10)
        self.sftp = self.client.open_sftp()
        self.host = host

    def close(self):
        self.sftp.close()
        self.client.close()

    def run(self, cmd, log=None):
        if log:
            log(f"$ {cmd}")
        stdin, stdout, stderr = self.client.exec_command(cmd)
        exit_status = stdout.channel.recv_exit_status()
        out = stdout.read().decode()
        err = stderr.read().decode()
        if log:
            if out.strip():
                log(out.strip())
            if err.strip():
                log(err.strip())
        if exit_status != 0:
            raise RuntimeError(f"command failed ({exit_status}): {cmd}\n{err}")
        return out

    def _put_dir_recursive(self, local_dir, remote_dir, log=None):
        """paramiko's SFTPClient has no recursive put of its own - walks
        local_dir and mkdir -p's/pushes each file, preserving the
        directory structure (needed for the built frontend's nested
        static/assets/* output; regmap/ and modules/ above are flat, so
        they use _sync_flat_dir instead of this)."""
        self.run(f"mkdir -p {remote_dir}", log)
        for entry in sorted(os.listdir(local_dir)):
            local_path = os.path.join(local_dir, entry)
            remote_path = f"{remote_dir}/{entry}"
            if os.path.isdir(local_path):
                self._put_dir_recursive(local_path, remote_path, log)
            else:
                if log:
                    log(f"copying {local_path} -> {remote_path}")
                self.sftp.put(local_path, remote_path)

    def _sync_flat_dir(self, local_dir, remote_dir, suffix, log=None):
        """Makes remote_dir's file set (matching `suffix`) exactly mirror
        local_dir's, not just overwrite what's given - removes any remote
        file with no local counterpart *before* pushing, so a renamed or
        removed module doesn't leave a stale file silently still loadable
        on the board.

        This matters more than ordinary dead-code cruft for regmap/*.json
        specifically: uio_access.py resolves a module to physical hardware
        by its regmap-declared `window` (address slot), not by name or
        module_id - so a stale regmap file for a module that's since been
        renamed (e.g. asg -> asg2, both window 2) silently describes the
        *current* hardware at that address using the *old* module's
        schema. persistence.py's apply_all() then replays that stale
        module's old persisted register values onto the live new hardware
        at startup, using the wrong field layout - real, confirmed
        corruption of asg2/iqd's registers on every restart from
        Sep 4's now-archived asg.json/iq.json sitting untouched in a
        board's regmap/ dir. Removing the stale file removes the
        possibility entirely, rather than needing a one-off cleanup script
        after the fact."""
        self.run(f"mkdir -p {remote_dir}", log)
        listing = self.run(f"ls -1 {remote_dir} 2>/dev/null || true", log)
        remote_files = {f for f in listing.splitlines() if f.endswith(suffix)}
        local_files = {f for f in os.listdir(local_dir) if f.endswith(suffix)}

        for fname in sorted(remote_files - local_files):
            if log:
                log(f"removing stale {remote_dir}/{fname} (no local file of that name anymore)")
            self.run(f"rm -f {remote_dir}/{fname}", log)

        for fname in sorted(local_files):
            local_path = os.path.join(local_dir, fname)
            remote_path = f"{remote_dir}/{fname}"
            if log:
                log(f"copying {os.path.basename(local_dir)}/{fname} -> {remote_path}")
            self.sftp.put(local_path, remote_path)

    def get_all_status(self, log=None):
        """One round trip for every status this app displays - each
        sub-command has its own `|| echo ...` fallback so a missing
        file/unknown unit never fails the overall command. Every
        substitution is double-quoted - unquoted $(...) is subject to
        word-splitting on whitespace, which the installed-at timestamp
        (has a literal space) would otherwise hit."""
        cmd = "; ".join([
            f'echo "INSTALLED_AT=$(cat {REMOTE_INSTALLED_MARKER} 2>/dev/null || echo NONE)"',
            f'echo "SERVICE_ACTIVE=$(systemctl is-active {SERVICE_NAME} 2>/dev/null || echo unknown)"',
            f'echo "SERVICE_ENABLED=$(systemctl is-enabled {SERVICE_NAME} 2>/dev/null || echo unknown)"',
            f'echo "NGINX_ACTIVE=$(systemctl is-active {VENDOR_WEB_SERVICE} 2>/dev/null || echo unknown)"',
            f'echo "VENDOR_ENABLED=$(systemctl is-enabled {VENDOR_WEB_SERVICE} 2>/dev/null || echo unknown)"',
            f'echo "STARTUP_ENABLED=$(systemctl is-enabled {STARTUP_SERVICE} 2>/dev/null || echo unknown)"',
            f'echo "AUTOLOAD_ENABLED=$(systemctl is-enabled {AUTOLOAD_UNIT_NAME} 2>/dev/null || echo unknown)"',
            f'echo "UPLOADED_TS=$(cat {REMOTE_UPLOADED_MARKER} 2>/dev/null || echo NONE)"',
            f'echo "LOADED_TS=$(cat {REMOTE_LOADED_MARKER} 2>/dev/null || echo NONE)"',
            'echo "FPGA_STATE=$(cat /sys/class/fpga_manager/fpga0/state 2>/dev/null || echo unknown)"',
            f'echo "OVERLAY_LABEL=$(cat {REMOTE_OVERLAY_LABEL_FILE} 2>/dev/null || echo NONE)"',
            f'echo "DMA_RESERVED_HEX=$(od -A n -t x1 {DMA_RESERVATION_NODE_SYSFS_PATH} 2>/dev/null)"',
            f'echo "DAEMON_BIN_DATE=$([ -x {REMOTE_DAEMON_BIN} ] && stat -c %y {REMOTE_DAEMON_BIN} | cut -d. -f1)"',
            f'echo "DAEMON_BUILT_FROM=$(cat {REMOTE_DAEMON_BUILT_FROM} 2>/dev/null)"',
            f'echo "DAEMON_SRC_SHA=$(sha256sum {REMOTE_DAEMON_SRC} 2>/dev/null | cut -d" " -f1)"',
            'echo "GXX=$(command -v g++)"',
            'echo "BOARD_EPOCH=$(date +%s)"',
        ])
        out = self.run(cmd, log)
        raw = {}
        for line in out.splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                raw[key.strip()] = value.strip()
        overlay_label = _none_if_blank(raw.get("OVERLAY_LABEL"))
        our_bitstream_active = overlay_label == OUR_OVERLAY_LABEL
        dma_hex_bytes = raw.get("DMA_RESERVED_HEX", "").split()
        dma_reserved_mb = int("".join(dma_hex_bytes[4:8]), 16) // (1024 * 1024) if len(dma_hex_bytes) == 8 else None
        try:
            clock_offset_s = int(raw.get("BOARD_EPOCH", "")) - int(time.time())
        except ValueError:
            clock_offset_s = None
        daemon_local_sha, daemon_local_mtime = local_daemon_info()
        daemon_bin_date = _none_if_blank(raw.get("DAEMON_BIN_DATE"))
        daemon_built_from = _none_if_blank(raw.get("DAEMON_BUILT_FROM"))
        return {
            # board clock minus this PC's clock, in seconds (None if unreadable)
            "clock_offset_s": clock_offset_s,
            "daemon_local_sha": daemon_local_sha,
            "daemon_local_mtime": daemon_local_mtime,
            "daemon_bin_date": daemon_bin_date,
            "daemon_built_from": daemon_built_from,
            "daemon_src_sha": _none_if_blank(raw.get("DAEMON_SRC_SHA")),
            "daemon_has_gxx": bool(_none_if_blank(raw.get("GXX"))),
            "daemon_state": daemon_state(daemon_local_sha, daemon_bin_date, daemon_built_from),
            "installed_at": _none_if_blank(raw.get("INSTALLED_AT")),
            "service_active": raw.get("SERVICE_ACTIVE", "unknown"),
            "service_enabled": raw.get("SERVICE_ENABLED", "unknown"),
            "nginx_active": raw.get("NGINX_ACTIVE", "unknown"),
            "vendor_enabled": raw.get("VENDOR_ENABLED", "unknown"),
            "startup_enabled": raw.get("STARTUP_ENABLED", "unknown"),
            "autoload_enabled": raw.get("AUTOLOAD_ENABLED", "unknown"),
            # our own bookkeeping, only trustworthy if our_bitstream_active
            "uploaded_ts": _none_if_blank(raw.get("UPLOADED_TS")),
            "loaded_ts": _none_if_blank(raw.get("LOADED_TS")),
            "fpga_state": raw.get("FPGA_STATE", "unknown"),
            "overlay_label": overlay_label,
            "our_bitstream_active": our_bitstream_active,
            "dma_reserved_mb": dma_reserved_mb,
        }

    def install(self, log=None):
        """Full install: pushes every board-service file, then creates/
        populates the venv from freshly-downloaded wheels. Slow (the wheel
        download alone can take a while) - use update() instead for a
        plain code-only redeploy once a board's venv is already set up;
        nothing about requirements.txt or the board's Python version
        changes between ordinary code pushes."""
        self._push_files(log)
        self._install_wheels(log)
        self._finish_deploy(log)

    def update(self, log=None):
        """Fast redeploy: pushes the same board-service files install()
        does and restarts the service if it's running, but never touches
        the venv/wheels - install() (not this) is what a fresh board with
        no venv yet, or a requirements.txt change, needs."""
        self._push_files(log)
        self._finish_deploy(log)

    def _push_files(self, log=None):
        """Copies every board-service file (level 2/3 Python modules, the
        generated register classes, the regmap JSON, the built frontend
        SPA if present, and the systemd unit files) onto the board and
        reloads systemd so any changed unit definitions are picked up -
        the part both install() and update() need, independent of whether
        the venv/wheels also need touching."""
        self.run(f"mkdir -p {REMOTE_SERVICE_DIR}", log)

        for fname in (
            "main.py", "state.py", "requirements.txt", "regmap.py", "uio_access.py",
            # which build the board is running (modules, windows), read from build/
            "build_manifest.py",
            # "level 2" typed register access (Plan.md) - registers.py is the
            # RegisterAttr descriptor every generated/*.py class uses,
            # gui_action.py is the level-3 GUI-action tagging decorator.
            "registers.py", "gui_action.py",
            # Register-value persistence across power cycles (Plan.md) - the
            # board's own accumulated persisted_registers.json is
            # deliberately NOT in this list; installing new code must never
            # overwrite a board's already-accumulated state.
            "persistence.py",
            # Named custom-waveform library storage (Plan.md) - the board's
            # own accumulated asg_waveforms/*.json is deliberately NOT
            # pushed here, same reasoning as persisted_registers.json above.
            "waveform_library.py",
            # Register-change WS broadcast (/ws/registers) - state.py wires
            # this into RegisterAccess.on_write alongside persistence.py.
            "ws_broadcast.py",
            # Factory EEPROM calibration readout (Plan.md IO/Calibration
            # backlog), applied once at startup from main.py.
            "calib.py",
            # Shared trigger-bus bit table (ASG trigger checkboxes, scope trigger sources).
            "trigger_bus.py",
        ):
            local_path = os.path.join(LOCAL_BOARD_SERVICE_DIR, fname)
            remote_path = f"{REMOTE_SERVICE_DIR}/{fname}"
            if log:
                log(f"copying {fname} -> {remote_path}")
            self.sftp.put(local_path, remote_path)

        # modules/ - one file per higher-level-API module (see
        # board-service/main.py's own MODULE_ROUTERS list) - a flat
        # directory (no subpackages), synced (not just overwritten) so a
        # removed/renamed module's old file doesn't linger. __init__.py
        # (an empty marker, never removed on any rename) rides along
        # harmlessly since it always exists locally too.
        self._sync_flat_dir(
            os.path.join(LOCAL_BOARD_SERVICE_DIR, "modules"), f"{REMOTE_SERVICE_DIR}/modules", ".py", log)

        # generated/ - one auto-generated "level 2" register class per
        # module (tools/gen_registers.py), imported by modules/*.py as
        # `from generated.<module> import regs`. Same sync as modules/.
        self._sync_flat_dir(
            os.path.join(LOCAL_BOARD_SERVICE_DIR, "generated"), f"{REMOTE_SERVICE_DIR}/generated", ".py", log)

        # build/ - the manifest and regmaps of the build the board runs. They belong to the bitstream, not to
        # the code, so an update never replaces them (upload + reload of a build package does, see
        # upload_build / reload_bitstream). Only a board that has none yet (a fresh install, or one from
        # before builds existed) is seeded: from the build staged with its bitstream if there is one, else
        # with this checkout's development build. The old regmap/ folder is gone for good: a stale copy
        # next to the service is exactly the replay-onto-the-wrong-module hazard _sync_flat_dir describes.
        self.run(f"rm -rf {REMOTE_SERVICE_DIR}/regmap", log)
        have_build = self.run(f"test -f {REMOTE_BUILD_DIR}/manifest.json && echo yes || echo no", log).strip()
        if have_build != "yes":
            staged = self.run(f"test -f {REMOTE_STAGED_BUILD_DIR}/manifest.json && echo yes || echo no", log).strip()
            if staged == "yes":
                if log:
                    log("no build in the service folder yet - taking the staged one")
                self.run(f"rm -rf {REMOTE_BUILD_DIR} && cp -r {REMOTE_STAGED_BUILD_DIR} {REMOTE_BUILD_DIR}", log)
            else:
                dev_build = os.path.join(LOCAL_BOARD_SERVICE_DIR, "build")
                if log:
                    log("no build on the board yet - seeding it with the development build "
                        "(replace it by uploading a build package)")
                self._put_build_dir(dev_build, REMOTE_BUILD_DIR, log)

        # Built frontend SPA (frontend/build_and_stage.ps1 -> static/) -
        # optional: only pushed if a local build actually exists, same
        # "independent step" spirit as bitstream upload not being part of
        # install() either. Removed and recreated wholesale (not synced
        # file-by-file) before the recursive push - Vite's own hashed
        # filenames mean *every* build produces an entirely different file
        # set, so a file-by-file sync would need to diff the whole tree
        # every time anyway; starting clean is simpler and gives the same
        # "no stale leftovers" guarantee.
        local_static_dir = os.path.join(LOCAL_BOARD_SERVICE_DIR, "static")
        if os.path.isdir(local_static_dir):
            remote_static_dir = f"{REMOTE_SERVICE_DIR}/static"
            self.run(f"rm -rf {remote_static_dir}", log)
            if log:
                log(f"copying static/ -> {remote_static_dir}")
            self._put_dir_recursive(local_static_dir, remote_static_dir, log)
        elif log:
            log("no local board-service/static/ build found - skipping frontend push "
                "(run frontend/build_and_stage.ps1 first if you want the GUI on the board)")

        for unit_name, remote_unit_path in (
            (SERVICE_NAME, REMOTE_SERVICE_UNIT_PATH),
            (AUTOLOAD_UNIT_NAME, REMOTE_AUTOLOAD_UNIT_PATH),
        ):
            local_unit = os.path.join(LOCAL_BOARD_SERVICE_DIR, unit_name)
            if log:
                log(f"copying {unit_name} -> {remote_unit_path}")
            self.sftp.put(local_unit, remote_unit_path)

        self.run("systemctl daemon-reload", log)

        self.deploy_daemon(log)

    def _install_wheels(self, log=None):
        """Creates the venv (if it doesn't already exist) and (re)installs
        every dependency into it from freshly-downloaded wheels - the slow,
        network-dependent part install() has and update() deliberately
        skips: requirements.txt essentially never changes between ordinary
        code pushes, so re-downloading/re-installing the exact same wheels
        on every redeploy just wastes time for no effect."""
        # dedicated venv, not system pip: Ubuntu 24.04 enforces PEP 668
        # (externally-managed-environment) and refuses plain pip installs
        # outside a venv. --system-site-packages: numpy has no official
        # PyPI wheels for armv7l (32-bit ARM, this board's CPU) at all -
        # `pip download --platform manylinux*_armv7l` finds nothing,
        # confirmed the hard way. The board's system Python already has
        # numpy (apt, which does build for armv7l) - letting the venv see
        # system site-packages lets it fall back to that for anything with
        # no PyPI wheel, while fastapi/uvicorn/etc still resolve from the
        # pushed wheelhouse first as before (venv site-packages take
        # priority over the inherited system ones).
        self.run(f"test -d {REMOTE_VENV_DIR} || python3 -m venv --system-site-packages {REMOTE_VENV_DIR}", log)

        py_version, py_abi = self._get_board_python_tag(log)
        requirements_path = os.path.join(LOCAL_BOARD_SERVICE_DIR, "requirements.txt")
        with tempfile.TemporaryDirectory() as wheelhouse:
            cmd = [sys.executable, "-m", "pip", "download",
                   "-r", requirements_path, "-d", wheelhouse,
                   "--python-version", py_version, "--implementation", "cp", "--abi", py_abi,
                   "--only-binary=:all:"]
            for tag in WHEEL_PLATFORM_TAGS:
                cmd += ["--platform", tag]
            if log:
                log("downloading wheels on PC (targeting board's cp" + py_version + "/" + py_abi + "/armv7l): "
                    + " ".join(cmd))
            result = subprocess.run(cmd, capture_output=True, text=True)
            if log:
                if result.stdout.strip():
                    log(result.stdout.strip())
                if result.stderr.strip():
                    log(result.stderr.strip())
            if result.returncode != 0:
                raise RuntimeError(
                    "pip download failed - are these packages published for the board's "
                    "exact architecture/Python version as prebuilt wheels?\n" + result.stderr
                )

            self.run(f"mkdir -p {REMOTE_WHEELHOUSE_DIR}", log)
            wheel_files = glob.glob(os.path.join(wheelhouse, "*"))
            for wheel_path in wheel_files:
                remote_path = f"{REMOTE_WHEELHOUSE_DIR}/{os.path.basename(wheel_path)}"
                if log:
                    log(f"copying {os.path.basename(wheel_path)} -> {remote_path}")
                self.sftp.put(wheel_path, remote_path)

        # --no-index --find-links: install purely from the pushed wheels,
        # no PyPI/internet access needed on the board itself.
        self.run(
            f"{REMOTE_VENV_DIR}/bin/pip install --no-index --find-links={REMOTE_WHEELHOUSE_DIR} "
            f"-r {REMOTE_SERVICE_DIR}/requirements.txt", log)

    def sync_clock(self, log=None):
        """Sets the board's clock from this PC (UTC). The board has no battery-backed clock, so it starts every boot
        wherever it was last set - hours off in practice - and everything it timestamps (installed-at markers,
        service log, capture file names) is wrong. Only touches it if it is more than CLOCK_TOLERANCE_S off."""
        offset = self.get_all_status()["clock_offset_s"]
        if offset is None or abs(offset) <= CLOCK_TOLERANCE_S:
            return
        if log:
            log(f"board clock is {offset / 3600:+.1f} h off - setting it from this PC")
        self.run(f"date -u -s @{int(time.time())}", log)

    def _finish_deploy(self, log=None):
        """Shared tail of install() and update(): restarts the service if
        it's already running, and stamps the installed-at marker. Runs
        last in both paths (in particular, after _install_wheels for a
        fresh install - restarting before the venv/wheels are ready would
        just crash-loop the service on missing dependencies)."""
        self.sync_clock(log)

        # sftp.put only overwrites the file on disk - a currently-running
        # uvicorn process keeps executing whatever bytecode it already
        # loaded at import time, so pushed code changes silently don't
        # take effect until something restarts it. Restart here if (and
        # only if) it's currently running, so "install/update" actually
        # updates a live board rather than requiring a separate manual
        # stop+start afterwards; leave it stopped if it already was
        # (matches set_service_running's own "don't touch running state
        # unless asked" behavior for every other case).
        active = self.run(f"systemctl is-active {SERVICE_NAME} 2>/dev/null || echo inactive", log).strip()
        # "activating" = systemd is between automatic restarts of a crashing service: restart it too
        if active in ("active", "activating"):
            if log:
                log("service is currently running - restarting to pick up the updated code")
            self.run(f"systemctl restart {SERVICE_NAME}", log)

            # A service that crashes while importing (a file missing from the push list, a syntax
            # error) only shows it a few seconds after the restart: wait, then report the state and
            # the tail of the journal, so a failed update is seen here and not found later.
            time.sleep(6)
            self.report_service_state(log)

        installed_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.run(f"echo '{installed_at}' > {REMOTE_INSTALLED_MARKER}", log)

    def upload_daemon_source(self, log=None):
        """Copies capture-daemon/src/main.cpp to the board (line endings normalised) and checks the copy by
        its hash. Does not build - see build_daemon."""
        data = read_local_daemon_source()
        if data is None:
            raise RuntimeError(f"no capture daemon source at {os.path.normpath(LOCAL_CAPTURE_DAEMON_SRC)}")
        self.run(f"mkdir -p {REMOTE_DAEMON_DIR}/src {REMOTE_DAEMON_DIR}/bin", log)
        if log:
            log(f"copying capture-daemon/src/main.cpp -> {REMOTE_DAEMON_SRC}")
        self.sftp.putfo(io.BytesIO(data), REMOTE_DAEMON_SRC)
        local_sha = hashlib.sha256(data).hexdigest()
        remote_sha = self.run(f"sha256sum {REMOTE_DAEMON_SRC}", None).split()[0]
        if remote_sha != local_sha:
            raise RuntimeError(f"the uploaded daemon source does not match (board {remote_sha[:12]}, "
                               f"local {local_sha[:12]})")

    def build_daemon(self, log=None):
        """Compiles the source that is on the board (upload it first) with the board's own g++ and installs
        the result as the daemon binary, keeping the previous one as capture_daemon.prev. Takes a while on
        the Zynq. The build record (BUILT_FROM) is what status compares with the local source."""
        if not self.run("command -v g++ || true", None).strip():
            raise RuntimeError("the board has no C++ compiler (g++ not found) - it cannot build the daemon; "
                               "cross-compile it and copy bin/capture_daemon over by hand")
        src_sha = self.run(f"sha256sum {REMOTE_DAEMON_SRC} 2>/dev/null | cut -d' ' -f1 || true", None).strip()
        if not src_sha:
            raise RuntimeError(f"no daemon source on the board ({REMOTE_DAEMON_SRC}) - upload it first")
        local_sha, _ = local_daemon_info()
        if log and local_sha and local_sha != src_sha:
            log("note: the source on the board differs from this checkout's - building the board's copy")
        if log:
            log("compiling on the board (a minute or so)...")
        self.run(f"mkdir -p {REMOTE_DAEMON_DIR}/bin && cd {REMOTE_DAEMON_DIR} && "
                 f"{{ {DAEMON_BUILD_CMD} || {{ rm -f bin/capture_daemon.new; false; }}; }}", log)
        self.run(f"cd {REMOTE_DAEMON_DIR}/bin && {{ [ -f capture_daemon ] && cp -p capture_daemon "
                 f"capture_daemon.prev || true; }} && mv -f capture_daemon.new capture_daemon && "
                 f"chmod +x capture_daemon && echo {src_sha} > capture_daemon.built_from", log)
        if log:
            log(f"capture daemon built from source {src_sha[:12]}")

    def deploy_daemon(self, log=None):
        """Part of install, update and the mode switch: makes the board's daemon match this checkout - uploads
        the source if the board's copy differs, builds if the binary was not built from it. Never raises: a
        failure here must not abort an otherwise good update, it is logged and the status line shows it."""
        try:
            status = self.get_all_status()
            if status["daemon_local_sha"] is None:
                if log:
                    log("no capture daemon source in this checkout - leaving the board's daemon alone")
                return
            if status["daemon_state"] == "current":
                if log:
                    log("capture daemon is up to date")
                return
            if log:
                log("capture daemon is out of date - updating it")
            if status["daemon_src_sha"] != status["daemon_local_sha"]:
                self.upload_daemon_source(log)
            self.build_daemon(log)
        except Exception as exc:
            if log:
                log(f"WARNING: capture daemon not updated: {exc}")

    def service_log(self, lines=100, log=None):
        """The last `lines` lines of the board service's journal (what `journalctl -u rptile2-boardservice`
        shows over ssh): startup messages such as the restored tables, and the traceback of a crash."""
        self.run(f"journalctl -u {SERVICE_NAME} -n {int(lines)} --no-pager", log)

    def report_service_state(self, log=None, lines=20):
        state = self.run(f"systemctl is-active {SERVICE_NAME} 2>/dev/null || true", None).strip() or "unknown"
        if log:
            log(f"service state: {state}" + ("" if state == "active" else "  <-- NOT RUNNING, see the log below"))
        self.service_log(lines, log)

    def _get_board_python_tag(self, log=None):
        """Returns (python_version, abi) e.g. ('312', 'cp312') for the
        board's actual python3, so downloaded wheels match exactly rather
        than assuming a hardcoded version that might drift from whatever
        OS image is actually on the board."""
        out = self.run(
            "python3 -c \"import sys; print(f'{sys.version_info[0]}{sys.version_info[1]}')\"", log)
        version = out.strip()
        return version, f"cp{version}"

    def set_service_running(self, running, log=None):
        """Starts/stops the service *right now* only - does not touch
        whether it's enabled for next boot (that's set_startup_mode).
        Unmasks before starting (see set_autoload's docstring for why) -
        matters here specifically because switch_to_rptile2_mode calls
        this *before* set_startup_mode's own unmask, so a masked service
        unit would otherwise fail here first regardless."""
        if running:
            self.run(f"systemctl unmask {SERVICE_NAME} 2>/dev/null || true", log)
        action = "start" if running else "stop"
        self.run(f"systemctl {action} {SERVICE_NAME}", log)

    def set_nginx_running(self, running, log=None):
        if running:
            self.run(f"systemctl unmask {VENDOR_WEB_SERVICE} 2>/dev/null || true", log)
        action = "start" if running else "stop"
        self.run(f"systemctl {action} {VENDOR_WEB_SERVICE}", log)

    def _put_build_dir(self, local_build_dir, remote_build_dir, log=None):
        """manifest.json + regmap/*.json of a build, replacing whatever the remote folder held."""
        self.run(f"rm -rf {remote_build_dir} && mkdir -p {remote_build_dir}/regmap", log)
        self.sftp.put(os.path.join(local_build_dir, "manifest.json"), f"{remote_build_dir}/manifest.json")
        self._sync_flat_dir(os.path.join(local_build_dir, "regmap"), f"{remote_build_dir}/regmap", ".json", log)

    def upload_build(self, package_name, log=None):
        """Pushes the selected build package - bitstream, overlay, and the build's manifest + regmaps - to
        the board's filesystem only; does not apply it (see reload_bitstream). Separate actions because you
        might want to stage a new build without disturbing a currently-running test, or reload the *same*
        already-uploaded build (e.g. to recover from a bad register state) without re-uploading anything.
        The manifest and regmaps go to a staging folder: the board service keeps using the ones of the
        bitstream that is loaded until reload_bitstream swaps them."""
        pkg = os.path.join(LOCAL_BITSTREAMS_DIR, package_name)
        bin_path = os.path.join(pkg, "fpga.bin")
        dtbo_path = os.path.join(pkg, "fpga.dtbo")
        if not (os.path.isfile(bin_path) and os.path.isfile(dtbo_path)
                and os.path.isfile(os.path.join(pkg, "manifest.json"))):
            raise RuntimeError(
                f"incomplete build package {package_name} in {LOCAL_BITSTREAMS_DIR} - "
                "run the VS Code task \"FPGA: Build\" with step finish (or all) first.")

        self.run(f"mkdir -p {REMOTE_INSTALL_DIR}", log)
        if log:
            log(f"copying {package_name}/fpga.bin -> {REMOTE_BITSTREAM_PATH}")
        self.sftp.put(bin_path, REMOTE_BITSTREAM_PATH)
        if log:
            log(f"copying {package_name}/fpga.dtbo -> {REMOTE_DTBO_PATH}")
        self.sftp.put(dtbo_path, REMOTE_DTBO_PATH)
        if log:
            log(f"staging the build's manifest and regmaps -> {REMOTE_STAGED_BUILD_DIR}")
        self._put_build_dir(pkg, REMOTE_STAGED_BUILD_DIR, log)
        self.run(f"echo {package_name} > {REMOTE_UPLOADED_MARKER}", log)

    def reload_bitstream(self, log=None):
        """Applies whatever's currently at REMOTE_BITSTREAM_PATH/
        REMOTE_DTBO_PATH into the FPGA via overlay.sh (not fpgautil
        directly) - overlay.sh's own job, beyond just calling fpgautil, is
        removing whatever overlay is already live in the "Full" configfs
        region first (rmdir'ing it), which is exactly what's needed:
        redpitaya_startup.service loads the vendor's default v0.94
        bitstream at every boot via overlay.sh, leaving a live overlay in
        that same region, and plain fpgautil has no such cleanup step of
        its own - it just fails ("Overlay already exists in the live
        tree") if the region is already occupied.

        overlay.sh <name> <arg2> <arg3>: the *values* of arg2/arg3 are
        ignored by the script itself - only their presence (argc > 1,
        argc > 2) matters, to switch it from the official
        /opt/redpitaya/fpga/$MODEL/<name>/ path onto the fixed
        /opt/<name>/fpga.bin + fpga.dtbo path instead. "rptile2" is used
        here as both the name and (harmlessly) the dummy args - the exact
        same invocation rptile2-bitstream-autoload.service uses at boot.
        """
        # The board service must not run across the swap: it would keep the old build's register map open
        # over the new hardware (or, restarted in between, replay persisted values onto the wrong layout).
        # So: stop it, load the bitstream, give it the matching build, start it again if it was running.
        active = self.run(f"systemctl is-active {SERVICE_NAME} 2>/dev/null || echo inactive", log).strip()
        was_running = active in ("active", "activating")
        if was_running:
            if log:
                log("stopping the board service for the bitstream swap")
            self.run(f"systemctl stop {SERVICE_NAME}", log)
        self.run(f"{REMOTE_OVERLAY_SH} rptile2 rptile2 rptile2", log)
        self.run(f"test -f {REMOTE_STAGED_BUILD_DIR}/manifest.json && "
                 f"{{ rm -rf {REMOTE_BUILD_DIR} && cp -r {REMOTE_STAGED_BUILD_DIR} {REMOTE_BUILD_DIR}; }} || true", log)
        if was_running:
            if log:
                log("starting the board service again")
            self.run(f"systemctl start {SERVICE_NAME}", log)
        # Record which upload this reload corresponds to - a no-op if
        # nothing's been uploaded via this tool yet (marker just won't
        # exist, "loaded" status will correctly show as unknown).
        self.run(f"cp {REMOTE_UPLOADED_MARKER} {REMOTE_LOADED_MARKER} 2>/dev/null || true", log)

    def set_startup_mode(self, mode, log=None):
        """Only changes what's *enabled* for the next boot - deliberately
        no --now here, so this never implicitly starts/stops the service
        or touches the FPGA (that decoupling is what Mode's own
        orchestration, below, is built out of explicitly).

        Unmasks before enabling, same reasoning as set_autoload: a masked
        unit (observed in practice on the autoload unit, cause not fully
        confirmed - possibly RedPitaya's own app-switching mechanism
        masking non-active apps' units) can't be enabled until that's
        undone, and unmasking an unmasked unit is a harmless no-op."""
        if mode == "rptile2":
            self.run(f"systemctl disable {VENDOR_WEB_SERVICE}", log)
            self.run(f"systemctl unmask {SERVICE_NAME} 2>/dev/null || true", log)
            self.run(f"systemctl enable {SERVICE_NAME}", log)
        else:
            self.run(f"systemctl disable {SERVICE_NAME}", log)
            self.run(f"systemctl unmask {VENDOR_WEB_SERVICE} 2>/dev/null || true", log)
            self.run(f"systemctl enable {VENDOR_WEB_SERVICE}", log)

    def set_autoload(self, enabled, log=None):
        """Enabling is a real action the user asked for - if the unit
        doesn't exist yet (e.g. installed before this unit was added to
        install()), that must surface as a real error, not silently fail
        and leave the checkbox reverting with no explanation. Disabling is
        different: it's also called unconditionally from
        switch_to_standard_mode's "make sure autoload doesn't persist"
        cleanup step, which must stay safe to run even on a board where
        the unit was never installed - so only that direction tolerates
        "unit not found".

        Always unmask first: a masked unit (a /etc/systemd/system/<unit>
        symlink to /dev/null - stronger than merely disabled, blocks both
        starting and enabling) can't be enabled until that's undone.
        Observed in practice on this board with no explicit `systemctl
        mask` call anywhere in this codebase - possibly RedPitaya's own
        app-switching mechanism masking non-active apps' units at boot;
        unmasking defensively here means our own tool self-heals from that
        regardless of the exact cause. `unmask` on an unmasked (or
        nonexistent) unit is a harmless no-op, safe to always attempt.
        """
        self.run(f"systemctl unmask {AUTOLOAD_UNIT_NAME} 2>/dev/null || true", log)
        if enabled:
            self.run(f"systemctl enable {AUTOLOAD_UNIT_NAME}", log)
        else:
            self.run(f"systemctl disable {AUTOLOAD_UNIT_NAME} 2>/dev/null || true", log)

    def set_dma_reservation_mb(self, size_mb, log=None):
        """Patches the reserved-memory node's `reg` line in the raw .dts and
        recompiles it - see this file's DMA_RESERVATION_* constants for why
        this replicates resizeDMA.sh's own mechanism directly rather than
        invoking it. Takes effect on the *next* reboot only - this call
        alone changes nothing live (call reboot() separately, after the
        caller has had a chance to confirm with the user - rebooting is not
        implied here)."""
        size_hex = f"0x{size_mb * 1024 * 1024:x}"
        self.run(f"mount -o remount,rw {DMA_RESERVATION_MOUNT_POINT}", log)
        try:
            line_out = self.run(f'grep -n "buffer@2000000_b {{" {DMA_RESERVATION_DTS_PATH}', log)
            line_number = int(line_out.split(":", 1)[0])
            # The reg line is always exactly 2 lines below the node's own
            # opening brace in this vendor .dts (confirmed on real hardware,
            # matching resizeDMA.sh's own identical offset) - whole-line
            # replace (not just the value) to match its indentation exactly,
            # same as resizeDMA.sh does, rather than guessing at whitespace.
            target_line = line_number + 2
            self.run(
                f"sed -i '{target_line}s/.*/\\t\\t\\treg = <0x2000000 {size_hex}>;/' {DMA_RESERVATION_DTS_PATH}",
                log,
            )
            self.run(f"dtc {DMA_RESERVATION_DTS_PATH} -I dts -O dtb -o {DMA_RESERVATION_DTB_PATH}", log)
        finally:
            self.run(f"mount -o remount,ro {DMA_RESERVATION_MOUNT_POINT}", log)

    def reboot(self, log=None):
        """The SSH session is expected to die mid-command as the board goes
        down - unlike self.run, this doesn't wait for/require a clean exit
        status, since there won't be one."""
        if log:
            log("$ reboot")
        try:
            self.client.exec_command("reboot")
        except Exception:
            pass

    def switch_to_rptile2_mode(self, want_autoload, build_name=None, force_reload=False, log=None):
        """The "Mode" box's Start button for rptile2 mode: get a fully working signal path with the chosen build
        in one action, doing only what is not already in place, and finish by checking that the board service
        really serves that build - so when this returns, a browser refresh shows the version that was picked.

        build_name: the package folder (installer/bitstreams/<name>) to run; None keeps whatever is uploaded
        (or takes the newest local one on a board with nothing yet). force_reload: reload the bitstream even if
        that build is already loaded (restarts the board service, resets the register state)."""
        status = self.get_all_status(log)

        if status["installed_at"] is None:
            if log:
                log("--- installing board service (not installed yet) ---")
            self.install(log)
            status = self.get_all_status(log)
        elif status["daemon_state"] != "current":
            if log:
                log("--- capture daemon is not up to date ---")
            self.deploy_daemon(log)

        if status["nginx_active"] == "active":
            if log:
                log("--- stopping vendor web UI (nginx) ---")
            self.set_nginx_running(False, log)

        if build_name is None:
            build_name = status["uploaded_ts"]
        if build_name is None:
            latest = list_local_builds()
            if not latest:
                raise RuntimeError(
                    "no bitstream uploaded yet, and no local build available to upload - "
                    "run the VS Code task \"FPGA: Build\" (step all) first.")
            build_name = latest[0]["name"]

        need_upload = status["uploaded_ts"] != build_name
        if need_upload:
            if log:
                log(f"--- uploading build {build_name} ---")
            self.upload_build(build_name, log)

        loaded_is_it = status["our_bitstream_active"] and status["loaded_ts"] == build_name
        if need_upload or force_reload or not loaded_is_it:
            if log:
                reason = ("new build uploaded" if need_upload else "reload requested" if force_reload
                          else "something else was loaded since our last reload" if not status["our_bitstream_active"]
                          else "the loaded build is not the selected one")
                log(f"--- {reason}: loading {build_name} into the FPGA ---")
            self.reload_bitstream(log)     # also restarts the board service if it was running

        status = self.get_all_status(log)
        if status["service_active"] != "active":
            if log:
                log("--- starting board service ---")
            self.set_service_running(True, log)

        if log:
            log("--- setting startup mode to rptile2 ---")
        self.set_startup_mode("rptile2", log)
        self.set_autoload(want_autoload, log)

        self.wait_for_build_served(build_name, log)

    def wait_for_build_served(self, build_name, log=None, timeout_s=60):
        """Polls GET /api/build on the board until the service answers with the build of the package
        `build_name` (id, version and package timestamp from its manifest.json) - the service needs a few
        seconds after a restart, and an open browser page keeps showing the old build until it is refreshed
        (the GUI reads /api/build once per page load). Raises if it does not happen, or if the service serves
        the right build over a bitstream the FPGA does not report."""
        try:
            with open(os.path.join(LOCAL_BITSTREAMS_DIR, build_name, "manifest.json"), encoding="utf-8") as f:
                manifest = json.load(f)
        except (OSError, ValueError):
            if log:
                log(f"cannot read {build_name}/manifest.json here - not checking what the board serves")
            return
        want = manifest["build"]
        want_stamp = manifest.get("package", {}).get("timestamp")
        url = f"http://{self.host}:{BOARD_SERVICE_PORT}/api/build"
        if log:
            log(f"waiting for the board service to serve {want['title']} {want['version']} ...")
        deadline = time.monotonic() + timeout_s
        last = "no answer yet"
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=3) as r:
                    got = json.loads(r.read())
            except Exception as exc:
                last = f"no answer ({exc})"
                time.sleep(1)
                continue
            last = f"serves {got.get('title')} {got.get('version')} ({got.get('timestamp')})"
            if (got.get("id") == want["id"] and got.get("version") == want["version"]
                    and (not want_stamp or got.get("timestamp") == want_stamp)):
                if got.get("bitstream_matches") is False:
                    raise RuntimeError(
                        f"the board service serves {want['title']} {want['version']}, but the FPGA reports a "
                        f"different bitstream ({got.get('bitstream_tag')}) - reload the bitstream")
                if log:
                    log(f"the board serves {want['title']} {want['version']} ({want_stamp}) - "
                        "refresh the browser page (F5) or press Open Web GUI")
                return
            time.sleep(1)
        raise RuntimeError(f"the board service did not serve {want['title']} {want['version']} within "
                           f"{timeout_s} s (last: {last}) - see the service log")

    def switch_to_standard_mode(self, log=None):
        """The "Mode" master switch's rptile2 -> standard sequence.
        Deliberately does not touch the bitstream - per Plan.md, that's
        the vendor's own web UI's job once it's running again."""
        status = self.get_all_status(log)

        if status["service_active"] == "active":
            if log:
                log("--- stopping board service ---")
            self.set_service_running(False, log)

        if status["nginx_active"] != "active":
            if log:
                log("--- starting vendor web UI (nginx) ---")
            self.set_nginx_running(True, log)

        if log:
            log("--- setting startup mode to standard ---")
        self.set_startup_mode("standard", log)
        # Always force this off in standard mode, regardless of whatever
        # the autoload checkbox happens to show - "standard operation"
        # must be a full, faithful undo (see board-service/README.md).
        self.set_autoload(False, log)


class InstallerApp:
    def __init__(self, root):
        self.root = root
        root.title("rptile2 installer")
        self.conn = None
        # The Mode radio buttons always show the board's mode (_board_mode, from the last status); clicking the
        # other one asks for confirmation and, if declined, puts the radio back.
        self._board_mode = ""
        self._last_status = None
        self._controls_enabled = False

        # Layout: a top row with the connection (left) and the Mode box (right) - what everyday use needs: pick
        # the mode and the build, press Start - and, folded out with "Diagnostics", two columns of the individual
        # controls the Mode orchestration is built from.
        ttk.Style(root).configure("Center.TButton", justify="center", anchor="center")
        top = ttk.Frame(root)
        top.pack(fill="x", padx=10, pady=5)
        top.columnconfigure(0, weight=1, uniform="top")
        top.columnconfigure(1, weight=1, uniform="top")

        # --- connection frame ---
        conn_frame = ttk.LabelFrame(top, text="Board connection")
        conn_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        conn_frame.columnconfigure(2, weight=1)

        ttk.Label(conn_frame, text="IP address:").grid(row=0, column=0, sticky="e", padx=5, pady=3)
        self.ip_var = tk.StringVar(value=load_last_ip())
        ttk.Entry(conn_frame, textvariable=self.ip_var, width=18).grid(row=0, column=1, padx=5, pady=3)

        ttk.Label(conn_frame, text="Username:").grid(row=1, column=0, sticky="e", padx=5, pady=3)
        self.user_var = tk.StringVar(value="root")
        ttk.Entry(conn_frame, textvariable=self.user_var, width=18).grid(row=1, column=1, padx=5, pady=3)

        ttk.Label(conn_frame, text="Password:").grid(row=2, column=0, sticky="e", padx=5, pady=3)
        self.pass_var = tk.StringVar(value="root")
        ttk.Entry(conn_frame, textvariable=self.pass_var, width=18, show="*").grid(row=2, column=1, padx=5, pady=3)

        self.connect_btn = ttk.Button(conn_frame, text="Connect", command=self.on_connect)
        self.connect_btn.grid(row=0, column=2, padx=10, sticky="ew")
        self.conn_status_var = tk.StringVar(value="status: not connected")
        ttk.Label(conn_frame, textvariable=self.conn_status_var).grid(row=1, column=2, padx=10)
        # Re-fetches and re-applies every status shown, without performing any action - e.g. after
        # loading a different bitstream via the official app outside this tool entirely.
        self.refresh_btn = ttk.Button(conn_frame, text="Refresh status",
                                       command=self.on_refresh_status, state="disabled")
        self.refresh_btn.grid(row=2, column=2, padx=10, sticky="ew")

        # --- Mode ---
        mode_frame = ttk.LabelFrame(top, text="Mode")
        mode_frame.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        row = ttk.Frame(mode_frame)
        row.pack(fill="x", padx=5, pady=(3, 0))
        radios = ttk.Frame(row)
        radios.pack(side="left")
        self.master_mode_var = tk.StringVar(value="")
        master_standard_rb = ttk.Radiobutton(radios, text="Standard operation", variable=self.master_mode_var,
                                              value="standard", command=self.on_master_mode_select, state="disabled")
        master_standard_rb.pack(anchor="w")
        master_rptile2_rb = ttk.Radiobutton(radios, text="rptile2 mode", variable=self.master_mode_var,
                                             value="rptile2", command=self.on_master_mode_select, state="disabled")
        master_rptile2_rb.pack(anchor="w")
        self.master_mode_rbs = [master_standard_rb, master_rptile2_rb]
        # the board service's own GUI (port 8000, see board-service/rptile2-boardservice.service)
        self.web_btn = ttk.Button(row, text="Open Web GUI", command=self.on_open_web_gui, state="disabled",
                                   width=MODE_BUTTON_WIDTH)
        self.web_btn.pack(side="right")

        # The build to run (shared with the Bitstream box below: one choice, two places) and the button that
        # applies mode + build: starts everything, loads a different build, or reloads the current one.
        row = ttk.Frame(mode_frame)
        row.pack(fill="x", padx=5, pady=3)
        self.bitstream_var = tk.StringVar()
        self.mode_build_combo = ttk.Combobox(row, textvariable=self.bitstream_var, state="readonly")
        self.mode_build_combo.pack(side="left", fill="x", expand=True)
        self.mode_start_btn = ttk.Button(row, text="Start", command=self.on_start, state="disabled",
                                          width=MODE_BUTTON_WIDTH)
        self.mode_start_btn.pack(side="right", padx=(5, 0))
        self.bitstream_var.trace_add("write", lambda *_: self._update_start_button())
        self.master_mode_var.trace_add("write", lambda *_: self._update_start_button())

        row = ttk.Frame(mode_frame)
        row.pack(fill="x", padx=5, pady=(0, 3))
        self.mode_status_var = tk.StringVar(value="Not connected")
        ttk.Label(row, textvariable=self.mode_status_var, wraplength=330, justify="left").pack(side="left")
        self.diag_btn = ttk.Button(row, text="Diagnostics \u25b8", command=self.on_toggle_diagnostics,
                                    width=MODE_BUTTON_WIDTH)
        self.diag_btn.pack(side="right", anchor="s")

        # Service, Bitstream | DMA, Daemon, Startup live in one container that is hidden normally: the Mode box
        # does the ordinary things, these are for diagnosing a board.
        self.diag_frame = ttk.Frame(root)
        self.diag_visible = False
        self.diag_frame.columnconfigure(0, weight=1, uniform="diag")
        self.diag_frame.columnconfigure(1, weight=1, uniform="diag")
        diag_left = ttk.Frame(self.diag_frame)
        diag_left.grid(row=0, column=0, sticky="new", padx=(0, 5))
        diag_right = ttk.Frame(self.diag_frame)
        diag_right.grid(row=0, column=1, sticky="new", padx=(5, 0))

        # --- Service ---
        service_frame = ttk.LabelFrame(diag_left, text="Service")
        service_frame.pack(fill="x", pady=(0, 5))

        row = ttk.Frame(service_frame)
        row.pack(fill="x", padx=5, pady=3)
        self.install_status_var = tk.StringVar(value="Not connected")
        ttk.Label(row, textvariable=self.install_status_var).pack(side="left")
        # Packed in this order so reading order left-to-right is "Install"
        # then "Update" (side="right" packing stacks each new widget to the
        # left of the previous one) - Update is the fast, code-only path
        # (see BoardConnection.update's own docstring for why it skips the
        # venv/wheel step Install does), for redeploying to a board that's
        # already been installed at least once.
        self.update_btn = ttk.Button(row, text="Update\n(code only)", style="Center.TButton",
                                      command=self.on_update, state="disabled")
        self.update_btn.pack(side="right")
        self.install_btn = ttk.Button(row, text="Install\n(python + code)", style="Center.TButton",
                                       command=self.on_install, state="disabled")
        self.install_btn.pack(side="right", padx=(0, 5))

        row = ttk.Frame(service_frame)
        row.pack(fill="x", padx=5, pady=3)
        self.running_status_var = tk.StringVar(value="Not connected")
        ttk.Label(row, textvariable=self.running_status_var).pack(side="left")
        self.running_btn = ttk.Button(row, text="Start", command=self.on_toggle_running, state="disabled")
        self.running_btn.pack(side="right")

        row = ttk.Frame(service_frame)
        row.pack(fill="x", padx=5, pady=3)
        self.nginx_status_var = tk.StringVar(value="Not connected")
        ttk.Label(row, textvariable=self.nginx_status_var).pack(side="left")
        self.nginx_btn = ttk.Button(row, text="Start", command=self.on_toggle_nginx, state="disabled")
        self.nginx_btn.pack(side="right")

        row = ttk.Frame(service_frame)
        row.pack(fill="x", padx=5, pady=3)
        ttk.Label(row, text="service log:  last").pack(side="left")
        self.log_lines_var = tk.StringVar(value="100")
        self.log_lines_combo = ttk.Combobox(row, textvariable=self.log_lines_var, state="disabled", width=5,
                                             values=["30", "100", "300", "1000"])
        self.log_lines_combo.pack(side="left", padx=3)
        ttk.Label(row, text="lines").pack(side="left")
        self.log_btn = ttk.Button(row, text="Show", command=self.on_show_service_log, state="disabled")
        self.log_btn.pack(side="right")

        # --- Bitstream ---
        bitstream_frame = ttk.LabelFrame(diag_left, text="Bitstream")
        bitstream_frame.pack(fill="x", pady=(0, 5))

        row = ttk.Frame(bitstream_frame)
        row.pack(fill="x", padx=5, pady=3)
        self.upload_btn = ttk.Button(row, text="Upload", command=self.on_upload_bitstream, state="disabled")
        self.upload_btn.pack(side="right")
        self.bitstream_combo = ttk.Combobox(row, textvariable=self.bitstream_var, state="readonly")
        self.bitstream_combo.pack(side="left", fill="x", expand=True, padx=(0, 5))
        self._refresh_bitstream_list()

        row = ttk.Frame(bitstream_frame)
        row.pack(fill="x", padx=5, pady=(3, 0))
        self.upload_status_var = tk.StringVar(value="Not connected")
        ttk.Label(row, textvariable=self.upload_status_var).pack(side="left")

        row = ttk.Frame(bitstream_frame)
        row.pack(fill="x", padx=5, pady=3)
        status_col = ttk.Frame(row)
        status_col.pack(side="left")
        self.load_status_var = tk.StringVar(value="Not connected")
        ttk.Label(status_col, textvariable=self.load_status_var).pack(anchor="w")
        self.fpga_status_var = tk.StringVar(value="")
        ttk.Label(status_col, textvariable=self.fpga_status_var).pack(anchor="w")
        self.reload_btn = ttk.Button(row, text="Reload from\nboard", style="Center.TButton",
                                      command=self.on_reload_bitstream, state="disabled")
        self.reload_btn.pack(side="right")

        # --- Scope DMA reservation ---
        dma_frame = ttk.LabelFrame(diag_right, text="DMA - scope buffer reservation")
        dma_frame.pack(fill="x", pady=(0, 5))

        row = ttk.Frame(dma_frame)
        row.pack(fill="x", padx=5, pady=3)
        self.dma_status_var = tk.StringVar(value="Not connected")
        ttk.Label(row, textvariable=self.dma_status_var).pack(side="left")
        self.dma_apply_btn = ttk.Button(row, text="Apply & reboot", command=self.on_apply_dma_reservation,
                                         state="disabled")
        self.dma_apply_btn.pack(side="right")
        ttk.Label(row, text="MB").pack(side="right", padx=(3, 8))
        self.dma_size_var = tk.StringVar(value=str(DMA_RESERVATION_SIZES_MB[0]))
        self.dma_combo = ttk.Combobox(row, textvariable=self.dma_size_var, state="readonly", width=6,
                                       values=[str(mb) for mb in DMA_RESERVATION_SIZES_MB])
        self.dma_combo.pack(side="right")

        # --- Capture daemon ---
        daemon_frame = ttk.LabelFrame(diag_right, text="Daemon - the scope's DMA buffer program")
        daemon_frame.pack(fill="x", pady=(0, 5))

        row = ttk.Frame(daemon_frame)
        row.pack(fill="x", padx=5, pady=(3, 0))
        self.daemon_status_var = tk.StringVar(value="Not connected")
        self.daemon_status_label = ttk.Label(row, textvariable=self.daemon_status_var, wraplength=360,
                                              justify="left")
        self.daemon_status_label.pack(side="left")

        row = ttk.Frame(daemon_frame)
        row.pack(fill="x", padx=5, pady=3)
        self.daemon_detail_var = tk.StringVar(value="")
        ttk.Label(row, textvariable=self.daemon_detail_var, foreground="#666666", wraplength=360,
                  justify="left").pack(side="left")

        row = ttk.Frame(daemon_frame)
        row.pack(fill="x", padx=5, pady=(0, 3))
        self.daemon_build_btn = ttk.Button(row, text="Compile", command=self.on_build_daemon, state="disabled")
        self.daemon_build_btn.pack(side="right")
        self.daemon_upload_btn = ttk.Button(row, text="Upload source", command=self.on_upload_daemon_source,
                                             state="disabled")
        self.daemon_upload_btn.pack(side="right", padx=(0, 5))

        # --- Startup ---
        startup_frame = ttk.LabelFrame(diag_right, text="Startup - what happens on next boot")
        startup_frame.pack(fill="x", pady=(0, 5))

        self.startup_mode_var = tk.StringVar(value="")
        self.standard_rb = ttk.Radiobutton(startup_frame, text="Standard operation", variable=self.startup_mode_var,
                                            value="standard", command=self.on_startup_mode_change, state="disabled")
        self.standard_rb.pack(anchor="w", padx=10, pady=(3, 0))
        self.rptile2_rb = ttk.Radiobutton(startup_frame, text="rptile2 mode", variable=self.startup_mode_var,
                                           value="rptile2", command=self.on_startup_mode_change, state="disabled")
        self.rptile2_rb.pack(anchor="w", padx=10)
        self.autoload_var = tk.BooleanVar(value=False)
        self.autoload_cb = ttk.Checkbutton(startup_frame, text="Autoload rptile2 bitstream at boot",
                                            variable=self.autoload_var, command=self.on_autoload_change,
                                            state="disabled")
        self.autoload_cb.pack(anchor="w", padx=10, pady=(0, 3))

        # --- log frame ---
        # (stays visible: the master switch reports its progress here)
        log_frame = ttk.LabelFrame(root, text="Log")
        self.log_frame = log_frame
        log_frame.pack(fill="both", expand=True, padx=10, pady=5)
        self.log_widget = scrolledtext.ScrolledText(log_frame, height=15, state="disabled")
        self.log_widget.pack(fill="both", expand=True, padx=5, pady=5)

    def on_toggle_diagnostics(self):
        self.diag_visible = not self.diag_visible
        if self.diag_visible:
            self.diag_frame.pack(fill="x", padx=10, before=self.log_frame)
            self.diag_btn.configure(text="Diagnostics \u25be")
        else:
            self.diag_frame.pack_forget()
            self.diag_btn.configure(text="Diagnostics \u25b8")

    def on_open_web_gui(self):
        host = self.ip_var.get().strip()
        if host:
            webbrowser.open(f"http://{host}:8000/")

    def _refresh_bitstream_list(self):
        builds = list_local_builds()
        self._build_by_label = {b["label"]: b["name"] for b in builds}
        labels = [b["label"] for b in builds]
        self.bitstream_combo.configure(values=labels)
        self.mode_build_combo.configure(values=labels)
        if builds and not self.bitstream_var.get():
            self.bitstream_var.set(builds[0]["label"])  # newest first

    def log(self, message):
        def append():
            self.log_widget.configure(state="normal")
            self.log_widget.insert("end", message + "\n")
            self.log_widget.see("end")
            self.log_widget.configure(state="disabled")
        self.root.after(0, append)

    def set_controls_enabled(self, enabled):
        self._controls_enabled = enabled
        state = "normal" if enabled else "disabled"
        self.refresh_btn.configure(state=state)
        self.web_btn.configure(state=state)
        self._update_start_button()
        self.mode_build_combo.configure(state="readonly" if enabled else "disabled")
        for rb in self.master_mode_rbs:
            rb.configure(state=state)
        self.install_btn.configure(state=state)
        self.update_btn.configure(state=state)
        self.running_btn.configure(state=state)
        self.log_btn.configure(state=state)
        self.log_lines_combo.configure(state="normal" if enabled else "disabled")
        self.nginx_btn.configure(state=state)
        self.upload_btn.configure(state=state)
        self.bitstream_combo.configure(state="readonly" if enabled else "disabled")
        self.reload_btn.configure(state=state)
        self.daemon_upload_btn.configure(state=state)
        self.daemon_build_btn.configure(state=state)
        self.standard_rb.configure(state=state)
        self.rptile2_rb.configure(state=state)
        self.autoload_cb.configure(state=state)
        self.dma_combo.configure(state="readonly" if enabled else "disabled")
        self.dma_apply_btn.configure(state=state)

    def _apply_status(self, status):
        """Updates every status label/control from one get_all_status()
        result - called after connecting and after every action, so the
        whole picture always reflects reality rather than just whatever
        the last action directly touched."""
        installed_at = status["installed_at"]
        self.install_status_var.set(
            f"Installed: {installed_at}" if installed_at else "Not installed yet")

        active = status["service_active"]
        self.running_status_var.set(f"Status: {active}")
        self.running_btn.configure(text="Stop" if active == "active" else "Start")

        nginx_active = status["nginx_active"]
        self.nginx_status_var.set(f"nginx: {nginx_active}")
        self.nginx_btn.configure(text="Stop" if nginx_active == "active" else "Start")

        uploaded = status["uploaded_ts"]
        self.upload_status_var.set(f"Build on board: {uploaded if uploaded else 'none uploaded yet'}")

        loaded = status["loaded_ts"]
        fpga_state = status["fpga_state"]
        if not status["our_bitstream_active"]:
            other = status["overlay_label"] or "none"
            loaded_text = f"NOT ours (last overlay.sh load: {other})"
            loaded_short = "not ours"
        elif loaded:
            loaded_text = loaded_short = loaded
        else:
            loaded_text = "ours, but not reloaded via this tool yet"
            loaded_short = "unknown build"
        self.load_status_var.set(f"Loaded on FPGA: {loaded_text}")
        self.fpga_status_var.set(f"FPGA status: {fpga_state}")
        service = {"active": "running", "inactive": "stopped"}.get(active, active)
        self.mode_status_var.set(f"loaded: {loaded_short}\nboard service: {service}   fpga: {fpga_state}")

        self._apply_daemon_status(status)

        offset = status["clock_offset_s"]
        if offset is not None and abs(offset) > CLOCK_TOLERANCE_S:
            self.log_note_once(f"note: the board's clock is {abs(offset) / 3600:.1f} h {'behind' if offset < 0 else 'ahead of'} "
                               "this PC (no battery-backed clock) - Install or Update sets it.")

        enabled = status["service_enabled"]
        vendor_enabled = status["vendor_enabled"]
        if enabled == "enabled":
            mode = "rptile2"
        elif vendor_enabled == "enabled":
            mode = "standard"
        else:
            mode = ""
        self._board_mode = mode
        self.master_mode_var.set(mode)
        self.startup_mode_var.set(mode)
        self._last_status = status
        self._update_start_button()

        self.autoload_var.set(status["autoload_enabled"] == "enabled")

        dma_mb = status["dma_reserved_mb"]
        self.dma_status_var.set(f"Currently reserved: {dma_mb} MB" if dma_mb is not None else "Currently reserved: unknown")
        if dma_mb is not None and str(dma_mb) in self.dma_combo["values"]:
            self.dma_size_var.set(str(dma_mb))

        if status["startup_enabled"] == "enabled":
            self.log_note_once(
                "note: redpitaya_startup.service is still enabled and loads the vendor's v0.94 "
                "bitstream unconditionally on every boot - the autoload checkbox above is what "
                "makes our own bitstream win afterwards.")

    def _apply_daemon_status(self, status):
        local_sha = status["daemon_local_sha"]
        built_from = status["daemon_built_from"]
        bin_date = status["daemon_bin_date"]
        state = status["daemon_state"]
        if state == "none":
            text, color = "Not built on the board", "#b00020"
        elif state == "current":
            text, color = f"Up to date - built {bin_date} from source {built_from[:8]}", "#1b6e20"
        elif built_from:
            text, color = (f"OUTDATED - the binary ({bin_date}) was built from source {built_from[:8]}, "
                           f"this checkout is {local_sha[:8] if local_sha else '?'}"), "#b00020"
        else:
            text, color = (f"OUTDATED - the binary ({bin_date}) has no build record "
                           "(built outside the installer)"), "#b00020"
        self.daemon_status_var.set(text)
        self.daemon_status_label.configure(foreground=color)

        src_sha = status["daemon_src_sha"]
        if local_sha is None:
            source = "this checkout has no capture-daemon/src/main.cpp"
        else:
            source = f"this checkout: {local_sha[:8]} (edited {status['daemon_local_mtime']})"
        if src_sha is None:
            on_board = "source on the board: none"
        elif src_sha == local_sha:
            on_board = "source on the board: same"
        else:
            on_board = f"source on the board: {src_sha[:8]} (differs)"
        compiler = "g++ on the board: yes" if status["daemon_has_gxx"] else "g++ on the board: NO"
        self.daemon_detail_var.set(f"{source}   |   {on_board}   |   {compiler}")

    def log_note_once(self, message):
        if getattr(self, "_note_logged", None) == message:
            return
        self._note_logged = message
        self.log(message)

    def _refresh_status_async(self, on_done=None):
        """Fetches get_all_status() in the background and applies it -
        used both standalone (after connecting) and chained after every
        action's own work, so status is always re-fetched fresh rather
        than guessed at from the action that just ran."""
        def work():
            try:
                status = self.conn.get_all_status(log=self.log)
            except Exception as exc:
                self.root.after(0, lambda exc=exc: self.log(f"status refresh failed: {exc}"))
                return
            def apply():
                self._apply_status(status)
                if on_done:
                    on_done()
            self.root.after(0, apply)
        threading.Thread(target=work, daemon=True).start()

    def on_refresh_status(self):
        if not self.conn:
            return
        self.set_controls_enabled(False)
        self.log("refreshing status...")
        self._refresh_status_async(on_done=lambda: self.set_controls_enabled(True))

    def on_connect(self):
        ip = self.ip_var.get().strip()
        user = self.user_var.get().strip()
        password = self.pass_var.get()
        if not ip:
            messagebox.showerror("rptile2 installer", "Enter the board's IP address first.")
            return
        self.connect_btn.configure(state="disabled")
        self.install_status_var.set("Connecting...")
        self.conn_status_var.set("status: connecting...")

        def work():
            try:
                conn = BoardConnection(ip, user, password)
                status = conn.get_all_status()
            except Exception as exc:
                self.root.after(0, lambda exc=exc: self._connect_failed(exc))
                return
            self.root.after(0, lambda: self._connect_succeeded(conn, status))

        threading.Thread(target=work, daemon=True).start()

    def _connect_failed(self, exc):
        self.connect_btn.configure(state="normal")
        self.install_status_var.set("Not connected")
        self.conn_status_var.set("status: not connected")
        self.log(f"connection failed: {exc}")
        messagebox.showerror("rptile2 installer", f"Could not connect: {exc}")

    def _connect_succeeded(self, conn, status):
        self.conn = conn
        self.connect_btn.configure(state="normal")
        self.log("connected")
        self.conn_status_var.set("status: connected")
        save_last_ip(self.ip_var.get().strip())
        self._apply_status(status)
        self.set_controls_enabled(True)

    def _run_action(self, description, action_fn):
        """Common pattern for every button below: disable controls, run
        action_fn(log=self.log) in a background thread, refresh full
        status on success, show an error dialog (without crashing on a
        deleted exception-variable closure) on failure."""
        self.set_controls_enabled(False)
        self.log(f"{description}...")

        def work():
            try:
                action_fn()
            except Exception as exc:
                self.root.after(0, lambda exc=exc: self._action_failed(description, exc))
                return
            self._refresh_status_async(on_done=lambda: self.set_controls_enabled(True))

        threading.Thread(target=work, daemon=True).start()

    def _action_failed(self, description, exc):
        self.log(f"{description} failed: {exc}")
        messagebox.showerror("rptile2 installer", f"{description.capitalize()} failed: {exc}")
        self.set_controls_enabled(True)
        self._refresh_status_async()      # the radio buttons must show what the board is now, not what was tried

    def on_install(self):
        if not self.conn:
            return
        self._run_action("installing board service (full - includes wheels)",
                          lambda: self.conn.install(log=self.log))

    def on_update(self):
        if not self.conn:
            return
        self._run_action("updating board service (code only)",
                          lambda: self.conn.update(log=self.log))

    def on_toggle_running(self):
        if not self.conn:
            return
        want_running = self.running_btn.cget("text") == "Start"
        self._run_action(
            "starting service" if want_running else "stopping service",
            lambda: self.conn.set_service_running(want_running, log=self.log))

    def on_show_service_log(self):
        if not self.conn:
            return
        try:
            lines = max(1, min(5000, int(self.log_lines_var.get())))
        except ValueError:
            lines = 100
        self._run_action(f"reading the last {lines} lines of the service log",
                          lambda: self.conn.service_log(lines, log=self.log))

    def on_toggle_nginx(self):
        if not self.conn:
            return
        want_running = self.nginx_btn.cget("text") == "Start"
        self._run_action(
            "starting nginx" if want_running else "stopping nginx",
            lambda: self.conn.set_nginx_running(want_running, log=self.log))

    def on_upload_bitstream(self):
        if not self.conn:
            return
        name = self._build_by_label.get(self.bitstream_var.get())
        if not name:
            messagebox.showerror("rptile2 installer", "No build selected/available - run the VS Code task \"FPGA: Build\" (step all) first.")
            return
        self._run_action(f"uploading build {name}",
                          lambda: self.conn.upload_build(name, log=self.log))

    def on_upload_daemon_source(self):
        if not self.conn:
            return
        self._run_action("uploading the capture daemon source",
                          lambda: self.conn.upload_daemon_source(log=self.log))

    def on_build_daemon(self):
        if not self.conn:
            return
        self._run_action("building the capture daemon on the board",
                          lambda: self.conn.build_daemon(log=self.log))

    def on_reload_bitstream(self):
        if not self.conn:
            return
        self._run_action("reloading bitstream into the FPGA",
                          lambda: self.conn.reload_bitstream(log=self.log))

    def on_startup_mode_change(self):
        if not self.conn:
            return
        mode = self.startup_mode_var.get()
        self._run_action(f"setting startup mode to {mode}",
                          lambda: self.conn.set_startup_mode(mode, log=self.log))

    def on_autoload_change(self):
        if not self.conn:
            return
        want_autoload = self.autoload_var.get()
        self._run_action(f"{'enabling' if want_autoload else 'disabling'} bitstream autoload",
                          lambda: self.conn.set_autoload(want_autoload, log=self.log))

    def _selected_build_name(self):
        return self._build_by_label.get(self.bitstream_var.get())

    def _update_start_button(self):
        """The button's text says what it will do with the chosen build; it is disabled in standard mode (there
        is nothing to start there) and while another action runs."""
        status = self._last_status
        if status is None or status["service_active"] != "active" or not status["our_bitstream_active"]:
            text = "Start"
        elif status["loaded_ts"] != self._selected_build_name():
            text = "Load"
        else:
            text = "Reload"
        usable = self._controls_enabled and self.master_mode_var.get() != "standard"
        self.mode_start_btn.configure(text=text, state="normal" if usable else "disabled")

    def on_master_mode_select(self):
        """A click on a Mode radio button switches the board's mode - after a confirmation. Declining puts the
        radio back to the board's real mode."""
        new_mode = self.master_mode_var.get()
        if not self.conn or new_mode == self._board_mode:
            return
        if new_mode == "standard":
            if not messagebox.askyesno(
                    "rptile2 installer",
                    "Deactivate rptile2 mode?\n\nThe board service is stopped and the vendor web UI is started "
                    "again; rptile2 no longer starts at boot. The bitstream in the FPGA is left as it is."):
                self.master_mode_var.set(self._board_mode)
                return
            self._run_action("switching to standard mode",
                              lambda: self.conn.switch_to_standard_mode(log=self.log))
        else:
            name = self._selected_build_name()
            label = self.bitstream_var.get() or "the build already on the board"
            if not messagebox.askyesno(
                    "rptile2 installer",
                    f"Switch to rptile2 mode?\n\nThe vendor web UI is stopped and the board service started with "
                    f"{label} (uploaded and loaded if the board does not have it loaded)."):
                self.master_mode_var.set(self._board_mode)
                return
            self._start_rptile2(name, force_reload=False)

    def on_start(self):
        """The Start / Load / Reload button (rptile2 mode only): runs the selected build and waits until the
        board serves it (see BoardConnection.switch_to_rptile2_mode)."""
        if not self.conn or self.master_mode_var.get() == "standard":
            return
        name = self._selected_build_name()
        if not name:
            messagebox.showerror("rptile2 installer", "No build selected/available - run the VS Code task "
                                 "\"FPGA: Build\" (step all) first.")
            return
        status = self._last_status
        same_loaded = (status is not None and status["our_bitstream_active"] and status["loaded_ts"] == name
                       and status["service_active"] == "active")
        self._start_rptile2(name, force_reload=same_loaded)

    def _start_rptile2(self, name, force_reload):
        want_autoload = self.autoload_var.get()
        self._run_action(f"loading {name or 'the uploaded build'} in rptile2 mode",
                          lambda: self.conn.switch_to_rptile2_mode(want_autoload, name, force_reload,
                                                                   log=self.log))

    def on_apply_dma_reservation(self):
        if not self.conn:
            return
        size_mb = int(self.dma_size_var.get())
        if not messagebox.askyesno(
            "rptile2 installer",
            f"Resize the scope's reserved DMA memory to {size_mb} MB and reboot the board now?\n\n"
            "This only edits boot configuration (no image/filesystem changes) but the new size "
            "doesn't take effect until the reboot completes, and you'll lose the SSH/board-service "
            "connection for a bit while it comes back up.",
        ):
            return
        # Deliberately not _run_action - that helper always re-queries board
        # status on success, which would either hang or race the board
        # actually going down; reboot() itself doesn't wait for that anyway
        # (see its own docstring), so just log and let the user hit
        # "Refresh status" once it's back.
        self.set_controls_enabled(False)
        self.log(f"resizing DMA reservation to {size_mb} MB...")

        def work():
            try:
                self.conn.set_dma_reservation_mb(size_mb, log=self.log)
                self.conn.reboot(log=self.log)
            except Exception as exc:
                self.root.after(0, lambda exc=exc: self._action_failed("resizing DMA reservation", exc))
                return
            self.log("reboot sent - wait ~30s, then click \"Refresh status\" to reconnect.")
            self.root.after(0, lambda: self.set_controls_enabled(True))

        threading.Thread(target=work, daemon=True).start()


def main():
    root = tk.Tk()
    #get folder of this file and join with the icon file name
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rptile2.ico")
    root.iconbitmap(icon_path)
    InstallerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
