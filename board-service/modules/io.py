"""IO module convenience API - ADC-in calibration gain/offset/bypass in
human units, on top of the generic regmap-driven register endpoints in
main.py. "Level 3" on top of generated/io.py's typed `regs` (see
registers.py/Plan.md) - plain attribute access instead of manual
offset/bitmask/read-modify-write."""
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import calib
import state
from generated.io import regs
from gui_action import gui_action, gui_property

router = APIRouter(prefix="/api/io", tags=["io"])

GainMode = Literal["LV", "HV"]

# Software-only declaration of which way the front-end jumper is physically
# set - see calib.py's own module docstring (STEM-125-14 has no
# software-readable jumper sense line at all, matching the vendor's own
# rp_AcqSetGain design). Defaults to LV on every boot (calib.apply_calibration
# applies the LV path at startup) - not persisted across a restart, since
# the physical jumper doesn't move on its own and this project's near-term
# use is LV-only; re-toggle after a reboot if you're actually running HV.
_gain_mode = {"a": "LV", "b": "LV"}


class IoCalib(BaseModel):
    gain: float | None = None  # fraction, 1.0 = unity - see gain_a's own Q1.15 meaning
    offset: int | None = None  # raw ADC/DAC-scale counts
    # 2026-09-16: single "bypass" (skip calibration+filter entirely) split
    # into two independent bits - calibration and filtering both always run,
    # this just picks which point in that pipeline gets output (regmap/
    # io.toml has the full rationale). skip_calib forces raw output
    # regardless of skip_filter - there is no filtered-but-uncalibrated tap.
    skip_calib: bool | None = None
    skip_filter: bool | None = None
    # Equalization-filter coefficients - raw fixed-point (Q18.0/Q25.0, i.e.
    # plain integers, no fractional bits despite the Q-notation), not a
    # cutoff-Hz knob - see aa's own doc below for why no derived-unit
    # conversion exists here yet.
    aa: int | None = None
    bb: int | None = None
    kk: int | None = None
    pp: int | None = None


@router.post("/{channel}/calib")
@gui_property({
    "gain": "Gain fraction, 1.0 = unity - see gain_a's own Q1.15 meaning, not a voltage.",
    "offset": {"doc": "Not a voltage - same scale as the raw ADC reading.", "unit": "counts"},
    "skip_calib": "Output the raw ADC value instead of the calibrated/filtered pipeline - takes "
                  "priority over skip_filter (there is no filtered-but-uncalibrated tap).",
    "skip_filter": "Output the calibrated-but-unfiltered value instead of the full pipeline "
                   "(ignored if skip_calib is also set).",
    "aa": "Equalization filter coefficient AA (FIR stage), raw fixed-point. No single "
          "'no effect' combination exists for aa/bb/kk/pp together - use skip_filter (or "
          "skip_calib) for a true no-op.",
    "bb": "Equalization filter coefficient BB (FIR stage), raw fixed-point.",
    "kk": "Equalization filter coefficient KK (final scale stage), raw fixed-point.",
    "pp": "Equalization filter coefficient PP (second IIR stage), raw fixed-point.",
})
def set_io_calib(channel: state.Channel, body: IoCalib):
    channel = state.channel_or_400(channel)
    result = {}

    if body.gain is not None:
        setattr(regs, f"gain_{channel}", body.gain)
        result["gain"] = getattr(regs, f"gain_{channel}")

    if body.offset is not None:
        setattr(regs, f"offset_{channel}", body.offset)
        result["offset"] = getattr(regs, f"offset_{channel}")

    if body.skip_calib is not None:
        setattr(regs, f"skip_calib_{channel}", body.skip_calib)
        result["skip_calib"] = body.skip_calib

    if body.skip_filter is not None:
        setattr(regs, f"skip_filter_{channel}", body.skip_filter)
        result["skip_filter"] = body.skip_filter

    for field in ("aa", "bb", "kk", "pp"):
        value = getattr(body, field)
        if value is not None:
            setattr(regs, f"{field}_{channel}", value)
            result[field] = getattr(regs, f"{field}_{channel}")

    return {"channel": channel, **result}


@router.get("/{channel}/calib")
def get_io_calib(channel: state.Channel):
    channel = state.channel_or_400(channel)
    return {
        "channel": channel,
        "gain": getattr(regs, f"gain_{channel}"),
        "offset": getattr(regs, f"offset_{channel}"),
        "skip_calib": getattr(regs, f"skip_calib_{channel}"),
        "skip_filter": getattr(regs, f"skip_filter_{channel}"),
        "aa": getattr(regs, f"aa_{channel}"),
        "bb": getattr(regs, f"bb_{channel}"),
        "kk": getattr(regs, f"kk_{channel}"),
        "pp": getattr(regs, f"pp_{channel}"),
    }


