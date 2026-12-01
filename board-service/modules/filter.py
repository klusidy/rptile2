"""Filter bank convenience API - on top of the generic regmap-driven
register endpoints in main.py.

Two entirely different channel types, not 4 copies of one design
(regmap/filter.toml's own header comment):

- ch0/ch1: IIR biquad conditioning, lowpass/highpass config in human units
  (cutoff frequency). Same aa/bb/kk/pp coefficient shape as the IO module's
  equalization filter - literally the same RTL, pkg_common/filt_biquad.sv,
  shared with rp_io/adc_filter.v. The coefficient-shaping math below is a
  closed-form design derived from that shared structure - the vendor itself
  has no cutoff-Hz formula to reuse (RedPitaya/rp-api/api-calib/src/
  filter_logic.cpp calibrates by iterative grid/gradient search against a
  physical reference signal, not a formula).
- ch2/ch3: fixed moving-average filters (filt_movavg.sv) - a window size in
  samples plus a software-computed reciprocal, not a cutoff frequency. No
  lowpass/highpass choice; bypass is the only mode switch.

Two deliberately simple, exact single-pole/single-zero designs for ch0/ch1
(not a general biquad) - the two coefficient registers that carry a pole
(aa: 18-bit, pp: 25-bit) have very different usable ranges, so rather than
one general "biquad design" formula this exposes the two clean special
cases the hardware supports well:

- lowpass: aa=0, bb=0. This exact combination makes the filter's first two
  pipeline stages cancel to a flat all-pass gain (verified numerically:
  with aa=bb=0, DC gain = kk/2^24 exactly, independent of pp) - see
  frontend/src/dsp/eqFilter.js's header for the full transfer-function
  derivation this all rests on. pp then carries a single real pole
  (p = pp/2^16), giving a wide range (~1 Hz to several MHz cutoff) since pp
  is a full 25-bit register.
- highpass: bb=0, pp=0. This leaves the second IIR stage a pure
  pass-through and keeps bb's zero fixed exactly at DC (bb=0), which is
  what a highpass needs anyway. aa then carries the single real pole
  (p = 1 - aa/2^25). Narrower range (~1 Hz to ~100 kHz), since aa is only
  18 bits wide.

Both designs use the exact (not approximated) -3 dB pole-placement
formulas for a first-order digital filter of this shape - see
_lowpass_pole/_highpass_pole - and choose kk to normalize passband gain to
unity (DC for lowpass, Nyquist for highpass) given the ACTUAL
rounded/clamped pole, so a cutoff request that clamps against a register's
range still gets an honestly-unity-normalized filter at whatever cutoff
was really achieved, not a silently wrong gain.
"""
import math
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import state
from generated.filter import regs

router = APIRouter(prefix="/api/filter", tags=["filter"])

FilterChannel = Literal["ch0", "ch1", "ch2", "ch3"]
BiquadChannel = Literal["ch0", "ch1"]
MovAvgChannel = Literal["ch2", "ch3"]
FilterType = Literal["lowpass", "highpass"]

BIQUAD_CHANNELS = ("ch0", "ch1")
MOVAVG_CHANNELS = ("ch2", "ch3")

ADC_CLK_HZ = 125_000_000

AA_MAX = (1 << 17) - 1  # aa is 18-bit signed (Q18.0) - positive half only, a stable pole
PP_MAX = (1 << 16) - 1  # keep p_pp = pp/2^16 < 1 for stability
KK_MAX = (1 << 24) - 1  # kk is 25-bit signed (Q25.0) - positive half only

WINDOW_MAX = 2048  # filt_movavg.sv's own 2^WINDOW_LOG2_MAX parameter


def _channel_or_400(channel):
    if channel not in FilterChannel.__args__:
        raise HTTPException(status_code=400, detail=f"invalid channel '{channel}'")
    return channel


def _is_movavg(channel):
    return channel in MOVAVG_CHANNELS


