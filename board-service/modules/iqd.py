"""IQ demodulation (lock-in) convenience API - the module's settings in human units (degrees,
Hz, microseconds, gain ratios), the network-analyzer (NA) result as mean I / Q / amplitude /
phase, the PFD and the trigger sources, on top of the generic regmap-driven register endpoints
in main.py. "Level 3" composite functions over "level 2" typed register access
(generated/iqd.py's `regs`).

What the core does (rptile2/rtl rp_iqd: iqd_core.sv; sample rate 125 MHz):

    reference:  sin, cos   from the phase counter on in1 (+ phase_shift, optionally at 2f), or
                           the streams on in2 / in3 (ref_sel = external)
    I = LP(signal * sin)    Q = LP(signal * cos)     two cascaded first-order stages per channel,
                                                      one configuration word for both channels
    out0 = gain_i * I   (or the NA-accumulated I)
    out1 = gain_q * Q   (or the NA-accumulated Q, or the PFD integral)

NA: after a trigger, wait `sleep` (the filters settle), then sum the unrounded I and Q for `acc`
cycles; the 48-bit sums are read back here and turned into the mean I / Q, amplitude and phase of
the signal relative to the reference (a point of a frequency response, when the reference
frequency is swept). PFD: the integral of (edges of the signal) - (edges of the reference) over a
window, i.e. the frequency difference times the window; it is only available as a stream (out1),
no register shows it. It compares the sign of the signal with the MSB of the phase (internal
reference) or the sign of the I reference on in2 (external).

Scales: the filtered quadrature is Q1.23 (full scale 2**23) before the gains; the NA sums add
that up, so mean = sum / (cycles * 2**23) in fractions of full scale.
"""
import math

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import trigger_bus
from generated.iqd import regs
from gui_action import gui_action, gui_property

router = APIRouter(prefix="/api/iqd", tags=["iqd"])

# Compile-time RTL facts (iqd_core.sv / iqd_lpf_stage.sv), not readable from hardware.
CLK_HZ = 125_000_000
FILTER_STAGES = 2
MAX_SHIFT = 23              # shift 24 would be a coefficient of 1 (no filtering at all)
QUAD_FS = 2 ** 23           # Q1.23, the width the filters and the NA accumulator work in
GAIN_LIMIT = 4.0            # Q3.15 register: -4 <= gain < 4
MAX_CYCLES = (1 << 32) - 1

REF_OPTIONS = ("phase", "external")
OUT1_NAMES = {"live": "quadrature", "na": "na_accumulated", "pfd": "pfd"}
OUT1_BY_ENUM = {v: k for k, v in OUT1_NAMES.items()}
NA_WINDOWS = ("bits_47_32", "bits_39_24", "bits_31_16", "bits_23_8", "bits_15_0")


def _us_from_cycles(cycles):
    return cycles / CLK_HZ * 1e6


def _cycles_from_us(us):
    return round(us * 1e-6 * CLK_HZ)


def _check_us(name, us):
    if us is None:
        return
    if not (0.0 <= us <= MAX_CYCLES / CLK_HZ * 1e6):
        raise HTTPException(status_code=400, detail=f"{name} must be between 0 and {MAX_CYCLES / CLK_HZ * 1e6:.0f} us")


########################################################################
# Reference - where sin / cos come from.
########################################################################

class IqdReferenceConfig(BaseModel):
    ref_sel: str | None = None            # "phase" (internal sin/cos from in1) or "external" (in2, in3)
    phase_shift_deg: float | None = None  # internal reference only
    sin_at_2f: bool | None = None         # internal reference only
    cos_at_2f: bool | None = None


@router.post("/reference")
@gui_property({
    "ref_sel": "Reference the signal is multiplied by: phase = sin and cos generated inside the module from the phase "
               "counter on input 1 (ASG2 channel A's phase, see asg2 out_sel_b), external = the streams on inputs 2 "
               "(I channel, replaces sin) and 3 (Q channel, replaces cos), taken as they are. The PFD follows: "
               "the phase MSB, or the sign of input 2.",
    "phase_shift_deg": {"doc": "Added to the incoming phase before sin / cos are looked up (internal reference only): "
                               "rotates the I / Q axes, e.g. to put the signal into I. 16-bit register, step 0.0055 deg.",
                        "unit": "deg"},
    "sin_at_2f": "Internal reference only: the I channel multiplies with sin(2 phase) instead of sin(phase) "
                 "(second-harmonic detection).",
    "cos_at_2f": "Internal reference only: the Q channel multiplies with cos(2 phase) instead of cos(phase).",
})
def set_iqd_reference(body: IqdReferenceConfig):
    if body.ref_sel is not None and body.ref_sel not in REF_OPTIONS:
        raise HTTPException(status_code=400, detail=f"ref_sel must be one of {list(REF_OPTIONS)}")
    if body.ref_sel is not None:
        regs.ref_sel = body.ref_sel
    if body.phase_shift_deg is not None:
        regs.phase_shift = round(body.phase_shift_deg / 360.0 * 65536) % 65536
    if body.sin_at_2f is not None:
        regs.sin_at_2f = body.sin_at_2f
    if body.cos_at_2f is not None:
        regs.cos_at_2f = body.cos_at_2f
    return get_iqd_reference()


