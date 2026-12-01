"""ASG2 (arbitrary signal generator, rptile2/new_asg.md redesign) convenience
API - human-unit frequency/amplitude/offset config, waveform table loading
(built-in shapes, a named custom-waveform library, or an arbitrary one-shot
table), a sine-wave one-shot convenience call, arm/trigger control, and a
scaled signal-preview readback, on top of the generic regmap-driven register
endpoints in main.py.

Replaces modules/asg.py wholesale (2026-09-09), mirroring the FPGA side's
own in-place rp_asg -> rp_asg2 replacement (same router source slots
asg_a/asg_b, same physical register window) - not a new module living
alongside the old one. Keeps the same /api/asg URL prefix for continuity;
only the underlying hardware register layout changed.

What's the same: frequency/amplitude/DC-offset config, waveform table
loading (built-in/custom/CSV upload), the sine convenience call, signal
preview.

What's genuinely simpler now: the phase accumulator is a single 32-bit
register (no more step/step_lo split), the table is a fixed 16384 depth (no
more size_a), and triggering no longer needs the old rst_a-then-sw_trig
unstick dance (ASG2's arm/cyc_start FSM doesn't have that bug class -
see rptile2/new_asg.md and asg2_ch_tb.sv's own re-arm test coverage).

What's new: arm/rearm (a channel can now be armed and wait indefinitely for
an external trigger, or auto-rearm itself after each repeat sequence
finishes - neither was possible before), a start_phase_deg config (the old
ASG's ofs_a repurposed as a genuine phase-accumulator starting phase -
loaded fresh at the start of EVERY burst in a sequence, not just the
first, so it's useful for e.g. generating a synchronized quadrature pair
by running two channels at the same step with a 90-degree start_phase_deg
difference), and a /status readback of the live FSM state.

What's dropped (confirmed with the user, not an oversight): rdly_mode
(inter-burst constant-value source select), first/last-value shaping (the
gated output rides on the dc offset now instead), the LFSR noise generator,
and external-gated repetition (rgate) - none carried forward to ASG2's RTL
redesign. See rptile2/new_asg.md and asg2_ch.sv's own header comment for the
rationale.
"""
import csv
import io
import math
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

import persistence
import state
import trigger_bus
import waveform_library
from generated.asg2 import regs
from gui_action import gui_action, gui_property

router = APIRouter(prefix="/api/asg", tags=["asg"])


# Fixed board clock the ASG's phase accumulator runs on (Plan.md decision
# #36) - not something a caller can configure, so it's a constant here
# rather than a request parameter.
ASG_DAC_CLK_HZ = 125_000_000

# Table depth is FIXED at 2**14 entries (no more size_a to shorten the
# effective sweep, unlike the old ASG - see this module's own docstring).
# step_a/ofs_a are both UQ14.18 (asg2.toml) - regmap.py's QFormat layer
# (which every setattr/getattr on `regs` goes through) expects and returns
# values already in that format's own "natural" units (raw/2**18), NOT raw
# bit patterns. One full raw 2**32 accumulator cycle is exactly
# ASG_TABLE_DEPTH in these natural units (2**32 / 2**18 == 2**14), so both
# the frequency math below and _set_asg_start_phase further down are
# expressed directly in table-index units, never raw bits.
ASG_TABLE_DEPTH = 1 << 14


def _set_asg_frequency(channel, frequency_hz):
    """Shared by set_asg_config and the sine convenience endpoint below.
    Much simpler than the old ASG's version: with a single fixed-depth
    table and one 32-bit phase-accumulator register, one full sweep is
    always exactly ASG_TABLE_DEPTH natural units - no table-depth-
    dependent scaling needed any more (see the module-constant comment
    above for the unit convention)."""
    if frequency_hz < 0:
        raise HTTPException(status_code=400, detail="frequency_hz must be >= 0")
    step_natural = frequency_hz * ASG_TABLE_DEPTH / ASG_DAC_CLK_HZ
    # Top bit (raw bit 31, the integer part's own top bit) must stay 0
    # (asg2.toml's own step_a note - a nonzero top bit aliases the output)
    # - clamp in natural units: raw < 2**31  <=>  natural < ASG_TABLE_DEPTH/2.
    step_natural = state.clamp(step_natural, 0.0, (ASG_TABLE_DEPTH / 2) - (1 / (1 << 18)))
    setattr(regs, f"step_{channel}", step_natural)
    return _current_frequency_hz(channel)


