"""Oscilloscope/recorder convenience API - acquisition config, arming the
capture-daemon subprocess for the time-critical wait/ack sequence, reading
captured samples straight off the mmap'd DMA region, and a live-preview
WebSocket feed - on top of the generic regmap-driven register endpoints in
main.py.

"Level 3" composite functions on top of "level 2" typed register access
(generated/oscilloscope.py's `regs`/generated/router.py's `router_regs`),
same split as modules/asg.py.

Architecture (see rptile2/Scope module.md for the full derivation):
- board-service owns every register write that isn't time-critical:
  channel routing (router.sel_scope_chN), ramp_en, dec_factor, trig_mask/
  pre/post_samp, dma_buf_size, dma_dst_addr1/2_chN.
- board-service also owns reading captured samples back out - it mmaps the
  reserved DMA region itself (numpy, read-only), zero-copy, straight off
  the same physical addresses it just programmed.
- capture-daemon (board-service/capture-daemon/) owns exactly the part
  that can't tolerate Python/GIL scheduling jitter: arm (dma_ctrl RESET ->
  STRT|MODE_NORM -> event_ctrl start|trig) and the interrupt-driven ping-
  pong ack loop, atomically in one process (see main.cpp's own header
  comment for why arm+wait can't be split across the board-service/daemon
  process boundary). One subprocess run per capture - no persistent daemon
  process or control socket yet, since captures are short and discrete
  (live preview is just this loop called repeatedly, not continuous
  streaming - see Scope module.md's "large file" postponement).

Channel activation: a channel is "active" iff the router has something
other than 'none' routed into its sel_scope_chN - matching the vendor's
own per-channel bandwidth handling (a disabled channel gets no DMA address,
no buffer-pool allocation) and the user's own explicit framing ("not
routing a signal to a channel should disable it"). A manual 1/2/4-channel
preset override is a deliberately deferred follow-up (lower priority than
live preview) - arm_capture's `channels` param is already the hook for it,
just not exposed as a persisted GUI setting yet.
"""
import asyncio
import json
import math
import mmap
import os
import re
import signal
import struct
import tempfile
import time
from typing import Literal

import numpy as np
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import trigger_bus
from generated.oscilloscope import regs
from generated.router import regs as router_regs
from gui_action import gui_action

router = APIRouter(prefix="/api/scope", tags=["scope"])

_MOCK = os.environ.get("RPTILE2_MOCK_HW") == "1"

# Fixed, not derived from __file__: capture-daemon/ is a SIBLING of
# board-service/ under the install root (/opt/rptile2/{board-service,
# capture-daemon}/, matching installer.py's REMOTE_INSTALL_DIR and how
# this was actually built/deployed on-board), not nested inside it - a
# relative-to-this-file path would be wrong by construction.
DAEMON_PATH = "/opt/rptile2/capture-daemon/bin/capture_daemon"
RESERVED_MEM_REG_PATH = "/sys/firmware/devicetree/base/reserved-memory/buffer@2000000_b/reg"

ADC_CLK_HZ = 125_000_000
BYTES_PER_SAMPLE = 2  # 16-bit samples (shift_8bit left off)
NUM_CHANNELS = 4

# The shared trigger-bus source a capture waits on, selected once for the
# whole capture, not per-channel - there is only one hardware trig_mask
# register now (not one per channel), so every active channel is triggered
# by the identical bus signal by construction, not by convention.
#
# "immediate" is not a separate hardware mechanism - it reuses bit 7
# (sw_scope, this module's own sw_trig bit): _configure() sets trig_mask to
# that bit whenever "immediate" is selected, and _run_daemon's
# immediate_trigger=True tells capture-daemon to pulse sw_trig itself right
# after arming, so the capture starts as soon as armed, same as every
# capture behaved before per-source trigger selection existed. Selecting
# "sw_scope" explicitly behaves identically to "immediate" except the pulse
# has to be sent some other way (e.g. the /sw-trigger endpoint below, or
# another module's own trigger-bus bit) instead of being forced automatically.
TRIGGER_SOURCES = {"immediate": None, **trigger_bus.BIT_BY_NAME}   # bit table: trigger_bus.py
SW_SCOPE_TRIG_BIT = TRIGGER_SOURCES["sw_scope"]  # bit 7 - see sw_trig's own regmap description

# In-memory only - resets to "immediate" on every board-service restart,
# same as every capture behaved before this feature existed. Not threaded
# through persistence.py: that module persists hardware register values,
# and this is a software-level selection that gets re-applied to the
# (single, shared) trig_mask register on every _configure() call rather
# than being a register value itself.
_trigger_source = "immediate"

# See _configure's own comment - a small fixed headroom added on top of
# trig_post_samp's exact sample budget, one AXI burst (64 samples at this
# module's 16-beat/64-bit AXI config) times a few.
TRIG_POST_SAMP_MARGIN = 256

# A capture of several chunks per channel needs the capture daemon (a userspace process) to free each buffer
# before the hardware has filled the one after it: the samples that arrive meanwhile are lost (the daemon's
# buf1_lost/buf2_lost counters). An 8 KB chunk is full after 33 us, which that loop cannot keep up with
# (measured on the board, 2026-11-26, decision in Plan.md), so a multi-chunk capture is refused when one chunk
# takes less than this to fill. A single chunk has no such limit. Lower it only after measuring the daemon's
# real turnaround on the board.
MIN_MULTI_CHUNK_SECONDS = 500e-6