@router.get("/reference")
def get_iqd_reference():
    return {
        "ref_sel": regs.ref_sel,
        "phase_shift_deg": regs.phase_shift / 65536.0 * 360.0,
        "sin_at_2f": regs.sin_at_2f,
        "cos_at_2f": regs.cos_at_2f,
    }


########################################################################
# Low-pass filters - per stage on/off, low- or high-pass, corner frequency.
#
# One stage (iqd_lpf_stage.sv): y += (x - y) * 2**(shift - 24) every clock, so the corner is
# f_c = -fs ln(1 - 2**(shift - 24)) / 2 pi (about 1.2 Hz * 2**shift); a high-pass stage outputs x - y
# with the same corner. The same word configures the I and the Q chain.
########################################################################

def _cutoff_hz(shift):
    a = 2.0 ** (shift - 24)
    return -CLK_HZ * math.log1p(-a) / (2 * math.pi)


def _shift_for_cutoff(hz):
    a = -math.expm1(-2 * math.pi * hz / CLK_HZ)       # 1 - exp(-2 pi f / fs)
    shift = round(24 + math.log2(a))
    return min(max(shift, 0), MAX_SHIFT)


class IqdFilterConfig(BaseModel):
    s1_on: bool | None = None
    s1_highpass: bool | None = None
    s1_cutoff_hz: float | None = None
    s2_on: bool | None = None
    s2_highpass: bool | None = None
    s2_cutoff_hz: float | None = None


_STAGE_DOC = {
    "on": "Stage {n} in the path. Off, it passes the signal through unchanged.",
    "highpass": "Stage {n} as a high-pass (the signal minus its low-pass) instead of a low-pass.",
    "cutoff_hz": ("Stage {n} corner frequency. The board can only set powers of two (about 1.2 Hz * 2**shift, "
                  "1.2 Hz to 14 MHz); the nearest one is used and shown back."),
}


@router.post("/filter")
@gui_property({
    **{f"s{n}_{k}": ({"doc": doc.format(n=n), "unit": "Hz"} if k == "cutoff_hz" else doc.format(n=n))
       for n in (1, 2) for k, doc in _STAGE_DOC.items()},
})
def set_iqd_filter(body: IqdFilterConfig):
    word = regs.quadrature_filter
    for n in (1, 2):
        on = getattr(body, f"s{n}_on")
        hp = getattr(body, f"s{n}_highpass")
        hz = getattr(body, f"s{n}_cutoff_hz")
        if hz is not None and not (hz > 0):
            raise HTTPException(status_code=400, detail=f"s{n}_cutoff_hz must be above 0")
        byte = (word >> (8 * (n - 1))) & 0xFF
        if on is not None:
            byte = (byte | 0x80) if on else (byte & ~0x80)
        if hp is not None:
            byte = (byte | 0x40) if hp else (byte & ~0x40)
        if hz is not None:
            byte = (byte & ~0x1F) | _shift_for_cutoff(hz)
        word = (word & ~(0xFF << (8 * (n - 1)))) | (byte << (8 * (n - 1)))
    regs.quadrature_filter = word
    return get_iqd_filter()


@router.get("/filter")
def get_iqd_filter():
    word = regs.quadrature_filter
    out = {}
    for n in (1, 2):
        byte = (word >> (8 * (n - 1))) & 0xFF
        shift = min(byte & 0x1F, MAX_SHIFT)
        out[f"s{n}_on"] = bool(byte & 0x80)
        out[f"s{n}_highpass"] = bool(byte & 0x40)
        out[f"s{n}_shift"] = byte & 0x1F
        out[f"s{n}_cutoff_hz"] = _cutoff_hz(shift)
    return out


########################################################################
# Gains and the output selection.
########################################################################

class IqdOutputConfig(BaseModel):
    out0: str | None = None        # "live" (I) or "na" (NA-accumulated I)
    out1: str | None = None        # "live" (Q), "na" (NA-accumulated Q) or "pfd"
    gain_i: float | None = None
    gain_q: float | None = None