def _current_frequency_hz(channel):
    step_natural = getattr(regs, f"step_{channel}")
    return step_natural * ASG_DAC_CLK_HZ / ASG_TABLE_DEPTH


def _set_asg_start_phase(channel, phase_deg):
    """ofs_{channel} is a table-index-units float once decoded through its
    own UQ14.18 register format (regmap.py's QFormat) - 0.0 to just under
    ASG_TABLE_DEPTH. Re-expressed here in degrees (0-360, wrapping) since
    that's the natural unit for the quadrature-pair use case this was
    reinstated for (rptile2/new_asg.md) - two channels at the same
    frequency, 90 degrees apart, generate a synchronized sin/cos pair with
    no drift (both phase accumulators step identically every cycle)."""
    table_index = (phase_deg % 360.0) / 360.0 * ASG_TABLE_DEPTH
    setattr(regs, f"ofs_{channel}", table_index)


def _current_start_phase_deg(channel):
    table_index = getattr(regs, f"ofs_{channel}")
    return table_index / ASG_TABLE_DEPTH * 360.0


class AsgConfig(BaseModel):
    frequency_hz: float | None = None
    amplitude: float | None = None  # gain fraction, 1.0 = unity - see amp_a's own Q1.13 meaning, not a voltage
    offset: float | None = None  # +-1.0 = full scale (dc_a's own Q1.15 meaning), not a voltage - DC offset, NOT phase
    start_phase_deg: float | None = None  # phase-accumulator basic-state phase, 0-360 - see _set_asg_start_phase
    rearm: bool | None = None  # auto-rearm once a repeat sequence finishes


@router.post("/{channel}/config")
@gui_property({
    "frequency_hz": {
        "doc": "Output frequency. One 32-bit phase-accumulator register, one full sweep of the fixed "
        "16384-entry table per 2**32 accumulator counts.",
        "unit": "Hz",
    },
    "amplitude": "Gain fraction, 1.0 = unity - see amp_a's own Q1.13 meaning, not a voltage.",
    "offset": "DC offset, +-1.0 = full scale (same scale as the waveform table) - not a voltage, not phase.",
    "start_phase_deg": {
        "doc": "Phase-accumulator basic-state phase, loaded fresh at the start of every burst in a sequence "
        "(not just the first). Two channels at the same frequency with a 90-degree difference here generate "
        "a synchronized sin/cos pair.",
        "unit": "deg",
    },
    "rearm": "Auto-rearm: the channel re-arms itself the instant its repeat sequence finishes, so the next "
    "trigger-bus event alone starts a fresh sequence with no software intervention.",
})
def set_asg_config(channel: state.Channel, body: AsgConfig):
    """Only touches the registers implied by the fields actually given.
    Deliberately does NOT arm or trigger the channel - call POST
    /{channel}/arm and/or /{channel}/trigger (or use /sine, which triggers
    directly) to actually (re)start output."""
    channel = state.channel_or_400(channel)
    result = {}

    if body.frequency_hz is not None:
        result["frequency_hz"] = _set_asg_frequency(channel, body.frequency_hz)

    if body.amplitude is not None:
        if body.amplitude < 0:
            raise HTTPException(status_code=400, detail="amplitude must be >= 0")
        setattr(regs, f"amp_{channel}", body.amplitude)
        result["amplitude"] = getattr(regs, f"amp_{channel}")

    if body.offset is not None:
        setattr(regs, f"dc_{channel}", body.offset)
        result["offset"] = getattr(regs, f"dc_{channel}")

    if body.start_phase_deg is not None:
        _set_asg_start_phase(channel, body.start_phase_deg)
        result["start_phase_deg"] = _current_start_phase_deg(channel)

    if body.rearm is not None:
        setattr(regs, f"rearm_{channel}", body.rearm)
        result["rearm"] = getattr(regs, f"rearm_{channel}")

    return {"channel": channel, **result}


