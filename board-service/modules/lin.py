"""QPD linearizer convenience API - centring offsets, bypass, the correction table
(upload, identity, build from a measured calibration curve, read back) and a status
readback, on top of the generic regmap-driven register endpoints in main.py.

The core (rtl/rtl/rp_lin/lin_core.sv, model: RedPitaya-FPGA/.../model/lin_model.py):
    (x, y) = (in0 - offset_x, in1 - offset_y)       centred readings
    rho2   = x^2 + y^2                              full scale squared
    out    = g[index(rho2)] * (x, y)                g = f^-1(rho) / rho, a table of 8192 entries
The table index is rho2[29:17], i.e. entry i stands for rho^2 = (i + 1/2) / 8192, so the
radius axis is rho_i = sqrt((i + 1/2) / 8192). Coefficients are signed Q4.14 (1.0 = 0x4000,
range [-8, 8)), one 32-bit word per entry at module offset 0x10000 + 4*i. Latency 9 clocks
(bypass: 1 clock). Reset: bypass on, every table entry 1.0.

Health-check capture ring (lin_core.sv): the two inputs and the two outputs, time-aligned, are
stored into two 2048 x 32 bit RAMs ({sig1, sig0} per word; inputs at 0x20000 + 4*i, outputs at
0x22000 + 4*i), one sample pair every cap_decim + 1 clocks, addressed by the ever-increasing
counter cap_count. cap_hold freezes ring and counter together, so a snapshot is read while nothing
is written, and the counter tells where the ring starts (oldest sample at cap_count mod 2048).
"""
import logging
import os
import threading
import time
from typing import Literal

import numpy as np
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import persistence
import state
from generated.lin import regs
from gui_action import gui_action, gui_property

router = APIRouter(prefix="/api/lin", tags=["lin"])
log = logging.getLogger("uvicorn.error")

CAP_IN_BASE = 0x20000
CAP_OUT_BASE = 0x22000
CAP_DEPTH = 2048
CLK_NS = 8.0
CAP_DECIM_MAX = 1 << 16      # cap_decim is 16 bit: 1 .. 65536 clocks per stored sample
_MOCK = os.environ.get("RPTILE2_MOCK_HW") == "1"
_capture_lock = threading.Lock()
TABLE_BASE = 0x10000
TABLE_DEPTH = 8192
COEFF_FRAC_BITS = 14
COEFF_MASK = (1 << 18) - 1
COEFF_MIN, COEFF_MAX = -(1 << 17), (1 << 17) - 1
PERSIST_KEY_TABLE = "lin.table"   # raw Q4.14 words of a non-identity table (persistence.py blobs)


def rho_axis():
    """Radius (fraction of full scale) each table entry stands for."""
    return np.sqrt((np.arange(TABLE_DEPTH) + 0.5) / TABLE_DEPTH)


def _to_raw(coefficients):
    raw = np.rint(np.asarray(coefficients, dtype=float) * (1 << COEFF_FRAC_BITS))
    return np.clip(raw, COEFF_MIN, COEFF_MAX).astype(np.int64)


def _write_raw_table(raw_words):
    def write_all():
        for i, word in enumerate(raw_words):
            state.register_access.write_offset("lin", TABLE_BASE + 4 * i, word & COEFF_MASK)

    state.run_hardware_op(write_all)


def _write_table(coefficients):
    """Writes the table to the hardware and records it (persistence.py), so it
    is written back after a reboot. The identity table is recorded as "nothing":
    that is what the FPGA starts with."""
    raw = _to_raw(coefficients)
    _write_raw_table(raw.tolist())
    identity = bool(np.all(raw == (1 << COEFF_FRAC_BITS)))
    persistence.set_blob(PERSIST_KEY_TABLE, None if identity else raw.tolist())
    return raw


def _restore_table(log):
    raw = persistence.get_blob(PERSIST_KEY_TABLE)
    if raw is None or len(raw) != TABLE_DEPTH:
        return
    # A service restart without a reboot leaves the table as it was: compare a
    # spread of entries first and only rewrite all 8192 when they differ.
    probe = range(0, TABLE_DEPTH, 128)
    have = []

    def read_probe():
        for i in probe:
            have.append(state.register_access.read_offset("lin", TABLE_BASE + 4 * i) & COEFF_MASK)

    state.run_hardware_op(read_probe)
    if all(h == (raw[i] & COEFF_MASK) for h, i in zip(have, probe)):
        return
    _write_raw_table(raw)
    log("lin: correction table restored from persisted_blobs.json")