def _lowpass_pole(cutoff_hz):
    """Exact -3 dB pole for H(z) = (1-p)/(1-p*z^-1) (the flattened
    aa=bb=0 lowpass shape, normalized) - solving |H(e^jwc)|^2 = 1/2 for p
    given wc."""
    omega = 2 * math.pi * cutoff_hz / ADC_CLK_HZ
    c = math.cos(omega)
    return (2 - c) - math.sqrt((2 - c) ** 2 - 1)


def _lowpass_cutoff(p):
    if not (0 <= p < 1):
        return None
    c = (4 * p - p * p - 1) / (2 * p)
    if not (-1 <= c <= 1):
        return None
    return math.acos(c) * ADC_CLK_HZ / (2 * math.pi)


def _highpass_pole(cutoff_hz):
    """Exact -3 dB pole for H(z) = (1-z^-1)/(1-p*z^-1) (the bb=pp=0
    highpass shape) - equivalently p = tan(pi/4 - wc/2), a known result for
    this exact first-order-highpass form."""
    omega = 2 * math.pi * cutoff_hz / ADC_CLK_HZ
    return (1 - math.sin(omega)) / math.cos(omega)


def _highpass_cutoff(p):
    if not (0 <= p < 1):
        return None
    return (math.pi / 2 - 2 * math.atan(p)) * ADC_CLK_HZ / (2 * math.pi)


def _lowpass_coeffs(cutoff_hz):
    p = state.clamp(_lowpass_pole(cutoff_hz), 0.0, 1.0)
    pp = state.clamp(round(p * 65536), 0, PP_MAX)
    kk = state.clamp(round((1 - pp / 65536) * (1 << 24)), 0, KK_MAX)
    return {"aa": 0, "bb": 0, "kk": kk, "pp": pp}


def _highpass_coeffs(cutoff_hz):
    p = state.clamp(_highpass_pole(cutoff_hz), 0.0, 1.0)
    aa = state.clamp(round((1 - p) * (1 << 25)), 1, AA_MAX)
    p_aa = 1 - aa / (1 << 25)
    kk = state.clamp(round((1 + p_aa) * (1 << 23)), 0, KK_MAX)
    return {"aa": aa, "bb": 0, "kk": kk, "pp": 0}


def _infer_type_and_cutoff(aa, bb, kk, pp):
    """Best-effort reverse mapping from raw registers back to (filter_type,
    cutoff_hz) - a pure function of current hardware state (no separate
    "what was last requested" state to go stale, matching this project's
    read-fresh-from-hardware pattern used elsewhere, e.g. the DMA
    reservation read from the devicetree rather than cached). Only
    recognizes registers that exactly match this module's own two clean
    patterns - anything else (raw register drawer, a future third design)
    reports as "custom" rather than guessing."""
    if bb != 0:
        return "custom", None
    if aa == 0 and pp != 0:
        cutoff = _lowpass_cutoff(pp / 65536)
        return ("lowpass", cutoff) if cutoff is not None else ("custom", None)
    if pp == 0 and aa != 0:
        cutoff = _highpass_cutoff(1 - aa / (1 << 25))
        return ("highpass", cutoff) if cutoff is not None else ("custom", None)
    return "custom", None


class FilterConfig(BaseModel):
    filter_type: FilterType | None = None
    cutoff_hz: float | None = None  # Hz - the -3 dB corner
    bypass: bool | None = None


def _biquad_channel_or_400(channel):
    if channel not in BIQUAD_CHANNELS:
        raise HTTPException(status_code=400,
                             detail=f"'{channel}' is a moving-average channel - use /{{channel}}/movavg instead")
    return channel