@router.get("/{channel}/config")
def get_asg_config(channel: state.Channel):
    channel = state.channel_or_400(channel)
    return {
        "channel": channel,
        "frequency_hz": _current_frequency_hz(channel),
        "amplitude": getattr(regs, f"amp_{channel}"),
        "offset": getattr(regs, f"dc_{channel}"),
        "start_phase_deg": _current_start_phase_deg(channel),
        "rearm": getattr(regs, f"rearm_{channel}"),
        "table_depth": ASG_TABLE_DEPTH,
        "waveform": _waveform_key(channel),
    }


ChannelBOutSel = Literal["waveform", "phase_acc_a"]


class ChannelBOutSelConfig(BaseModel):
    out_select: ChannelBOutSel


@router.post("/b/out-select")
@gui_property({
    "out_select": "Channel B's DAC-facing stream source: 'waveform' (default) is channel B's own "
    "table-driven output; 'phase_acc_a' instead carries channel A's live 16-bit phase accumulator, so "
    "one ASG2 instance can drive a physical stimulus on channel A while exposing A's exact phase "
    "reference to a downstream consumer (e.g. iqd, via the router's asg_b source) without a second "
    "ASG2 instance. Channel-B-only - channel A has no equivalent mux.",
})
def set_asg2_b_out_select(body: ChannelBOutSelConfig):
    regs.out_sel_b = body.out_select
    return {"out_select": regs.out_sel_b}


@router.get("/b/out-select")
def get_asg2_b_out_select():
    return {"out_select": regs.out_sel_b}


@router.get("/{channel}/status")
def get_asg_status(channel: state.Channel):
    """Live FSM state readback - new in ASG2, no equivalent existed before
    (the old ASG had no armed/cyc_active/rep_finished concept). Useful for
    a GUI polling whether an armed channel is still waiting for a trigger,
    mid-burst, or has finished its repeat sequence."""
    channel = state.channel_or_400(channel)
    return {
        "channel": channel,
        "armed": getattr(regs, f"armed_{channel}"),
        "cyc_active": getattr(regs, f"cyc_active_{channel}"),
        "rep_finished": getattr(regs, f"rep_finished_{channel}"),
    }


# This module's own dedicated bit on the shared 16-bit trigger bus (Plan.md
# decision #43's allocation) - not a register value, a bit position, so it's
# a plain constant here rather than something read from regs.
ASG_SW_TRIG_BIT = 1 << 6


def _ensure_sw_trig_mask(channel):
    mask_attr = f"trig_mask_{channel}"
    if not (getattr(regs, mask_attr) & ASG_SW_TRIG_BIT):
        setattr(regs, mask_attr, getattr(regs, mask_attr) | ASG_SW_TRIG_BIT)


@router.post("/{channel}/arm")
@gui_action("Arm", doc="Arm the channel (return it to its basic state, gate its output) and wait for a trigger - does not fire one itself. Use this to arm now and wait for an external trigger source later; use /trigger for the common case of arming and firing immediately.")
def arm_asg(channel: state.Channel):
    """Bare arm, no trigger - new capability in ASG2 (the old ASG had no
    separate arm/trigger split, so this had no equivalent before). Ensures
    this channel's own trig_mask includes ASG's sw_trig bus bit is NOT
    touched here on purpose - arming without also wiring up a trigger
    source (software or external) would otherwise silently do nothing."""
    channel = state.channel_or_400(channel)
    setattr(regs, f"arm_{channel}", True)
    return {"channel": channel, "armed": True}


def _trigger_channel(channel):
    """Arms and immediately fires the channel's software trigger via the
    shared trigger bus (Plan.md decision #43). Genuinely simpler than the
    old ASG's version: ASG2's arm/cyc_start FSM cleanly supports repeated
    re-triggering with no equivalent of the old dac_rep-stuck-in-continuous-
    mode bug (see asg2_ch_tb.sv's own T5/T6 re-arm/auto-rearm test coverage)
    - no rst-then-unstick dance needed any more, just arm then pulse
    sw_trig."""
    _ensure_sw_trig_mask(channel)
    setattr(regs, f"arm_{channel}", True)
    regs.sw_trig = True