@router.post("/output")
@gui_property({
    "out0": "What the first output stream carries: live = the demodulated I, na = the windowed NA-accumulated I.",
    "out1": "What the second output stream carries: live = Q, na = the windowed NA-accumulated Q, pfd = the PFD integral.",
    "gain_i": "Gain of the I output (ratio, 1.0 = unity, range +-4). Applied after the filters; the NA sums are taken before it. "
              "A result beyond full scale is clamped and sets the sticky flag sat_i (see status).",
    "gain_q": "Gain of the Q output, see gain_i. A separate register, set the same value to keep the two equal.",
})
def set_iqd_output(body: IqdOutputConfig):
    if body.out0 is not None and body.out0 not in ("live", "na"):
        raise HTTPException(status_code=400, detail="out0 must be live or na")
    if body.out1 is not None and body.out1 not in OUT1_NAMES:
        raise HTTPException(status_code=400, detail=f"out1 must be one of {list(OUT1_NAMES)}")
    for name in ("gain_i", "gain_q"):
        v = getattr(body, name)
        if v is not None and not (-GAIN_LIMIT <= v < GAIN_LIMIT):
            raise HTTPException(status_code=400, detail=f"{name} must be in [-{GAIN_LIMIT:g}, {GAIN_LIMIT:g})")
    if body.out0 is not None:
        regs.out0_sel = (body.out0 == "na")
    if body.out1 is not None:
        regs.out1_sel = OUT1_NAMES[body.out1]
    if body.gain_i is not None:
        regs.gain_i = body.gain_i
    if body.gain_q is not None:
        regs.gain_q = body.gain_q
    return get_iqd_output()


@router.get("/output")
def get_iqd_output():
    return {
        "out0": "na" if regs.out0_sel else "live",
        "out1": OUT1_BY_ENUM.get(regs.out1_sel, "live"),
        "gain_i": regs.gain_i,
        "gain_q": regs.gain_q,
    }


########################################################################
# Trigger sources (shared by NA and PFD): which bits of the trigger bus start an armed measurement.
########################################################################

class IqdTriggerSources(BaseModel):
    sources: list[str]    # names from trigger_bus.SOURCES; every other bit is cleared


def _triggers_state():
    mask = regs.trig_mask
    return {
        "mask": mask,
        "sources": [{"name": name, "bit": bit, "label": label, "enabled": bool(mask & (1 << bit))}
                    for name, bit, label in trigger_bus.SOURCES],
        "other_bits": mask & ~sum(1 << bit for _, bit, _ in trigger_bus.SOURCES),
    }


@router.get("/triggers")
def get_iqd_triggers():
    return _triggers_state()


@router.post("/triggers")
def set_iqd_triggers(body: IqdTriggerSources):
    unknown = [n for n in body.sources if n not in trigger_bus.BIT_BY_NAME]
    if unknown:
        raise HTTPException(status_code=400, detail=f"unknown trigger sources {unknown}, valid: {list(trigger_bus.BIT_BY_NAME)}")
    regs.trig_mask = sum(1 << trigger_bus.BIT_BY_NAME[name] for name in body.sources)
    return _triggers_state()


########################################################################
# Network-analyzer averaging.
########################################################################

class IqdNaConfig(BaseModel):
    sleep_us: float | None = None      # 0 = infinite (never starts accumulating)
    acc_us: float | None = None        # 0 = infinite (never finishes)
    window: str | None = None          # which 16 bits of the 48-bit sum reach the output stream
    rearm: bool | None = None


@router.post("/na")
@gui_property({
    "sleep_us": {"doc": "Settle time after the trigger before accumulation starts (the filters need a few time "
                        "constants after the reference frequency changed). 0 means infinite: it never starts.",
                 "unit": "us"},
    "acc_us": {"doc": "Accumulation window, in microseconds (8 ns steps, up to about 34 s; the 48-bit sum holds "
                      "134 ms at full scale). 0 means infinite: it never finishes.", "unit": "us"},
    "window": "Which 16 bits of the 48-bit sum the output stream shows when an output is set to na: " + ", ".join(NA_WINDOWS)
              + ". The full sums are always available through the result.",
    "rearm": "After a finished measurement it arms itself, so the next trigger alone starts the next sweep point.",
})
def set_iqd_na(body: IqdNaConfig):
    _check_us("sleep_us", body.sleep_us)
    _check_us("acc_us", body.acc_us)
    if body.window is not None and body.window not in NA_WINDOWS:
        raise HTTPException(status_code=400, detail=f"window must be one of {list(NA_WINDOWS)}")
    if body.sleep_us is not None:
        regs.na_sleepcycles = _cycles_from_us(body.sleep_us)
    if body.acc_us is not None:
        regs.na_acccycles = _cycles_from_us(body.acc_us)
    if body.window is not None:
        regs.na_window_sel = body.window
    if body.rearm is not None:
        regs.na_rearm = body.rearm
    return get_iqd_na()