@router.post("/{channel}/config")
def set_filter_config(channel: BiquadChannel, body: FilterConfig):
    channel = _biquad_channel_or_400(channel)

    if body.bypass is not None:
        setattr(regs, f"bypass_{channel}", body.bypass)

    if body.filter_type is not None or body.cutoff_hz is not None:
        if body.filter_type is None or body.cutoff_hz is None:
            raise HTTPException(status_code=400, detail="filter_type and cutoff_hz must be set together")
        if body.cutoff_hz <= 0:
            raise HTTPException(status_code=400, detail="cutoff_hz must be > 0")
        coeffs = (
            _lowpass_coeffs(body.cutoff_hz) if body.filter_type == "lowpass" else _highpass_coeffs(body.cutoff_hz)
        )
        for field, value in coeffs.items():
            setattr(regs, f"{field}_{channel}", value)

    return get_filter_config(channel)


@router.get("/{channel}/config")
def get_filter_config(channel: BiquadChannel):
    channel = _biquad_channel_or_400(channel)
    aa = getattr(regs, f"aa_{channel}")
    bb = getattr(regs, f"bb_{channel}")
    kk = getattr(regs, f"kk_{channel}")
    pp = getattr(regs, f"pp_{channel}")
    bypass = getattr(regs, f"bypass_{channel}")
    filter_type, cutoff_hz = _infer_type_and_cutoff(aa, bb, kk, pp)

    return {
        "channel": channel,
        "type": "biquad",
        "bypass": bypass,
        "filter_type": filter_type,
        "cutoff_hz": cutoff_hz,
        "aa": aa, "bb": bb, "kk": kk, "pp": pp,
    }


########################################################################
# ch2/ch3 - fixed moving-average filters (filt_movavg.sv). No cutoff
# frequency or filter-type choice - the only knobs are the window size (in
# samples) and bypass. reciprocal_chN is derived in software from
# window_size (round(2^16 / window_size), see filt_movavg.sv's own header)
# and written alongside it - the hardware has no divider to compute it
# on-chip. reset_chN is pulsed automatically after every window_size change
# so the new window/reciprocal pair takes effect immediately instead of
# silently continuing to average with the old window.
########################################################################

MovAvgMode = Literal["average", "delay", "difference"]

# filt_movavg.sv facts: delay mode shows up as N + 5 clocks on the stream; difference mode's gain G is
# reciprocal / 2^14 (signed 18-bit B port, so G < 8) and the output saturates to 16 bit (sticky flag).
MOVAVG_PIPELINE_CLOCKS = 5
DIFF_GAIN_SHIFT = 14
DIFF_GAIN_MAX_RAW = (1 << 17) - 1
FILTER_CLK_HZ = 125_000_000


class MovAvgConfig(BaseModel):
    window_size: int | None = None  # samples, 1..WINDOW_MAX
    bypass: bool | None = None
    mode: MovAvgMode | None = None
    # difference mode only: either the gain directly, or the frequency at which the response magnitude
    # 2*sin(pi*f*tau), tau = window_size * 8 ns, should be exactly 1 (diff_gain then follows from it)
    diff_gain: float | None = None
    diff_normalize_hz: float | None = None


def _movavg_channel_or_400(channel):
    if channel not in MOVAVG_CHANNELS:
        raise HTTPException(status_code=400,
                             detail=f"'{channel}' is a biquad channel - use /{{channel}}/config instead")
    return channel


def _diff_gain_for_frequency(window_size, freq_hz):
    tau = window_size / FILTER_CLK_HZ
    if freq_hz * tau >= 0.5:
        raise HTTPException(status_code=400,
                             detail=f"diff_normalize_hz = {freq_hz:g} Hz is past the first peak of the difference "
                                    f"response for window_size {window_size} (f*tau must stay below 0.5, i.e. "
                                    f"below {0.5 / tau:g} Hz) - use a smaller window")
    gain = 1.0 / (2.0 * math.sin(math.pi * freq_hz * tau))
    if gain >= 8.0:
        raise HTTPException(status_code=400,
                             detail=f"normalizing at {freq_hz:g} Hz needs a gain of {gain:.1f}, above the maximum "
                                    f"of 8 for window_size {window_size} - use a larger window")
    return gain