# The DMA writes in AXI bursts of 128 bytes (64 samples). A chunk whose size is not a multiple of that ends in the
# middle of a burst: the hardware completes the burst anyway, and the part beyond the chunk lands in whatever
# follows (the next channel's first chunk, or the other buffer), corrupting samples there. Measured on the board
# (2026-11-26): 2 chunks of 131120 bytes x 4 channels gave a wrong sample near the end of channels 1 and 2, while
# 131072 was clean. A single chunk is safe at any size (what follows it is its own unused second buffer).
AXI_BURST_BYTES = 128

# trig_post_samp, the register that stops the sample source, is 24 bits wide and holds (samples - 1): a capture is at
# most 2**24 samples per channel (16.78 M = 134 ms at full rate), margin included. A larger value is silently
# truncated by the hardware, the source stops early and the daemon times out waiting for the last buffer (seen on the
# board, 2026-11-26: 120 ms fine, 140 ms and 200 ms timed out). The slack of 256 covers rounding the chunks up to whole
# DMA bursts (at most 63 samples per chunk, and at most 2 chunks fit below this limit).
TRIG_POST_SAMP_BITS = 24
MAX_SAMPLES_PER_CHANNEL = (1 << TRIG_POST_SAMP_BITS) - TRIG_POST_SAMP_MARGIN - 256

# dma_buf_size's hardware field is only 24 bits wide (rp_dma_s2mm_ctrl.v) -
# writing exactly 16*1024*1024 silently truncates to 0, firing the buffer-
# full comparator after a single 128-byte AXI burst (see Scope module.md).
# This is the confirmed-safe max, 128 bytes under that boundary.
CHUNK_BYTES_MAX = 16 * 1024 * 1024 - 128

# First-cut live-preview defaults (GUI: ScopeTab.vue) - 4096 raw samples/
# channel sent per frame, no further software decimation (dec_factor is the
# user-facing control, applied in hardware).
#
# preview_ws requests chunks_per_channel=1 (2026-08-26) - a genuine single-
# buffer capture, not "fill two and discard one": trig_post_samp is sized
# to stop the sample source after exactly PREVIEW_SAMPLES_PER_CHANNEL
# samples, so the daemon's second (hardware-mandated, see main.cpp's own
# addr_slots comment) physical buffer never receives any real data at all,
# rather than filling it and throwing it away. This replaced an earlier
# same-day version that *did* fill two buffers and keep only the second -
# that worked (each buffer alone is clean; a real, measured sample-loss
# discontinuity only ever showed up at the seam between two concatenated
# buffers, see Scope module.md's 2026-08-26 entries) but spent real
# acquisition time on a buffer nobody was going to look at, for no reason
# once trig_post_samp can just stop the source before it's ever needed.
PREVIEW_SAMPLES_PER_CHANNEL = 4096
PREVIEW_CHUNK_BYTES = PREVIEW_SAMPLES_PER_CHANNEL * BYTES_PER_SAMPLE
PREVIEW_RATE_HZ = 10


class ScopeError(HTTPException):
    def __init__(self, detail):
        super().__init__(status_code=503, detail=detail)


def _reservation_info():
    """Reads the reserved-memory node fresh every call, not cached - it's
    one small sysfs read, and staying live-by-construction (never stale
    after an installer-driven resize + reboot) was the whole point of
    reading it from the device tree instead of a config file (Plan.md
    decision #10, Scope module.md's "Reserved-memory discovery")."""
    if _MOCK:
        return 0x02000000, 128 * 1024 * 1024
    try:
        with open(RESERVED_MEM_REG_PATH, "rb") as f:
            raw = f.read(8)
    except OSError as exc:
        raise ScopeError(f"cannot read reserved-memory node: {exc}")
    if len(raw) != 8:
        raise ScopeError("short read on reserved-memory reg node")
    addr, size = struct.unpack(">II", raw)
    return addr, size


def _channel_sources():
    """This capture's router source name per channel ('none' if unrouted) -
    shared by _active_channels (below) and the /active-channels endpoint's
    own GUI-facing `sources` field, so the frontend can label each channel
    by what's actually routed there instead of a bare channel number."""
    return {
        0: router_regs.sel_scope_ch0,
        1: router_regs.sel_scope_ch1,
        2: router_regs.sel_scope_ch2,
        3: router_regs.sel_scope_ch3,
    }


def _active_channels():
    """Channels whose router source isn't 'none'. See file header - this
    is the "unrouted channel behaves as disabled" behavior, independent of
    any future manual on/off toggle."""
    sources = _channel_sources()
    return [ch for ch in range(NUM_CHANNELS) if sources[ch] != "none"]