persistence.register_restorer(_restore_table)


def _read_table(step=1):
    out = []

    def read_all():
        for i in range(0, TABLE_DEPTH, step):
            w = state.register_access.read_offset("lin", TABLE_BASE + 4 * i) & COEFF_MASK
            out.append(w - (1 << 18) if w & (1 << 17) else w)

    state.run_hardware_op(read_all)
    return np.asarray(out, dtype=float) / (1 << COEFF_FRAC_BITS)


########################################################################
# Config - bypass and the centring offsets.
########################################################################

class LinConfig(BaseModel):
    bypass: bool | None = None
    offset_x: float | None = None   # +-1.0 = full scale (registers offset_x / offset_y)
    offset_y: float | None = None


@router.post("/config")
@gui_property({
    "bypass": "True = raw passthrough of both inputs (no offsets, no table), latency 1 clock instead of 9. "
              "Reset True, so an unconfigured module is transparent.",
    "offset_x": "Centring offset subtracted from input 0 (x), +-1.0 = full scale. Found by trapping a bead and "
                "making the x-y plot round - not the IO module's EEPROM zero calibration.",
    "offset_y": "Centring offset subtracted from input 1 (y), see offset_x.",
})
def set_lin_config(body: LinConfig):
    for name in ("offset_x", "offset_y"):
        v = getattr(body, name)
        if v is not None and not (-1.0 <= v < 1.0):
            raise HTTPException(status_code=400, detail=f"{name} must be in [-1.0, 1.0)")
    if body.offset_x is not None:
        regs.offset_x = body.offset_x
    if body.offset_y is not None:
        regs.offset_y = body.offset_y
    if body.bypass is not None:
        regs.ctrl = body.bypass      # ctrl is the one-bit bypass register (no field name in the regmap)
    return get_lin_config()


@router.get("/config")
def get_lin_config():
    return {"bypass": regs.ctrl, "offset_x": regs.offset_x, "offset_y": regs.offset_y}


########################################################################
# Status.
########################################################################

@router.get("/status")
@gui_action("Refresh Status", doc="Read the sticky flags: idx_clip (rho^2 reached the last table entry or beyond) "
                                  "and sat (an output saturated to 16 bit).")
def get_lin_status():
    return {"idx_clip": regs.idx_clip, "sat": regs.sat}


@router.post("/clear-flags")
@gui_action("Clear Flags", doc="Clear the sticky idx_clip and sat flags.")
def clear_lin_flags():
    regs.clear_flags = True
    return get_lin_status()


########################################################################
# Table. Load it while the module is bypassed, or accept a mix of old and new entries
# while the 8192 writes run.
########################################################################

class TableLoad(BaseModel):
    coefficients: list[float]    # exactly TABLE_DEPTH values, [-8, 8)


@router.post("/table")
def load_lin_table(body: TableLoad):
    if len(body.coefficients) != TABLE_DEPTH:
        raise HTTPException(status_code=400, detail=f"coefficients must contain exactly {TABLE_DEPTH} values")
    c = np.asarray(body.coefficients, dtype=float)
    if not np.all(np.isfinite(c)) or c.min() < -8.0 or c.max() >= 8.0:
        raise HTTPException(status_code=400, detail="coefficients must be finite and in [-8, 8)")
    _write_table(c)
    return {"entries_loaded": TABLE_DEPTH}


@router.post("/table/identity")
@gui_action("Load Identity Table", doc="Write 1.0 into every table entry (no correction).")
def load_identity_table():
    _write_table(np.ones(TABLE_DEPTH))
    return {"entries_loaded": TABLE_DEPTH}


class CurveLoad(BaseModel):
    rho_measured: list[float]   # radius the detector reports, fraction of full scale, increasing
    rho_true: list[float]       # the true radius for each measured point (same scale), same length


def curve_to_table(rho_measured, rho_true):
    """g(rho) = f^-1(rho)/rho on the table's radius axis. The curve is anchored at (0, 0); beyond the last
    measured point the last ratio is held (no extrapolation of the curve itself)."""
    m = np.asarray(rho_measured, dtype=float)
    t = np.asarray(rho_true, dtype=float)
    if m.ndim != 1 or m.shape != t.shape or m.size < 2:
        raise ValueError("rho_measured and rho_true must be equal-length lists with at least 2 points")
    if not (np.all(np.isfinite(m)) and np.all(np.isfinite(t))):
        raise ValueError("curve values must be finite")
    if np.any(m <= 0) or np.any(np.diff(m) <= 0):
        raise ValueError("rho_measured must be positive and strictly increasing")
    if np.any(t < 0):
        raise ValueError("rho_true must not be negative")
    m = np.concatenate(([0.0], m))
    t = np.concatenate(([0.0], t))
    rho = rho_axis()
    inside = rho <= m[-1]
    true_at = np.interp(rho, m, t)
    ratio = np.where(inside, true_at / rho, 0.0)
    ratio[~inside] = t[-1] / m[-1]
    return ratio