@router.get("/na")
def get_iqd_na():
    return {
        "sleep_us": _us_from_cycles(regs.na_sleepcycles),
        "acc_us": _us_from_cycles(regs.na_acccycles),
        "window": regs.na_window_sel,
        "rearm": regs.na_rearm,
    }


@router.post("/na/arm")
@gui_action("Arm NA", doc="Arm the network-analyzer averaging: it waits for a trigger on the sources chosen, then "
                          "sleeps, accumulates and finishes. Arming again aborts a running measurement.")
def arm_iqd_na():
    regs.na_arm = True
    return get_iqd_status()


def _signed48(lo, hi16):
    hi = hi16 & 0xFFFF
    if hi & 0x8000:
        hi -= 0x10000
    return (hi << 32) | (lo & 0xFFFFFFFF)


@router.get("/na/result")
@gui_action("Read NA Result", doc="The last finished network-analyzer measurement: the 48-bit sums, their mean per "
                                  "sample, and the amplitude and phase of the signal relative to the reference.")
def get_iqd_na_result():
    status = get_iqd_status()
    cycles = regs.na_acccycles
    sum_i = _signed48(regs.na_sum_i_lo, regs.na_sum_i_hi)
    sum_q = _signed48(regs.na_sum_q_lo, regs.na_sum_q_hi)
    out = {
        "valid": bool(status["na_finished"]) and not status["na_accumulating"] and cycles > 0,
        "cycles": cycles,
        "sum_i": sum_i,
        "sum_q": sum_q,
        "status": status,
    }
    if cycles > 0:
        mean_i = sum_i / (cycles * QUAD_FS)
        mean_q = sum_q / (cycles * QUAD_FS)
        out.update({
            "mean_i": mean_i,
            "mean_q": mean_q,
            # signal = A sin(w t + phi) against unit-amplitude references: I = A/2 cos(phi), Q = A/2 sin(phi)
            "amplitude": 2.0 * math.hypot(mean_i, mean_q),
            "phase_deg": math.degrees(math.atan2(mean_q, mean_i)),
        })
    return out


########################################################################
# PFD (phase-frequency detector).
########################################################################

class IqdPfdConfig(BaseModel):
    window_us: float | None = None     # 0 = infinite
    rearm: bool | None = None


@router.post("/pfd")
@gui_property({
    "window_us": {"doc": "Measurement window of the PFD in microseconds (8 ns steps), started by a trigger. 0 means "
                         "infinite: the integral keeps running until the PFD is armed again.", "unit": "us"},
    "rearm": "After the window finished it arms itself, so the next trigger alone starts the next measurement.",
})
def set_iqd_pfd(body: IqdPfdConfig):
    _check_us("window_us", body.window_us)
    if body.window_us is not None:
        regs.pfd_cnt = _cycles_from_us(body.window_us)
    if body.rearm is not None:
        regs.pfd_rearm = body.rearm
    return get_iqd_pfd()


@router.get("/pfd")
def get_iqd_pfd():
    return {"window_us": _us_from_cycles(regs.pfd_cnt), "rearm": regs.pfd_rearm}


@router.post("/pfd/arm")
@gui_action("Arm PFD", doc="Arm the PFD: its integral is zeroed and held until a trigger starts the window. "
                           "Route out1 (output select = pfd) to see the integral.")
def arm_iqd_pfd():
    regs.pfd_arm = True
    return get_iqd_status()


########################################################################
# Status and the whole configuration in one call (what the GUI polls).
########################################################################

@router.get("/status")
@gui_action("Refresh Status", doc="The states of the PFD and of the network-analyzer averaging, and the sticky "
                                  "flags that tell whether the I or Q output was clamped at full scale.")
def get_iqd_status():
    return {
        "pfd_armed": regs.pfd_armed, "pfd_active": regs.pfd_active, "pfd_finished": regs.pfd_finished,
        "na_armed": regs.na_armed, "na_sleeping": regs.na_sleeping,
        "na_accumulating": regs.na_accumulating, "na_finished": regs.na_finished,
        "sat_i": regs.sat_i, "sat_q": regs.sat_q,        # sticky: the I / Q output was clamped
    }


@router.post("/clear-flags")
@gui_action("Clear Flags", doc="Clear the sticky output-clipping flags (sat_i, sat_q).")
def clear_iqd_flags():
    regs.clear_flags = True
    return get_iqd_status()


@router.get("/config")
def get_iqd_config():
    return {
        "reference": get_iqd_reference(),
        "filter": get_iqd_filter(),
        "output": get_iqd_output(),
        "na": get_iqd_na(),
        "pfd": get_iqd_pfd(),
        "triggers": _triggers_state(),
        "status": get_iqd_status(),
    }