def _compute_layout(channels, chunk_bytes, chunks_per_channel):
    """Deterministic buffer layout, reproducing capture-daemon's own
    chunkAddr math exactly (main.cpp) - each channel gets a pool of
    addr_slots chunks, back to back starting at the reservation's base
    address, in `channels` order (channel_pos = index into `channels`, NOT
    the physical channel number - same as the daemon's own --channels list
    ordering). Pure function of (reservation, channels, chunk_bytes,
    chunks_per_channel) so arming and read-back always agree on addresses
    without passing them around separately.

    addr_slots (2026-08-26) is at least 2, even when chunks_per_channel is
    1 - matching main.cpp's own addr_slots exactly (see its comment on
    main() for why: hardware's ping-pong always swaps to a second physical
    buffer address the moment the first fills, whether or not any more
    real samples are coming, so that second address has to be genuinely
    distinct or the daemon's own completion check never fires). Only the
    first `chunks_per_channel` addresses are real/returned here - the
    trailing one(s) needed purely for addr_slots are never read back."""
    base, size = _reservation_info()
    addr_slots = max(chunks_per_channel, 2)
    pool_bytes = addr_slots * chunk_bytes
    needed = len(channels) * pool_bytes
    if needed > size:
        raise HTTPException(
            status_code=400,
            detail=f"requested layout needs {needed} bytes, reservation is only {size} bytes",
        )
    layout = {}
    for i, ch in enumerate(channels):
        channel_base = base + i * pool_bytes
        layout[ch] = [channel_base + k * chunk_bytes for k in range(chunks_per_channel)]
    return layout


def _configure(channels, chunk_bytes, chunks_per_channel, dec_factor, ramp_test):
    """Every register write that isn't time-critical - see file header.
    Must complete before the daemon is spawned; the daemon itself owns
    dma_ctrl/acq_ctrl/dma_sts, the per-channel status registers,
    dma_dst_addr1/2_chN, and chan_ctrl.en_chN - all reprogrammed/written
    itself from --channels/--base-addr/--chunk-bytes at the start of every
    run (read-modify-write for chan_ctrl.en_chN, since that register also
    carries ramp_chN/trig_edge_chN - see capture-daemon's own comment), so
    writing them here first would just be overwritten a moment later.
    Board-service still owns dma_buf_size (the HW buffer-full comparator
    the daemon doesn't touch), trig_post_samp, and trig_mask."""
    layout = _compute_layout(channels, chunk_bytes, chunks_per_channel)

    regs.dma_buf_size = chunk_bytes
    # trig_mask is ONE shared register (not per-channel) - every active
    # channel is triggered by the identical bus signal by construction, not
    # by convention (see TRIGGER_SOURCES' own comment). "immediate" reuses
    # bit 7 (sw_scope/this module's own sw_trig bit): capture-daemon pulses
    # sw_trig itself right after arming whenever immediate_trigger=True
    # (_run_daemon, below), which only actually fires the acquisition
    # because trig_mask already includes that same bit here.
    trig_bit = TRIGGER_SOURCES.get(_trigger_source)
    regs.trig_mask = 1 << (SW_SCOPE_TRIG_BIT if trig_bit is None else trig_bit)
    for ch in range(NUM_CHANNELS):
        setattr(regs, f"ramp_ch{ch}", ramp_test and ch in channels)
    regs.dec_factor = dec_factor
    regs.avg_en = False
    regs.shift_8bit = False

    samples_per_chunk = chunk_bytes // BYTES_PER_SAMPLE
    # +TRIG_POST_SAMP_MARGIN: a request sized to the exact number of
    # samples needed occasionally left the daemon waiting on a timeout for
    # the final buffer's own completion to register - some small
    # discrepancy between osc_acquire's own post-trigger counter and the
    # DMA controller's own buffer-full detection right at the exact
    # boundary, not fully root-caused. A modest fixed margin (one AXI
    # burst's worth, times a few) gives the last buffer's completion
    # detection genuine trailing samples to trigger on unambiguously,
    # without being a meaningful fraction of any real capture size.
    #
    # trig_post_samp holds the sample count MINUS ONE (regmap's own
    # documented semantics - the hardware compares against this value
    # directly, without a subtractor), so the -1 below is not part of the
    # margin, it's the register's own encoding.
    total_samples = samples_per_chunk * chunks_per_channel + TRIG_POST_SAMP_MARGIN
    regs.trig_post_samp = total_samples - 1
    return layout