@router.post("/table/from-curve")
@gui_action("Build Table From Curve", doc="Build the table from a measured detector curve: pairs of the radius the "
                                          "detector reports (rho_measured) and the true radius (rho_true), both as "
                                          "fractions of full scale.")
def load_table_from_curve(body: CurveLoad):
    try:
        coefficients = curve_to_table(body.rho_measured, body.rho_true)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if coefficients.min() < -8.0 or coefficients.max() >= 8.0:
        raise HTTPException(status_code=400,
                            detail=f"the curve needs coefficients in [-8, 8) but spans "
                                   f"{coefficients.min():.2f} .. {coefficients.max():.2f}")
    _write_table(coefficients)
    return {"entries_loaded": TABLE_DEPTH,
            "coefficient_min": float(coefficients.min()), "coefficient_max": float(coefficients.max())}


@router.get("/table")
def get_lin_table(decimate: int = 1):
    """The table as floats. `decimate` > 1 returns every n-th entry (reads are slow: 8192 bus accesses)."""
    if not (1 <= decimate <= TABLE_DEPTH):
        raise HTTPException(status_code=400, detail=f"decimate must be 1..{TABLE_DEPTH}")
    coefficients = _read_table(decimate)
    return {"decimate": decimate,
            "rho": rho_axis()[::decimate].tolist(),
            "coefficients": coefficients.tolist()}


########################################################################
# Health-check capture - freeze the ring, read it, resume, unroll it into time order.
########################################################################

CAP_SIGNALS = ("in0", "in1", "out0", "out1")


class CaptureRequest(BaseModel):
    signals: list[Literal["in0", "in1", "out0", "out1"]] = list(CAP_SIGNALS)   # x/y of the inputs and outputs
    samples: int = CAP_DEPTH        # the newest N stored samples, 1 .. 2048 (readout time scales with N)
    decimate: int = 1               # clocks per stored sample, 1 .. 65536


def _read_cap_window(base, addrs):
    """The capture words at ring addresses `addrs` of one window as (signal0, signal1) int16 arrays."""
    words = np.empty(len(addrs), dtype=np.uint32)
    for k, a in enumerate(addrs):
        words[k] = state.register_access.read_offset("lin", base + 4 * int(a)) & 0xFFFFFFFF
    return (words & 0xFFFF).astype(np.uint16).view(np.int16), (words >> 16).astype(np.uint16).view(np.int16)


def _mock_capture(want_in, want_out, samples, decimate):
    """Synthetic orbit for off-board GUI work: a tilted ellipse, compressed on the way in."""
    k = np.arange(CAP_DEPTH)
    phase = 2 * np.pi * 0.0371 * k * decimate
    rng = np.random.default_rng(int(time.time() * 10) & 0xFFFF)
    x = 0.55 * np.cos(phase) + 0.08 + 0.01 * rng.standard_normal(CAP_DEPTH)
    y = 0.35 * np.sin(phase + 0.4) - 0.05 + 0.01 * rng.standard_normal(CAP_DEPTH)
    sig_in = (np.clip(np.stack([x, y]), -1, 0.99997) * 32768).astype(np.int16)
    cx, cy = sig_in[0] / 32768 - regs.offset_x, sig_in[1] / 32768 - regs.offset_y
    sig_out = (np.clip(np.stack([cx, cy]) * 1.15, -1, 0.99997) * 32768).astype(np.int16)
    n = CAP_DEPTH * (1 + int(time.time()) % 100000)     # a multiple of 2048: the ring is already in time order
    return (n, (sig_in[:, -samples:] if want_in else None),
            (sig_out[:, -samples:] if want_out else None), True)