@router.post("/{channel}/trigger")
@gui_action("Trigger", doc="Arm and immediately (re)start the channel's output from its currently-configured table/frequency/amplitude/phase.")
def trigger_asg(channel: state.Channel):
    channel = state.channel_or_400(channel)
    _trigger_channel(channel)
    return {"channel": channel, "triggered": True}


@router.post("/sw-trigger")
@gui_action("Pulse SW Trigger", doc="Publish a one-cycle pulse on this module's own dedicated shared-trigger-bus bit (Plan.md decision #43), independent of any channel's own arm state. Only reaches a channel if that channel is currently armed AND its own trig_mask includes this bit; unlike /{channel}/trigger, does not itself arm any channel or set up its mask.")
def pulse_asg_sw_trigger():
    regs.sw_trig = True
    return {"triggered": True}


def _start_channels(channels):
    """Arms every given channel, then ONE software-trigger pulse for all of them, so two
    channels (a quadrature pair, say) start on the very same clock."""
    for channel in channels:
        _ensure_sw_trig_mask(channel)
        setattr(regs, f"arm_{channel}", True)
    regs.sw_trig = True


@router.post("/start-both")
@gui_action("Start Both", doc="Make both channels respond to the ASG software trigger, arm both, then fire one "
                              "software trigger, so they start on the same clock (the start phases set per "
                              "channel still apply).")
def start_both():
    _start_channels(("a", "b"))
    return {"started": ["a", "b"]}


########################################################################
# Trigger sources per channel: which bits of the shared trigger bus start an armed channel.
########################################################################

class TriggerSources(BaseModel):
    sources: list[str]    # names from trigger_bus.SOURCES; every other bit is cleared


def _triggers_state(channel):
    mask = getattr(regs, f"trig_mask_{channel}")
    return {
        "channel": channel,
        "mask": mask,
        "sources": [{"name": name, "bit": bit, "label": label, "enabled": bool(mask & (1 << bit))}
                    for name, bit, label in trigger_bus.SOURCES],
        "other_bits": mask & ~sum(1 << bit for _, bit, _ in trigger_bus.SOURCES),   # bits with no producer here
    }


@router.get("/{channel}/triggers")
def get_triggers(channel: state.Channel):
    return _triggers_state(state.channel_or_400(channel))


@router.post("/{channel}/triggers")
def set_triggers(channel: state.Channel, body: TriggerSources):
    channel = state.channel_or_400(channel)
    unknown = [n for n in body.sources if n not in trigger_bus.BIT_BY_NAME]
    if unknown:
        raise HTTPException(status_code=400, detail=f"unknown trigger sources {unknown}, valid: {list(trigger_bus.BIT_BY_NAME)}")
    mask = 0
    for name in body.sources:
        mask |= 1 << trigger_bus.BIT_BY_NAME[name]
    setattr(regs, f"trig_mask_{channel}", mask)
    return _triggers_state(channel)


PERSIST_KEY_ALWAYS_ON = "asg.always_on"


class AlwaysOn(BaseModel):
    enabled: bool


@router.get("/always-on")
def get_always_on():
    return {"enabled": bool(persistence.get_blob(PERSIST_KEY_ALWAYS_ON, False))}


@router.post("/always-on")
@gui_action("Always On", doc="When on, both channels are armed and triggered by the board service itself at "
                             "start-up, after the saved table and settings are restored - the ASG outputs its last "
                             "signal after a reboot without anybody pressing a button.")
def set_always_on(body: AlwaysOn):
    persistence.set_blob(PERSIST_KEY_ALWAYS_ON, True if body.enabled else None)
    return get_always_on()


########################################################################
# ASG waveform loading - the actual samples the table plays back.
# /{channel}/config alone only sets playback rate/scale; without writing
# real values into the table (reset default: all zero) there is no
# waveform to play regardless of what config says.
########################################################################

# The table is addressed as a raw memory alias at these module-relative
# byte offsets (asg2_core.sv's own 0x1zzzz/0x2zzzz casez-decoded windows,
# not TOML-generated registers - see regmap/asg2.toml's own header
# comment), one 32-bit-aligned word per sample even though only the low 16
# bits are meaningful. Not a regmap register, so there's no level-2 typed
# attribute for it - this stays raw offset access.
ASG_TABLE_BASE = {"a": 0x10000, "b": 0x20000}
ASG_SAMPLE_MIN, ASG_SAMPLE_MAX = -(1 << 15), (1 << 15) - 1