def _run_daemon(channels, base_addr, chunk_bytes, chunks_per_channel, timeout_s, immediate_trigger=True):
    """Spawns the capture-daemon subprocess, which does the actual arm +
    wait-for-interrupt + ack sequence (see file header for why that has to
    be atomic in the daemon's own process, not split from _configure
    above). Parses its one JSON report line.

    os.posix_spawn(), not subprocess.run() - confirmed empirically (2026-
    09-23 investigation) that subprocess.run()'s heavier PIPE-plus-thread
    setup measurably increases the daemon's own process-startup latency,
    enough to matter: for small chunk_bytes the DMA controller's two
    buffer-completion interrupts can land under ~100us apart, and if the
    daemon isn't back inside its blocking waitForInterrupt() by then, the
    second one is missed and the daemon sits until its own internal
    timeout. Repeated, deterministic (4/4) failures via subprocess.run()
    on a config that a raw shell exec of the identical binary+args passed
    4/4 - switching to posix_spawn measurably reduced (did not fully
    eliminate - this is a genuine hardware-level timing margin, not purely
    a software one) the miss rate in the same testing. stdout/stderr are
    captured via plain temp files, not PIPEs - avoids subprocess.run()'s
    dual-stream capture machinery entirely, not just its higher-level API.

    Manually polls os.waitpid(..., WNOHANG) for the timeout instead of
    signal.alarm() - this runs inside a worker thread when called from the
    live-preview path (asyncio.to_thread), and SIGALRM is only ever
    delivered to a process's main thread in CPython, so an alarm-based
    timeout would silently never fire there.

    immediate_trigger=False tells the daemon to skip forcing event_ctrl's
    start|trig bits and instead rely purely on the trig_mask_chN/
    start_mask_chN _configure() already programmed - set whenever
    _trigger_source isn't "immediate" (see TRIGGER_SOURCES)."""
    if _MOCK:
        return {
            "ok": True,
            "error": None,
            "interrupts_seen": 2 * chunks_per_channel,
            "channels": {
                str(ch): {"curr_wp": 0, "buf1_lost": 0, "buf2_lost": 0, "completed_chunks": chunks_per_channel,
                          "chunks_per_channel": chunks_per_channel}
                for ch in channels
            },
        }
    if not os.path.isfile(DAEMON_PATH):
        raise ScopeError(f"capture-daemon binary not found at {DAEMON_PATH} - build it first (see its own README)")

    argv = [DAEMON_PATH,
            "--channels", ",".join(str(c) for c in channels),
            "--base-addr", hex(base_addr),
            "--chunk-bytes", str(chunk_bytes),
            "--chunks-per-channel", str(chunks_per_channel),
            "--timeout-ms", str(int(timeout_s * 1000)),
            "--immediate-trigger", "1" if immediate_trigger else "0"]

    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        pid = os.posix_spawn(DAEMON_PATH, argv, os.environ, file_actions=[
            (os.POSIX_SPAWN_DUP2, out_f.fileno(), 1),
            (os.POSIX_SPAWN_DUP2, err_f.fileno(), 2),
        ])

        # +2s margin beyond the daemon's own internal --timeout-ms deadline,
        # same margin subprocess.run()'s own timeout= used - this outer
        # watchdog only exists for a daemon that's truly wedged (hung past
        # its own internal timeout too), not the ordinary "reported timeout
        # and exited cleanly" case.
        deadline = time.monotonic() + timeout_s + 2
        exit_status = None
        while True:
            done_pid, status = os.waitpid(pid, os.WNOHANG)
            if done_pid == pid:
                exit_status = status
                break
            if time.monotonic() >= deadline:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                raise ScopeError("capture-daemon did not exit (hung past its own timeout)")
            time.sleep(0.002)

        out_f.seek(0)
        stdout = out_f.read().decode()
        err_f.seek(0)
        stderr = err_f.read().decode()

    if not stdout.strip():
        raise ScopeError(f"capture-daemon produced no output (exit status {exit_status}): {stderr.strip()}")
    try:
        result = json.loads(stdout.strip().splitlines()[-1])
    except json.JSONDecodeError:
        raise ScopeError(f"capture-daemon produced unparseable output: {stdout!r}")
    return result


def _read_capture(layout, chunk_bytes, chunks_per_channel):
    """Reads every real chunk (see _compute_layout) for every channel in
    `layout` straight off the reserved DMA region (numpy, read-only mmap,
    zero-copy) and concatenates each channel's chunks into one array. Real
    hardware only - mock mode returns a synthetic ramp so the WS/download
    plumbing is exercisable without a board."""
    samples_per_chunk = chunk_bytes // BYTES_PER_SAMPLE
    if _MOCK:
        return {
            ch: np.concatenate([np.arange(samples_per_chunk, dtype=np.int16) for _ in range(chunks_per_channel)])
            for ch in layout
        }

    base, size = _reservation_info()
    span = max(addr + chunk_bytes for addrs in layout.values() for addr in addrs) - base
    span = min(span, size)
    fd = os.open("/dev/mem", os.O_RDONLY | os.O_SYNC)
    try:
        mm = mmap.mmap(fd, span, mmap.MAP_SHARED, mmap.PROT_READ, offset=base)
        try:
            out = {}
            for ch, addrs in layout.items():
                # .copy() immediately on each frombuffer view, not deferred
                # until after concatenate - an uncopied view holds a live
                # buffer-protocol export on `mm`, and mm.close() below
                # raises BufferError if any such export is still alive
                # (confirmed the hard way on real hardware).
                bufs = [
                    np.frombuffer(mm, dtype="<i2", count=samples_per_chunk, offset=addr - base).copy()
                    for addr in addrs
                ]
                out[ch] = np.concatenate(bufs)
            return out
        finally:
            mm.close()
    finally:
        os.close(fd)