########################################################################
# LV/HV gain mode - a software-only declaration of which way the front-end
# jumper is physically set (see calib.py's own module docstring for why
# this can never be sensed on this hardware). Toggling re-derives and
# rewrites gain_{channel}/offset_{channel} from the EEPROM's LV/HV fields.
########################################################################

class GainModeConfig(BaseModel):
    mode: GainMode


@router.post("/{channel}/gain-mode")
@gui_property({
    "mode": "Which way the front-end attenuation jumper is physically set - LV (1:1, +-1V) or HV "
            "(1:20, +-20V). Software can't sense the jumper on this hardware, only be told - set this "
            "to match whatever you actually set on the board. Re-derives gain/offset from the "
            "calibration EEPROM's LV or HV fields.",
})
def set_io_gain_mode(channel: state.Channel, body: GainModeConfig):
    channel = state.channel_or_400(channel)
    result = calib.set_gain_mode(channel, body.mode)
    if result is None:
        raise HTTPException(status_code=503,
                             detail=f"could not read calibration EEPROM for channel {channel} ({body.mode}) - "
                                    "gain/offset left unchanged, see board-service logs")
    _gain_mode[channel] = body.mode
    return {"channel": channel, "mode": body.mode, **result}


@router.get("/{channel}/gain-mode")
def get_io_gain_mode(channel: state.Channel):
    channel = state.channel_or_400(channel)
    return {"channel": channel, "mode": _gain_mode[channel]}


########################################################################
# DAC mixer (rtl dac_mix.v): one adder / subtractor / multiplier per DAC channel between the router
# and the DAC. The main stream is the router's io_dac_<ch> destination, the aux operand is the
# router's io_dac_<ch>_aux destination or a constant register.
########################################################################

DacMixOp = Literal["bypass", "add", "sub", "multiply"]
DacAuxSource = Literal["router", "constant"]
DAC_MIX_LATENCY_CLOCKS = {"bypass": 0, "add": 1, "sub": 1, "multiply": 3}   # extra, beyond the DAC register


class DacMixerConfig(BaseModel):
    mode: DacMixOp | None = None
    aux_source: DacAuxSource | None = None
    constant: float | None = None      # +-1.0 = full scale; for multiply a factor, 1.0 ~ 0x7FFF


def _dac_mixer_state(channel):
    mode = getattr(regs, f"dac_mode_{channel}")
    return {
        "channel": channel,
        "mode": mode,
        "aux_source": getattr(regs, f"dac_aux_src_{channel}"),
        "constant": getattr(regs, f"dac_const_{channel}") / 32768,
        "saturated": bool(getattr(regs, f"sat_{channel}")),
        "extra_latency_clocks": DAC_MIX_LATENCY_CLOCKS.get(mode, 0),
    }


@router.post("/{channel}/dac-mixer")
@gui_property({
    "mode": "What the DAC does with the router's main stream and the aux operand. bypass: DAC = main, "
            "nothing in the path, no extra latency. add / sub: main +/- aux, saturated, +1 clock. "
            "multiply: main * aux (aux as a factor, 1.0 = full scale), saturated, +3 clocks. Comes up "
            "in bypass after every restart, on purpose.",
    "aux_source": "router: the stream routed to this DAC's aux destination in the Router tab (0 when "
                  "nothing is routed there - so multiply with nothing routed mutes the output). "
                  "constant: the constant below.",
    "constant": "Constant aux operand, +-1.0 = full scale (for multiply a factor; 1.0 is 0.99997).",
})
def set_io_dac_mixer(channel: state.Channel, body: DacMixerConfig):
    channel = state.channel_or_400(channel)
    if body.constant is not None:
        setattr(regs, f"dac_const_{channel}", round(max(-1.0, min(32767 / 32768, body.constant)) * 32768))
    if body.aux_source is not None:
        setattr(regs, f"dac_aux_src_{channel}", body.aux_source)
    if body.mode is not None:
        setattr(regs, f"dac_mode_{channel}", body.mode)
    return _dac_mixer_state(channel)


@router.get("/{channel}/dac-mixer")
def get_io_dac_mixer(channel: state.Channel):
    return _dac_mixer_state(state.channel_or_400(channel))


@router.post("/dac-mixer/clear-flags")
@gui_action("Clear DAC Mixer Flags", doc="Clear the sticky saturation flags of the DAC mixers.")
def clear_io_dac_mixer_flags():
    regs.dac_clear = True
    return {"cleared": True}