# Peak table value used by the built-in shape generators and the sine
# convenience endpoint - matches the table's own full 16-bit range.
ASG_TABLE_FULL_SCALE = (1 << 15) - 1


def _tiled_table(samples):
    """Validated samples, tiled to the full table depth (see the comment below)."""
    n = len(samples)
    if n < 1 or n > ASG_TABLE_DEPTH:
        raise HTTPException(status_code=400,
                             detail=f"samples must contain between 1 and {ASG_TABLE_DEPTH} values")
    for sample in samples:
        if not (ASG_SAMPLE_MIN <= sample <= ASG_SAMPLE_MAX):
            raise HTTPException(status_code=400,
                                 detail=f"sample {sample} out of 16-bit signed range")

    # ASG2's table is a FIXED ASG_TABLE_DEPTH (16384) - there's no size_a
    # register to shorten the effective sweep any more (removed in the
    # RTL redesign - see this module's own docstring). A waveform shorter
    # than the full table is tiled (repeated) to fill it exactly - this
    # preserves the waveform's shape and periodicity (a single-sample
    # discontinuity at most, once per full table sweep, if ASG_TABLE_DEPTH
    # isn't an exact multiple of n - not silence for the rest of the
    # table, which repeating the raw upload would otherwise produce).
    if n < ASG_TABLE_DEPTH:
        samples = [samples[i % n] for i in range(ASG_TABLE_DEPTH)]
    return samples


def _write_table_words(channel, tiled):
    base = ASG_TABLE_BASE[channel]

    def write_all():
        for i, sample in enumerate(tiled):
            state.register_access.write_offset("asg2", base + i * 4, sample & 0xFFFF)

    state.run_hardware_op(write_all)


def _write_asg_table(channel, samples, source):
    """`source` says where the samples came from, for persistence: {"kind": "builtin", "value": "sine"},
    {"kind": "custom", "value": <library id>} or {"kind": "samples"} (arbitrary upload - the samples
    themselves are stored then). Written back after a reboot (see _restore_tables)."""
    _write_table_words(channel, _tiled_table(samples))
    record = dict(source)
    if source["kind"] == "samples":
        record["samples"] = list(samples)
    persistence.set_blob(f"asg.wave_{channel}", record)


def _waveform_key(channel):
    """The GUI's waveform-select key for what was loaded last ("builtin:sine", "custom:<id>"), None if
    unknown or an arbitrary upload."""
    record = persistence.get_blob(f"asg.wave_{channel}")
    if not record or record["kind"] not in ("builtin", "custom"):
        return None
    return f"{record['kind']}:{record['value']}"


def _restore_tables(log):
    """Write the saved waveform tables back (the FPGA starts with all-zero tables) and honour "always on".
    A service restart without a reboot leaves the hardware as it was, so a spread of table entries is
    compared first and nothing is rewritten (a running table would glitch) when they match."""
    for channel in ("a", "b"):
        record = persistence.get_blob(f"asg.wave_{channel}")
        if not record:
            continue
        try:
            if record["kind"] == "builtin":
                samples = _builtin_table(record["value"])
            elif record["kind"] == "custom":
                data = waveform_library.get_waveform(record["value"])
                if data is None:
                    log(f"asg2: saved waveform for channel {channel} ({record['value']}) is gone from the library")
                    continue
                samples = data["samples"]
            else:
                samples = record["samples"]
            tiled = _tiled_table(samples)
        except HTTPException as e:
            log(f"asg2: cannot restore the waveform of channel {channel}: {e.detail}")
            continue
        probe = range(0, ASG_TABLE_DEPTH, 256)
        have = []

        def read_probe():
            for i in probe:
                have.append(state.register_access.read_offset("asg2", ASG_TABLE_BASE[channel] + i * 4) & 0xFFFF)

        state.run_hardware_op(read_probe)
        if all(h == (tiled[i] & 0xFFFF) for h, i in zip(have, probe)):
            continue
        _write_table_words(channel, tiled)
        log(f"asg2: waveform table of channel {channel} restored")

    if persistence.get_blob(PERSIST_KEY_ALWAYS_ON, False):
        # a channel that is armed, running or finished was not reset (service restart only) - leave it
        idle = [c for c in ("a", "b")
                if not (getattr(regs, f"armed_{c}") or getattr(regs, f"cyc_active_{c}")
                        or getattr(regs, f"rep_finished_{c}"))]
        if idle:
            _start_channels(idle)
            log(f"asg2: always on - started channel(s) {', '.join(idle)}")