def check_chunking(chunk_bytes, chunks_per_channel, dec_factor):
    """Refuses a multi-chunk capture whose chunks are too short for the capture daemon (see
    MIN_MULTI_CHUNK_SECONDS). HTTP 400 with the numbers the caller needs to fix the request."""
    if chunks_per_channel < 2:
        return
    if chunk_bytes % AXI_BURST_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"chunk_bytes must be a multiple of {AXI_BURST_BYTES} (the DMA burst size) for a capture of "
                   f"{chunks_per_channel} chunks; {chunk_bytes} is not (nearest: "
                   f"{chunk_bytes // AXI_BURST_BYTES * AXI_BURST_BYTES} or "
                   f"{(chunk_bytes // AXI_BURST_BYTES + 1) * AXI_BURST_BYTES}).")
    chunk_seconds = (chunk_bytes // BYTES_PER_SAMPLE) * max(dec_factor, 1) / ADC_CLK_HZ
    if chunk_seconds < MIN_MULTI_CHUNK_SECONDS:
        min_bytes = math.ceil(MIN_MULTI_CHUNK_SECONDS * ADC_CLK_HZ / max(dec_factor, 1)) * BYTES_PER_SAMPLE
        raise HTTPException(
            status_code=400,
            detail=f"chunks of {chunk_bytes} bytes fill in {chunk_seconds * 1e6:.0f} us at this decimation - too "
                   f"short for a capture of {chunks_per_channel} chunks (the capture daemon cannot free a buffer "
                   f"in time and samples would be lost). Use at least {min_bytes} bytes per chunk "
                   f"(at decimation {dec_factor}) or a single chunk.")


def check_sample_budget(chunk_bytes, chunks_per_channel, dec_factor):
    """Refuses a capture longer than trig_post_samp can count (see MAX_SAMPLES_PER_CHANNEL). HTTP 400, with the
    longest duration at this decimation."""
    samples = (chunk_bytes // BYTES_PER_SAMPLE) * chunks_per_channel
    if samples + TRIG_POST_SAMP_MARGIN > (1 << TRIG_POST_SAMP_BITS):
        max_s = MAX_SAMPLES_PER_CHANNEL * max(dec_factor, 1) / ADC_CLK_HZ
        raise HTTPException(
            status_code=400,
            detail=f"{samples} samples per channel is more than the hardware can count "
                   f"({MAX_SAMPLES_PER_CHANNEL}); at decimation {dec_factor} a capture can last at most "
                   f"{max_s:.3f} s.")


def arm_and_capture(channels=None, chunk_bytes=PREVIEW_CHUNK_BYTES, chunks_per_channel=1, dec_factor=1,
                     ramp_test=False, timeout_s=5.0):
    """Shared by the REST endpoint below, the live-preview WS loop, and the
    long-capture download endpoint: configure -> spawn daemon -> read
    samples back. Raises ScopeError / HTTPException on any failure rather
    than returning a partial result."""
    if channels is None:
        channels = _active_channels()
    if not channels:
        raise HTTPException(status_code=400,
                             detail="no active channels - route something to sel_scope_chN in the Router tab first")

    check_chunking(chunk_bytes, chunks_per_channel, dec_factor)
    check_sample_budget(chunk_bytes, chunks_per_channel, dec_factor)

    base_addr, _size = _reservation_info()
    layout = _configure(channels, chunk_bytes, chunks_per_channel, dec_factor, ramp_test)
    daemon_result = _run_daemon(channels, base_addr, chunk_bytes, chunks_per_channel, timeout_s,
                                 immediate_trigger=(_trigger_source == "immediate"))
    if not daemon_result.get("ok"):
        raise ScopeError(f"capture-daemon reported failure: {daemon_result.get('error')}")

    # Samples the hardware had to drop because no buffer was free. The margin samples after the last chunk are
    # dropped on purpose (the daemon leaves the last buffers unacknowledged), so only the excess is a loss.
    lost = {}
    for ch_key, info in daemon_result.get("channels", {}).items():
        excess = info.get("buf1_lost", 0) + info.get("buf2_lost", 0) - TRIG_POST_SAMP_MARGIN
        if excess > 0:
            lost[ch_key] = excess
    if lost:
        daemon_result.setdefault("warnings", []).append(
            f"samples were lost in channel(s) {', '.join(sorted(lost))} (up to {max(lost.values())} per channel): "
            "the DMA had no free buffer - use larger chunks or fewer channels")

    samples = _read_capture(layout, chunk_bytes, chunks_per_channel)
    return channels, daemon_result, samples


@router.post("/capture")
@gui_action("Capture", doc="Arm and run one capture on whichever channels are currently routed, returning raw samples for every active channel.")
def capture(chunk_bytes: int = PREVIEW_CHUNK_BYTES, chunks_per_channel: int = 1, dec_factor: int = 1,
            ramp_test: bool = False):
    channels, daemon_result, samples = arm_and_capture(
        chunk_bytes=chunk_bytes, chunks_per_channel=chunks_per_channel, dec_factor=dec_factor, ramp_test=ramp_test,
    )
    return {
        "channels": channels,
        "sample_rate_hz": ADC_CLK_HZ / max(dec_factor, 1),
        "daemon": daemon_result,
        "samples": {ch: samples[ch].tolist() for ch in channels},
    }


@router.get("/active-channels")
def active_channels():
    """What the live-preview loop / capture would use right now, without
    actually running one - lets the GUI show "no channels routed" before
    the user hits Capture. `sources` covers all 4 channels (not just the
    active ones) so the GUI can label an unrouted channel too, not just
    hide/grey it."""
    sources = _channel_sources()
    return {"channels": [ch for ch in range(NUM_CHANNELS) if sources[ch] != "none"], "sources": sources}


# ch0/ch1 keep the full divider-based averaging decimator (osc_decimator.v's
# own ENABLE_DIVIDER=1) and their own level comparator publishing onto the
# shared trigger bus (trig_low_level_chN/trig_high_level_chN/
# chan_ctrl.trig_edge_chN); ch2/ch3 have neither (ENABLE_DIVIDER=0, no
# comparator - those registers don't exist in the regmap at all for ch2/ch3,
# see regmap/oscilloscope.toml's own header). This is a fixed hardware
# split, not a per-capture setting.
CHANNEL_HAS_DIVIDER = {0: True, 1: True, 2: False, 3: False}
CHANNEL_HAS_TRIGGER = {0: True, 1: True, 2: False, 3: False}
TriggerLevelChannel = Literal["ch0", "ch1"]


@router.get("/channel-capabilities")
def channel_capabilities():
    """Static per-channel hardware capability map, so the GUI can hide/
    disable the averaging-enable and trigger-level controls for ch2/ch3
    instead of hardcoding the ch0/ch1-vs-ch2/ch3 split a second time."""
    return {
        str(ch): {"has_divider": CHANNEL_HAS_DIVIDER[ch], "has_trigger": CHANNEL_HAS_TRIGGER[ch]}
        for ch in range(NUM_CHANNELS)
    }


class TriggerLevelConfig(BaseModel):
    low: float | None = None  # +-1.0 = full scale, signed Q1.15 - see trig_low_level_chN's own doc
    high: float | None = None  # +-1.0 = full scale
    trig_edge: bool | None = None  # chan_ctrl.trig_edge_chN's own raw bit - see osc_top.v/osc_regs.sv for which edge this selects


@router.post("/{channel}/trigger-level")
def set_trigger_level(channel: TriggerLevelChannel, body: TriggerLevelConfig):
    if body.low is not None:
        setattr(regs, f"trig_low_level_{channel}", body.low)
    if body.high is not None:
        setattr(regs, f"trig_high_level_{channel}", body.high)
    if body.trig_edge is not None:
        setattr(regs, f"trig_edge_{channel}", body.trig_edge)
    return get_trigger_level(channel)


@router.get("/{channel}/trigger-level")
def get_trigger_level(channel: TriggerLevelChannel):
    return {
        "channel": channel,
        "low": getattr(regs, f"trig_low_level_{channel}"),
        "high": getattr(regs, f"trig_high_level_{channel}"),
        "trig_edge": getattr(regs, f"trig_edge_{channel}"),
    }


@router.post("/sw-trigger")
@gui_action("Pulse SW Trigger", doc="Publish a one-cycle pulse on this module's own dedicated shared-trigger-bus bit (bit 7, 'sw_scope' in TRIGGER_SOURCES). Only fires a waiting acquisition if trig_mask currently includes that bit - true automatically whenever the trigger source is 'immediate' or 'sw_scope' (see set_trigger_source/_configure), a no-op otherwise. Exposed as the raw primitive other modules' own trigger-bus work (e.g. ASG's /api/asg/sw-trigger) can be tested/used against, and for manually firing a capture that's already armed and waiting.")
def pulse_scope_sw_trigger():
    regs.sw_trig = True
    return {"triggered": True}


@router.get("/trigger-source")
def get_trigger_source():
    """Currently selected shared trigger source (see TRIGGER_SOURCES) plus
    the full list of valid names, so the GUI's dropdown doesn't need to
    hardcode them separately."""
    return {"source": _trigger_source, "available": list(TRIGGER_SOURCES.keys())}


@router.post("/trigger-source")
@gui_action("Set Trigger Source", doc="Select which shared-trigger-bus source the next capture waits on - applied identically to every active channel (there is only one, shared trig_mask register) on the next _configure() call (arm_and_capture/preview/long-capture download all go through it), not retroactively to a capture already in flight. 'immediate' (the default) reuses bit 7 (sw_scope) and has capture-daemon pulse it automatically right after arming, so the capture starts as soon as armed - matching every capture's behavior before per-source trigger selection existed.")
def set_trigger_source(source: str):
    global _trigger_source
    if source not in TRIGGER_SOURCES:
        raise HTTPException(status_code=400,
                             detail=f"unknown trigger source {source!r} - valid: {list(TRIGGER_SOURCES)}")
    _trigger_source = source
    return {"source": _trigger_source}


def _plan_chunking(total_bytes):
    """Picks (chunk_bytes, chunks_per_channel) for a requested total-per-channel capture size: ONE chunk when it
    fits in a hardware buffer (CHUNK_BYTES_MAX, ~16 MB), otherwise as few, equally large chunks as possible.
    Every extra chunk is a buffer hand-over between hardware and the capture daemon, so there is no reason to
    split a capture that fits in one. Chunks of a split capture are at least ~8 MB, far above
    MIN_MULTI_CHUNK_SECONDS, and a whole number of DMA bursts (AXI_BURST_BYTES) - the capture may therefore be a
    few samples longer than asked; the download trims it."""
    total_bytes = max(total_bytes, BYTES_PER_SAMPLE)
    chunks_per_channel = max(1, -(-total_bytes // CHUNK_BYTES_MAX))  # ceil division
    chunk_bytes = -(-total_bytes // chunks_per_channel)
    chunk_bytes += (-chunk_bytes) % BYTES_PER_SAMPLE  # keep sample-aligned, rounding up
    if chunks_per_channel > 1:
        chunk_bytes += (-chunk_bytes) % AXI_BURST_BYTES  # whole DMA bursts (see AXI_BURST_BYTES)
    chunk_bytes = min(max(chunk_bytes, BYTES_PER_SAMPLE), CHUNK_BYTES_MAX)
    return chunk_bytes, chunks_per_channel


def _wav_header(num_channels, sample_rate_hz, total_samples):
    """44-byte standard PCM WAV header (RIFF/WAVE/fmt /data), hand-rolled
    rather than the stdlib `wave` module - see _stream_wav_chunks' own
    docstring for why avoiding `wave`'s internal buffering matters here."""
    sample_rate = round(sample_rate_hz)
    byte_rate = sample_rate * num_channels * BYTES_PER_SAMPLE
    block_align = num_channels * BYTES_PER_SAMPLE
    data_size = total_samples * num_channels * BYTES_PER_SAMPLE
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16, 1, num_channels, sample_rate, byte_rate, block_align, 16,
        b"data", data_size,
    )


def _stream_wav_chunks(layout, chunk_bytes, chunks_per_channel, channels, total_samples):
    """Generator yielding the capture as a sequence of byte strings - the
    WAV header first, then one chunk at a time (interleaved across
    channels, standard WAV frame layout: sample0_ch_a, sample0_ch_b,
    sample1_ch_a, ...), straight off the mmap'd DMA region - instead of
    ever materializing the whole capture (or several redundant copies of
    it, which stacking channels + the stdlib `wave` module's own internal
    buffering both added) in memory at once.

    This board has ~363MB total RAM, with something like 150MB already
    spoken for at idle (board-service itself, the OS, everything else
    running) - a real long capture is tens to a couple hundred MB, and
    materializing even 2-3 redundant full-size copies of one (the old
    approach: read into per-chunk arrays, concatenate into one big array,
    stack channels into another, feed that to `wave.writeframes` which
    copies it *again* into its own io.BytesIO) reliably OOM-killed
    board-service - confirmed the hard way, a 0.3s/75MB single-channel
    capture was enough. Peak memory here is bounded by one chunk_bytes
    (<=CHUNK_BYTES_MAX, ~16MB) times the channel count, regardless of how
    long the overall capture is.

    Chunk k is trimmed to whatever's left of `total_samples` once k-1
    whole chunks have already been counted, in case chunks_per_channel *
    samples_per_chunk overshoots the exact requested duration (the same
    trim the old code did with `samples[:total_samples]` post hoc,
    applied incrementally instead)."""
    samples_per_chunk = chunk_bytes // BYTES_PER_SAMPLE
    remaining = total_samples

    if _MOCK:
        for k in range(chunks_per_channel):
            n = min(samples_per_chunk, remaining)
            if n <= 0:
                break
            remaining -= n
            pieces = [np.arange(n, dtype=np.int16) for _ in channels]
            data = pieces[0] if len(channels) == 1 else np.stack(pieces, axis=-1)
            yield data.tobytes()
        return

    base, size = _reservation_info()
    span = max(addr + chunk_bytes for addrs in layout.values() for addr in addrs) - base
    span = min(span, size)
    fd = os.open("/dev/mem", os.O_RDONLY | os.O_SYNC)
    try:
        mm = mmap.mmap(fd, span, mmap.MAP_SHARED, mmap.PROT_READ, offset=base)
        try:
            for k in range(chunks_per_channel):
                n = min(samples_per_chunk, remaining)
                if n <= 0:
                    break
                remaining -= n
                # Each piece is read straight from the mmap view and
                # converted to independent bytes (via tobytes(), below) well
                # before mm.close() - no view survives past this loop
                # iteration, so the "uncopied view still alive at close()"
                # BufferError _read_capture's own comment warns about
                # doesn't apply here.
                pieces = [
                    np.frombuffer(mm, dtype="<i2", count=n, offset=layout[ch][k] - base) for ch in channels
                ]
                data = pieces[0] if len(channels) == 1 else np.stack(pieces, axis=-1)
                yield data.tobytes()
        finally:
            mm.close()
    finally:
        os.close(fd)


@router.get("/long-capture/capacity")
def long_capture_capacity():
    """Reservation size and the fixed per-chunk ceiling, so the GUI can
    compute "max duration for N channels at this decimation" client-side
    without a round trip per combination it wants to show live feedback
    for."""
    _base, size = _reservation_info()
    return {
        "reservation_bytes": size,
        "chunk_bytes_max": CHUNK_BYTES_MAX,
        "adc_clk_hz": ADC_CLK_HZ,
        "bytes_per_sample": BYTES_PER_SAMPLE,
        # the 24-bit trig_post_samp: no capture can be longer than this many samples per channel
        "max_samples_per_channel": MAX_SAMPLES_PER_CHANNEL,
    }


@router.get("/long-capture/download")
def long_capture_download(duration_s: float, channels: str | None = None, dec_factor: int = 1,
                           ramp_test: bool = False, stamp: str | None = None):
    """Arms and runs a bounded N-chunk capture sized for `duration_s` at
    the given `dec_factor` (auto-picking chunk_bytes/chunks_per_channel via
    _plan_chunking - the caller just names a duration, not chunk mechanics),
    waits for it to complete - this request blocks for roughly `duration_s`,
    there's no async job/progress infra yet (Plan.md Phase 4/5 still has
    that as a follow-up) - and streams the result back as a 16-bit PCM WAV
    file (1/2/4 channels, interleaved), not JSON: a real long capture is far
    too large to embed as a JSON array of numbers, unlike /capture's small-
    preview response. Genuinely streamed (StreamingResponse over
    _stream_wav_chunks, not built in memory first) - see that generator's
    own docstring for why: this board has ~363MB total RAM, and a capture
    anywhere close to the reservation's own size does not fit multiple
    times over alongside everything else already running.

    GET (not POST) specifically so the GUI can trigger it with a plain
    download link/window.open, no fetch+blob dance needed - a real
    hardware-arming side effect riding a GET is unusual but matches this
    module's own existing precedent (housekeeping.py's "Refresh Info",
    also a GET with a real hardware read side effect).

    channel_list's order IS the WAV file's own channel order (see
    _stream_wav_chunks' own np.stack(pieces, axis=-1), in `channels`
    order) - sorted here regardless of what order the caller's `channels`
    query param happened to list them in. ScopeTab.vue's checkbox group
    builds its own channel list in click order, not channel-number order
    (Quasar just appends/removes whatever's toggled), so an unsorted
    passthrough here silently produced a WAV whose channel order matched
    click order instead of channel number - confirmed the actual cause of
    a real "weirdly interleaved channels" report, not a bug in the
    interleaving math itself (that part was always self-consistent)."""
    channel_list = _active_channels() if channels is None else sorted(
        {int(c) for c in channels.split(",") if c != ""}
    )
    if not channel_list:
        raise HTTPException(status_code=400, detail="no channels given/routed")
    if duration_s <= 0:
        raise HTTPException(status_code=400, detail="duration_s must be > 0")

    sample_rate_hz = ADC_CLK_HZ / max(dec_factor, 1)
    total_samples = math.ceil(duration_s * sample_rate_hz)
    chunk_bytes, chunks_per_channel = _plan_chunking(total_samples * BYTES_PER_SAMPLE)
    check_sample_budget(chunk_bytes, chunks_per_channel, dec_factor)

    # Generous, not tight - physical capture time plus daemon/DMA overhead
    # margin. See Scope module.md's 536.87ms/128MB ground-truth number for
    # the physically-correct-duration sanity check this mirrors.
    timeout_s = duration_s * 1.5 + 5.0

    # Configure + run the daemon directly (not arm_and_capture, which also
    # materializes the whole capture via _read_capture - exactly the
    # allocation this streaming path exists to avoid). The mmap'd read
    # itself happens lazily, inside the generator, only as the response
    # actually streams out.
    base_addr, _size = _reservation_info()
    layout = _configure(channel_list, chunk_bytes, chunks_per_channel, dec_factor, ramp_test)
    daemon_result = _run_daemon(channel_list, base_addr, chunk_bytes, chunks_per_channel, timeout_s,
                                 immediate_trigger=(_trigger_source == "immediate"))
    if not daemon_result.get("ok"):
        raise ScopeError(f"capture-daemon reported failure: {daemon_result.get('error')}")

    header = _wav_header(len(channel_list), sample_rate_hz, total_samples)
    content_length = len(header) + total_samples * len(channel_list) * BYTES_PER_SAMPLE

    def body():
        yield header
        yield from _stream_wav_chunks(layout, chunk_bytes, chunks_per_channel, channel_list, total_samples)

    # The board has no battery-backed clock, so its time is whatever it was last set to: the file name takes the
    # caller's own timestamp (YYYYMMDDTHHMMSS, the GUI sends its local time) when one is given.
    if not (stamp and re.fullmatch(r"\d{8}T\d{6}", stamp)):
        stamp = time.strftime("%Y%m%dT%H%M%S")
    filename = f"rptile2_capture_{stamp}.wav"
    return StreamingResponse(
        body(),
        media_type="audio/wav",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(content_length),
            "X-Capture-Daemon-Result": json.dumps(daemon_result),
        },
    )


@router.websocket("/preview")
async def preview_ws(websocket: WebSocket, dec_factor: int = 1, ramp_test: bool = False):
    """Live preview feed: repeatedly arms a capture on whichever channels
    are currently routed and pushes one JSON frame per capture, throttled
    to PREVIEW_RATE_HZ - until the client disconnects. `dec_factor` and
    `ramp_test` are applied in hardware every frame via the normal
    _configure() path - same as the one-shot /capture and
    /long-capture/download endpoints. Runs the (blocking) capture in a
    thread so it doesn't stall the event loop other endpoints share.

    `ramp_test` defaults to False (every prior caller's behavior
    unchanged) - it used to be hardcoded False here regardless of what a
    caller wanted, which meant ramp mode could never actually be exercised
    through live preview at all: _configure() unconditionally rewrites
    ramp_chN on every call, so each ~100ms frame silently re-forced it off
    a moment after any manual/raw-register toggle.

    chunks_per_channel=1 (2026-08-26) - a genuine single-buffer capture,
    not "fill two and discard one". See PREVIEW_CHUNK_BYTES' own comment
    for why: the daemon's hardware-mandated second physical buffer never
    receives real data at all (trig_post_samp stops the source first), so
    there's nothing to discard - _read_capture already returns exactly
    PREVIEW_SAMPLES_PER_CHANNEL samples, sent as-is."""
    await websocket.accept()
    frame_interval_s = 1.0 / PREVIEW_RATE_HZ
    try:
        while True:
            frame_start = asyncio.get_event_loop().time()
            channels = _active_channels()
            if not channels:
                await websocket.send_json({"error": "no active channels"})
                await asyncio.sleep(0.5)
                continue

            try:
                channels, daemon_result, samples = await asyncio.to_thread(
                    arm_and_capture, channels, PREVIEW_CHUNK_BYTES, 1, dec_factor, ramp_test, 2.0,
                )
            except HTTPException as exc:
                await websocket.send_json({"error": str(exc.detail)})
                await asyncio.sleep(0.5)
                continue

            await websocket.send_json({
                "sample_rate_hz": ADC_CLK_HZ / max(dec_factor, 1),
                "channels": {ch: samples[ch].tolist() for ch in channels},
            })

            elapsed = asyncio.get_event_loop().time() - frame_start
            await asyncio.sleep(max(0.0, frame_interval_s - elapsed))
    except WebSocketDisconnect:
        pass