@router.post("/{channel}/movavg")
def set_movavg_config(channel: MovAvgChannel, body: MovAvgConfig):
    channel = _movavg_channel_or_400(channel)

    if body.window_size is not None and not (1 <= body.window_size <= WINDOW_MAX):
        raise HTTPException(status_code=400, detail=f"window_size must be 1..{WINDOW_MAX}")
    if body.diff_gain is not None and body.diff_normalize_hz is not None:
        raise HTTPException(status_code=400, detail="specify either diff_gain or diff_normalize_hz, not both")
    if body.diff_gain is not None and not (0.0 <= body.diff_gain < 8.0):
        raise HTTPException(status_code=400, detail="diff_gain must be in [0, 8)")
    if body.diff_normalize_hz is not None and body.diff_normalize_hz <= 0:
        raise HTTPException(status_code=400, detail="diff_normalize_hz must be positive")

    if body.bypass is not None:
        setattr(regs, f"bypass_{channel}", body.bypass)

    reconfigure = any(v is not None for v in (body.window_size, body.mode, body.diff_gain, body.diff_normalize_hz))
    if reconfigure:
        mode = body.mode if body.mode is not None else getattr(regs, f"mode_{channel}")
        window = body.window_size if body.window_size is not None else getattr(regs, f"window_size_{channel}")
        if mode == "difference":
            if body.diff_normalize_hz is not None:
                gain = _diff_gain_for_frequency(window, body.diff_normalize_hz)
            elif body.diff_gain is not None:
                gain = body.diff_gain
            else:
                # keep the gain already in force when only the window or mode moved
                gain = getattr(regs, f"reciprocal_{channel}") / (1 << DIFF_GAIN_SHIFT)                     if getattr(regs, f"mode_{channel}") == "difference" else 1.0
            reciprocal = state.clamp(round(gain * (1 << DIFF_GAIN_SHIFT)), 0, DIFF_GAIN_MAX_RAW)
        elif mode == "average":
            reciprocal = state.clamp(round((1 << 16) / window), 0, (1 << 18) - 1)
        else:  # delay: reciprocal is unused, keep the averaging value so a switch back is consistent
            reciprocal = state.clamp(round((1 << 16) / window), 0, (1 << 18) - 1)
        setattr(regs, f"mode_{channel}", mode)
        setattr(regs, f"window_size_{channel}", window)
        setattr(regs, f"reciprocal_{channel}", reciprocal)
        # Latch the new mode/window/reciprocal and restart accumulation - see reset_chN's own regmap
        # description. Without this the filter keeps running the old configuration until some other
        # reset happens to occur.
        setattr(regs, f"reset_{channel}", True)

    return get_movavg_config(channel)


@router.get("/{channel}/movavg")
def get_movavg_config(channel: MovAvgChannel):
    channel = _movavg_channel_or_400(channel)
    mode = getattr(regs, f"mode_{channel}")
    window = getattr(regs, f"window_size_{channel}")
    reciprocal = getattr(regs, f"reciprocal_{channel}")
    result = {
        "channel": channel,
        "type": "movavg",
        "bypass": getattr(regs, f"bypass_{channel}"),
        "window_size": window,
        "reciprocal": reciprocal,
        "mode": mode,
        "saturated": getattr(regs, f"status_{channel}"),
    }
    if mode == "delay":
        result["delay_clocks"] = window + MOVAVG_PIPELINE_CLOCKS
        result["delay_ns"] = result["delay_clocks"] * 1e9 / FILTER_CLK_HZ
    elif mode == "difference":
        result["diff_gain"] = reciprocal / (1 << DIFF_GAIN_SHIFT)
        result["baseline_ns"] = window * 1e9 / FILTER_CLK_HZ
    return result


@router.get("/{channel}/summary")
def get_filter_summary(channel: FilterChannel):
    """Channel-type-agnostic readback - the GUI uses this to decide which
    config shape (biquad vs moving-average) to render for a given channel
    without hardcoding the ch0/ch1-vs-ch2/ch3 split a second time."""
    channel = _channel_or_400(channel)
    return get_movavg_config(channel) if _is_movavg(channel) else get_filter_config(channel)