persistence.register_restorer(_restore_tables)


class WaveformLoad(BaseModel):
    samples: list[int]  # signed 16-bit, same scale as the eventual DAC output


@router.post("/{channel}/waveform")
@gui_action("Load Waveform", doc="Load an arbitrary waveform table (tiled to fill the full 16384-entry table if shorter).")
def load_asg_waveform(channel: state.Channel, body: WaveformLoad):
    """Does not trigger the channel - call /{channel}/trigger afterward to
    start output."""
    channel = state.channel_or_400(channel)
    _write_asg_table(channel, body.samples, {"kind": "samples"})
    return {"channel": channel, "samples_loaded": len(body.samples)}


class SineConfig(BaseModel):
    frequency_hz: float
    amplitude: float = 1.0  # gain fraction applied via amp_a, 1.0 = unity - not a table rewrite
    offset: float = 0.0  # DC offset via dc_a, +-1.0 = full scale


@router.post("/{channel}/sine")
@gui_action("Play Sine", doc="Generate a full-table sine wave, load it, configure and trigger the channel.")
def set_asg_sine(channel: state.Channel, body: SineConfig):
    """Convenience wrapper for the single most common case: generates a
    full-table-depth sine wave (peak = ASG_TABLE_FULL_SCALE), loads it,
    configures frequency/amplitude/offset, and triggers the channel - lets
    a sine wave reach a real DAC output in one call."""
    channel = state.channel_or_400(channel)
    if body.frequency_hz < 0:
        raise HTTPException(status_code=400, detail="frequency_hz must be >= 0")
    if body.amplitude < 0:
        raise HTTPException(status_code=400, detail="amplitude must be >= 0")

    samples = [
        round(ASG_TABLE_FULL_SCALE * math.sin(2 * math.pi * i / ASG_TABLE_DEPTH))
        for i in range(ASG_TABLE_DEPTH)
    ]
    _write_asg_table(channel, samples, {"kind": "builtin", "value": "sine"})
    actual_frequency_hz = _set_asg_frequency(channel, body.frequency_hz)

    setattr(regs, f"amp_{channel}", body.amplitude)
    setattr(regs, f"dc_{channel}", body.offset)

    _trigger_channel(channel)

    return {
        "channel": channel,
        "frequency_hz": actual_frequency_hz,
        "amplitude": getattr(regs, f"amp_{channel}"),
        "offset": getattr(regs, f"dc_{channel}"),
        "triggered": True,
    }


########################################################################
# Built-in waveform shapes - the level4 GUI's "wave type" dropdown. Each
# generator always fills the FULL table depth (ASG_TABLE_DEPTH) - custom/
# uploaded waveforms (below) may be shorter and get tiled to fill it (see
# _write_asg_table). Pure functions of the shape alone, so each is computed
# once and cached rather than regenerated per request.
########################################################################