def _hardware_capture(want_in, want_out, samples, decimate):
    """freeze -> read the newest `samples` -> resume. The ring is first left running until at least
    `samples` new samples were stored with this decimation (checked with the counter, not a timer),
    so every returned sample was stored with it. Resume happens in any case. Arrays come back in time
    order, shape (2, samples)."""
    decim_reg = decimate - 1
    if int(regs.cap_decim) != decim_reg:
        regs.cap_decim = decim_reg
    regs.cap_hold = False
    start = int(regs.cap_count)
    time.sleep(samples * decimate * CLK_NS * 1e-9)
    n = None
    try:
        for attempt in range(6):
            regs.cap_hold = True
            n = int(regs.cap_count)
            stored = (n - start) & 0xFFFFFFFF
            if stored >= samples or attempt == 5:       # (after the last attempt it stays frozen, incomplete)
                break
            regs.cap_hold = False        # not enough stored yet (the timer ran short): wait the rest
            time.sleep((samples - stored) * decimate * CLK_NS * 1e-9 + 1e-3)
        complete = ((n - start) & 0xFFFFFFFF) >= samples
        # oldest of the newest N first. The ring start is reduced with Python ints: n is a 32-bit counter, and
        # numpy's default int is a 32-bit C long on the board's ARM Python, so np.arange(...) + n overflows
        # (OverflowError) as soon as the counter passes 2**31
        addrs = (np.arange(samples, dtype=np.int64) + (n - samples) % CAP_DEPTH) % CAP_DEPTH
        sig_in = np.stack(_read_cap_window(CAP_IN_BASE, addrs)) if want_in else None
        sig_out = np.stack(_read_cap_window(CAP_OUT_BASE, addrs)) if want_out else None
        n_after = int(regs.cap_count)
        if n_after != n:
            raise HTTPException(status_code=500, detail="capture ring moved while frozen")
    finally:
        regs.cap_hold = False
    return n, sig_in, sig_out, complete


@router.post("/capture")
def capture(body: CaptureRequest = CaptureRequest()):
    """One health-check snapshot: the newest `samples` stored samples of the requested signals, oldest
    first, as raw signed 16 bit values (full scale = 32768). `count` is the ring counter at the freeze;
    the last returned sample is stored sample number count-1, so snapshots can be aligned or timed. A
    window (inputs or outputs) is only read when one of its two signals is requested; a bus read costs
    about 54 us per word, plus the ring fill time (samples * decimate * 8 ns)."""
    if not (1 <= body.decimate <= CAP_DECIM_MAX):
        raise HTTPException(status_code=400, detail=f"decimate must be 1..{CAP_DECIM_MAX}")
    if not (1 <= body.samples <= CAP_DEPTH):
        raise HTTPException(status_code=400, detail=f"samples must be 1..{CAP_DEPTH}")
    signals = [s for s in CAP_SIGNALS if s in body.signals]
    if not signals:
        raise HTTPException(status_code=400, detail="select at least one signal")
    want_in = "in0" in signals or "in1" in signals
    want_out = "out0" in signals or "out1" in signals
    try:
        with _capture_lock:
            t0 = time.perf_counter()
            if _MOCK:
                n, sig_in, sig_out, complete = _mock_capture(want_in, want_out, body.samples, body.decimate)
            else:
                n, sig_in, sig_out, complete = state.run_hardware_op(
                    lambda: _hardware_capture(want_in, want_out, body.samples, body.decimate))
            elapsed_ms = (time.perf_counter() - t0) * 1e3
            bypass, offset_x, offset_y = state.run_hardware_op(
                lambda: (bool(regs.ctrl), float(regs.offset_x), float(regs.offset_y)))
    except HTTPException:
        raise
    except Exception as e:
        # an unexpected failure would otherwise reach the GUI as a bare "Internal Server Error": log the
        # traceback (journalctl -u rptile2-boardservice) and put the exception type and text into the reply
        log.exception("lin capture failed (signals=%s samples=%d decimate=%d)", signals, body.samples, body.decimate)
        raise HTTPException(status_code=500, detail=f"capture failed: {type(e).__name__}: {e}")

    out = {"count": n, "decimate": body.decimate, "sample_period_ns": body.decimate * CLK_NS,
           "samples": body.samples, "full_scale": 32768, "signals": signals,
           "complete": complete, "elapsed_ms": round(elapsed_ms, 1),
           # the centring actually applied to the inputs (none in bypass), for plotting the radius map
           "bypass": bypass, "applied_offset_x": 0.0 if bypass else offset_x, "applied_offset_y": 0.0 if bypass else offset_y}
    if sig_in is not None:
        for name, row in (("in0", 0), ("in1", 1)):
            if name in signals:
                out[name] = sig_in[row].tolist()
    if sig_out is not None:
        for name, row in (("out0", 0), ("out1", 1)):
            if name in signals:
                out[name] = sig_out[row].tolist()
    return out