def _sine_table(n):
    return [round(ASG_TABLE_FULL_SCALE * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _square_table(n):
    return [ASG_TABLE_FULL_SCALE if i < n / 2 else -ASG_TABLE_FULL_SCALE for i in range(n)]


def _triangle_table(n):
    samples = []
    for i in range(n):
        phase = i / n
        if phase < 0.25:
            y = 4 * phase
        elif phase < 0.75:
            y = 2 - 4 * phase
        else:
            y = -4 + 4 * phase
        samples.append(round(ASG_TABLE_FULL_SCALE * y))
    return samples


def _sawtooth_up_table(n):
    return [round(ASG_TABLE_FULL_SCALE * (-1 + 2 * i / n)) for i in range(n)]


def _sawtooth_down_table(n):
    return [round(ASG_TABLE_FULL_SCALE * (1 - 2 * i / n)) for i in range(n)]


_BUILTIN_GENERATORS = {
    "sine": _sine_table,
    "square": _square_table,
    "triangle": _triangle_table,
    "sawtooth_up": _sawtooth_up_table,
    "sawtooth_down": _sawtooth_down_table,
}
_builtin_table_cache = {}

# Keep in sync with _BUILTIN_GENERATORS' keys by hand - a real Literal
# (rather than plain `str`) so state.py's manifest builder can offer the GUI
# a select for BuiltinWaveform.wave_type instead of free text.
WaveType = Literal["sine", "square", "triangle", "sawtooth_up", "sawtooth_down"]


def _builtin_table(wave_type):
    if wave_type not in _BUILTIN_GENERATORS:
        raise HTTPException(status_code=400,
                             detail=f"unknown wave_type '{wave_type}', must be one of {sorted(_BUILTIN_GENERATORS)}")
    if wave_type not in _builtin_table_cache:
        _builtin_table_cache[wave_type] = _BUILTIN_GENERATORS[wave_type](ASG_TABLE_DEPTH)
    return _builtin_table_cache[wave_type]


@router.get("/waveform-types")
def list_waveform_types():
    """Static shape list for the GUI's waveform manager (alongside the
    uploaded/named library below) - not board/channel state, so no
    hardware access involved."""
    return [{"wave_type": wave_type} for wave_type in _BUILTIN_GENERATORS]


@router.get("/waveform-types/{wave_type}")
def get_waveform_type(wave_type: str):
    """One period of a built-in shape, same {samples} shape as a library
    entry (GET /waveforms/{id}) - lets the GUI preview a built-in the same
    way it previews a custom upload."""
    return {"wave_type": wave_type, "samples": _builtin_table(wave_type)}


class BuiltinWaveform(BaseModel):
    wave_type: WaveType


@router.post("/{channel}/waveform/builtin")
@gui_action("Load Built-in Waveform", doc="Load a full-table-depth sine/square/triangle/sawtooth shape.")
def load_builtin_waveform(channel: state.Channel, body: BuiltinWaveform):
    """Does not trigger and does not touch frequency/amplitude/offset -
    same division of responsibility as load_asg_waveform. The GUI is
    expected to follow this with /trigger to actually start output."""
    channel = state.channel_or_400(channel)
    samples = _builtin_table(body.wave_type)
    _write_asg_table(channel, samples, {"kind": "builtin", "value": body.wave_type})
    return {"channel": channel, "wave_type": body.wave_type, "samples_loaded": len(samples)}


########################################################################
# Custom waveform library - named CSV-uploaded tables, stored independently
# of any channel (waveform_library.py) and loaded onto a channel's table on
# demand, same as a built-in shape.
########################################################################

@router.post("/waveforms")
async def upload_waveform(name: str = Form(...), file: UploadFile = File(...)):
    """CSV -> named table entry in the library (not loaded onto any channel
    yet - see /{channel}/waveform/custom/{id}). Accepts one value per
    cell/line, comma- or newline-separated, ignoring blank/non-numeric
    cells (so a header row is silently skipped rather than rejected).

    Range convention: if every value's magnitude is <= 1.0, the file is
    treated as normalized float samples and scaled to ASG_TABLE_FULL_SCALE
    - the SAME peak the built-in shapes use, so amp_a's gain means "full
    scale" consistently regardless of which waveform is loaded. Otherwise
    values are treated as literal raw counts and validated against the
    table's 16-bit signed range."""
    raw_text = (await file.read()).decode("utf-8", errors="replace")
    values = []
    for row in csv.reader(io.StringIO(raw_text)):
        for cell in row:
            cell = cell.strip()
            if not cell:
                continue
            try:
                values.append(float(cell))
            except ValueError:
                continue  # header/non-numeric cell - skip rather than reject the whole file
    if not values:
        raise HTTPException(status_code=400, detail="no numeric samples found in CSV")
    if len(values) > ASG_TABLE_DEPTH:
        raise HTTPException(status_code=400,
                             detail=f"waveform has {len(values)} samples, max is {ASG_TABLE_DEPTH}")

    if all(abs(v) <= 1.0 for v in values):
        samples = [round(ASG_TABLE_FULL_SCALE * v) for v in values]
    else:
        samples = [round(v) for v in values]
        for sample in samples:
            if not (ASG_SAMPLE_MIN <= sample <= ASG_SAMPLE_MAX):
                raise HTTPException(status_code=400,
                                     detail=f"sample {sample} out of 16-bit signed range")

    return waveform_library.save_waveform(name, samples)


@router.get("/waveforms")
def list_waveforms():
    return waveform_library.list_waveforms()


@router.get("/waveforms/{waveform_id}")
def get_waveform(waveform_id: str):
    data = waveform_library.get_waveform(waveform_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"unknown waveform '{waveform_id}'")
    return data


@router.delete("/waveforms/{waveform_id}")
def delete_waveform(waveform_id: str):
    if not waveform_library.delete_waveform(waveform_id):
        raise HTTPException(status_code=404, detail=f"unknown waveform '{waveform_id}'")
    return {"deleted": waveform_id}


@router.post("/{channel}/waveform/custom/{waveform_id}")
@gui_action("Load Custom Waveform", doc="Load a named waveform from the library onto this channel.")
def load_custom_waveform(channel: state.Channel, waveform_id: str):
    channel = state.channel_or_400(channel)
    data = waveform_library.get_waveform(waveform_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"unknown waveform '{waveform_id}'")
    _write_asg_table(channel, data["samples"], {"kind": "custom", "value": waveform_id})
    return {"channel": channel, "waveform_id": waveform_id, "name": data["name"], "samples_loaded": len(data["samples"])}


########################################################################
# Signal preview - "what is actually being generated", computed from
# hardware state rather than re-derived in the GUI, so it can never drift
# from what a table-load/config/trigger call actually did.
########################################################################

def _sign_extend_16(value):
    value &= 0xFFFF
    return value - 0x10000 if value & 0x8000 else value


@router.get("/{channel}/waveform/preview")
def get_asg_waveform_preview(channel: state.Channel):
    """One full-table period of the channel's current output, in DAC-scale
    counts, with amp_{channel}/dc_{channel} already applied - not the raw
    table contents (see GET /api/asg/waveforms/{id} for that, which is the
    pre-scaling, channel-independent library entry). There's no more
    per-channel "zero" register to special-case (ASG2 dropped it - set
    amplitude to 0 for the same effect, already handled naturally by the
    scaling math below)."""
    channel = state.channel_or_400(channel)
    base = ASG_TABLE_BASE[channel]

    def read_all():
        return [
            _sign_extend_16(state.register_access.read_offset("asg2", base + i * 4))
            for i in range(ASG_TABLE_DEPTH)
        ]

    raw_samples = state.run_hardware_op(read_all)
    amp = getattr(regs, f"amp_{channel}")
    # dc_{channel} reads back as a +-1.0 full-scale fraction (Q1.15); the samples are 16-bit counts.
    # A gated channel (not triggered yet, between bursts, sequence over) outputs the DC offset alone.
    dc = round(getattr(regs, f"dc_{channel}") * (1 << 15))
    samples = [round(sample * amp) + dc for sample in raw_samples]

    return {
        "channel": channel,
        "samples": samples,
        "frequency_hz": _current_frequency_hz(channel),
        "table_depth": ASG_TABLE_DEPTH,
        "dc": dc,
        # Burst envelope (Plan.md's real, persisted burst registers) - a GUI
        # that always tiled `samples` as one continuous signal would be
        # actively wrong once ncyc_{channel} > 0 (a genuinely one-shot/
        # finite-repeat burst, not continuous output). ncyc=0 means
        # "infinite cycles, play continuously" (asg2.toml's own convention -
        # 0 behaves as infinity throughout ASG2, not just here).
        "ncyc": getattr(regs, f"ncyc_{channel}"),
        "rnum": getattr(regs, f"rnum_{channel}"),
        "rdly_cycles": getattr(regs, f"rdly_{channel}"),
        "rearm": getattr(regs, f"rearm_{channel}"),
        "start_phase_deg": _current_start_phase_deg(channel),
        "armed": getattr(regs, f"armed_{channel}"),
        "cyc_active": getattr(regs, f"cyc_active_{channel}"),
        "rep_finished": getattr(regs, f"rep_finished_{channel}"),
        "dac_clk_hz": ASG_DAC_CLK_HZ,
    }
