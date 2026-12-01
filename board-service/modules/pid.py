"""PID controller convenience API - the controller's settings in physical units (gain ratio, corner
frequencies, nanoseconds) and its status, on top of the generic regmap-driven register endpoints in
main.py. "Level 3" composite functions over "level 2" typed register access (generated/pid.py's `regs`).

What the core does (rptile2/rtl rp_pid: pid_core.sv; sample rate 125 MHz, one sample per clock):

    e   = setpoint - signal                          setpoint: a constant (register) or the stream on in1
    e_f = EWMA(e)                                    y += a (x - y), a = filter_pole / 65536; bypassable
    out = Kp e_f + Ki sum(e_f) + Kd (e_f - e_f_prev) saturated to 16 bits, frozen while the signal is outside
                                                     [gate_low, gate_high]; the accumulator decays then
    out0 = out (or P+I only)    out1 = a debug stream (error, flag, accumulator slices)

Scales, from the arithmetic in pid_core.sv (the error is read 8 bits up in the 25-bit DSP window and the
sum is shifted down by PSR = 22, so one register step of a gain is 2**-14): per clock

    Kp = kp / 2**14                   (dimensionless: kp = 16384 is unity, the testbench checks this)
    Ki = ki / 2**14 per sample        (continuous time: Ki * fs per second, unity-gain frequency Ki fs / 2 pi)
    Kd = kd / 2**14 samples           (the difference of two samples: Kd * T seconds in continuous time)

Relay tuning: with relay_en the output is +-relay_amplitude depending on the sign of the error against
the constant setpoint, P/I/D are bypassed (Astrom-Hagglund); the loop then oscillates around the setpoint
and amplitude and period of that oscillation give the ultimate gain and period (the GUI computes them).
"""
import math

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from generated.pid import regs
from gui_action import gui_action, gui_property

router = APIRouter(prefix="/api/pid", tags=["pid"])

# Compile-time RTL facts (pid_core.sv), not readable from hardware.
CLK_HZ = 125_000_000
GAIN_DIV = 2 ** 14              # one register step of kp / ki / kd
GAIN_MIN, GAIN_MAX = -(1 << 17), (1 << 17) - 1      # 18-bit signed
LATENCY_CYCLES = 7              # in0 -> out0 with the filter on and the full PID (pid_core.sv's D numbering)
LATENCY_FILTER_BYPASS = 1       # cycles saved by bypassing the error filter
LATENCY_PI_ONLY = 1             # cycles saved by tapping P+I only

DEBUG_NAMES = ("error", "flag", "accum_upper", "accum_mid", "accum_lower")


def _clamp_raw(name, raw):
    if not (GAIN_MIN <= raw <= GAIN_MAX):
        raise HTTPException(status_code=400, detail=f"{name} is out of range (the register holds {GAIN_MIN} to {GAIN_MAX} "
                                                    f"in steps of {1 / GAIN_DIV:.3g}, the largest value is {GAIN_MAX / GAIN_DIV:.3f})")
    return int(raw)


def _kp(raw):
    return raw / GAIN_DIV


def _ki_hz(raw):
    return raw / GAIN_DIV * CLK_HZ / (2 * math.pi)


def _kd_ns(raw):
    return raw / GAIN_DIV / CLK_HZ * 1e9


def _filter_cutoff_hz(pole_fraction):
    a = pole_fraction
    if a <= 0:
        return 0.0
    if a >= 1:
        return CLK_HZ / 2.0
    return -CLK_HZ * math.log1p(-a) / (2 * math.pi)


def _pole_for_cutoff(hz):
    a = -math.expm1(-2 * math.pi * hz / CLK_HZ)
    return min(65535, max(0, round(a * 65536))) / 65536.0


########################################################################
# Gains: Kp, the integrator's unity-gain frequency, the D time.
########################################################################

class PidGains(BaseModel):
    kp: float | None = None        # ratio
    ki_hz: float | None = None     # unity-gain frequency of the integrator path alone
    kd_ns: float | None = None     # D time: the D path is kd_ns * s


@router.post("/gains")
@gui_property({
    "kp": {"doc": "Proportional gain, a ratio (1 = unity). One register step is 2^-14, the range about +-8.", "unit": ""},
    "ki_hz": {"doc": "Integral gain as the frequency at which the integrator path alone has unity gain (Ki = 2 pi f). "
                     "One register step is about 1.2 kHz, so slower integration than that is not possible.",
              "unit": "Hz"},
    "kd_ns": {"doc": "Derivative gain as a time: the D path is kd_ns * s. One register step is 0.49 ps, the range about 64 ns.",
              "unit": "ns"},
})
def set_pid_gains(body: PidGains):
    if body.kp is not None:
        regs.kp = _clamp_raw("kp", round(body.kp * GAIN_DIV))
    if body.ki_hz is not None:
        regs.ki = _clamp_raw("ki_hz", round(body.ki_hz * 2 * math.pi / CLK_HZ * GAIN_DIV))
    if body.kd_ns is not None:
        regs.kd = _clamp_raw("kd_ns", round(body.kd_ns * 1e-9 * CLK_HZ * GAIN_DIV))
    return get_pid_gains()


@router.get("/gains")
def get_pid_gains():
    kp, ki, kd = int(regs.kp), int(regs.ki), int(regs.kd)
    return {"kp": _kp(kp), "ki_hz": _ki_hz(ki), "kd_ns": _kd_ns(kd), "kp_raw": kp, "ki_raw": ki, "kd_raw": kd}


########################################################################
# Setpoint, error filter, gate.
########################################################################

class PidSetpoint(BaseModel):
    mode: str | None = None        # "const" or "stream" (in1)
    value: float | None = None     # constant setpoint, fraction of full scale


@router.post("/setpoint")
@gui_property({
    "mode": "Where the setpoint comes from: const = the value below, stream = the signal routed to the setpoint input.",
    "value": {"doc": "Constant setpoint as a fraction of full scale (range -1 to 1).", "unit": ""},
})
def set_pid_setpoint(body: PidSetpoint):
    if body.mode is not None and body.mode not in ("const", "stream"):
        raise HTTPException(status_code=400, detail="mode must be const or stream")
    if body.value is not None and not (-1.0 <= body.value < 1.0):
        raise HTTPException(status_code=400, detail="value must be in [-1, 1)")
    if body.mode is not None:
        regs.setpoint_mode = (body.mode == "stream")
    if body.value is not None:
        regs.setpoint_const = body.value
    return get_pid_setpoint()


@router.get("/setpoint")
def get_pid_setpoint():
    return {"mode": "stream" if regs.setpoint_mode else "const", "value": regs.setpoint_const}


class PidFilter(BaseModel):
    bypass: bool | None = None
    cutoff_hz: float | None = None     # corner of the first-order low-pass on the error


@router.post("/filter")
@gui_property({
    "bypass": "Feed the raw error to P, I and D (one cycle less latency).",
    "cutoff_hz": {"doc": "Corner frequency of the single-pole low-pass on the error (a = 1 - exp(-2 pi f / fs), 16-bit coefficient). "
                         "It adds lag in front of all three terms.", "unit": "Hz"},
})
def set_pid_filter(body: PidFilter):
    if body.cutoff_hz is not None and not (0.0 <= body.cutoff_hz <= CLK_HZ / 2):
        raise HTTPException(status_code=400, detail=f"cutoff_hz must be between 0 and {CLK_HZ / 2:.0f}")
    if body.bypass is not None:
        regs.filter_bypass = body.bypass
    if body.cutoff_hz is not None:
        regs.filter_pole = _pole_for_cutoff(body.cutoff_hz)
    return get_pid_filter()


@router.get("/filter")
def get_pid_filter():
    a = regs.filter_pole
    return {"bypass": bool(regs.filter_bypass), "cutoff_hz": _filter_cutoff_hz(a), "pole": a}


class PidGate(BaseModel):
    low: float | None = None       # fraction of full scale
    high: float | None = None
    decay: float | None = None     # accumulator factor per clock while gated: 0 = reset, 65535/65536 = slowest decay


@router.post("/gate")
@gui_property({
    "low": {"doc": "Lower bound of the valid range of the regulated signal (fraction of full scale). Outside the range the output is frozen.", "unit": ""},
    "high": {"doc": "Upper bound of the valid range of the regulated signal (fraction of full scale).", "unit": ""},
    "decay": {"doc": "While gated the integrator is multiplied by this factor every clock: 0 clears it at once. The largest value, "
                     "65535/65536, still forgets with a time constant of about 0.5 ms (the register cannot hold it perfectly).", "unit": ""},
})
def set_pid_gate(body: PidGate):
    for name in ("low", "high"):
        v = getattr(body, name)
        if v is not None and not (-1.0 <= v < 1.0):
            raise HTTPException(status_code=400, detail=f"{name} must be in [-1, 1)")
    if body.decay is not None and not (0.0 <= body.decay <= 1.0):
        raise HTTPException(status_code=400, detail="decay must be between 0 and 1")
    if body.low is not None:
        regs.gate_low = body.low
    if body.high is not None:
        regs.gate_high = body.high
    if body.decay is not None:
        regs.alpha = min(65535, round(body.decay * 65536)) / 65536.0
    return get_pid_gate()


@router.get("/gate")
def get_pid_gate():
    return {"low": regs.gate_low, "high": regs.gate_high, "decay": regs.alpha}


########################################################################
# Output taps, relay tuning.
########################################################################

class PidMode(BaseModel):
    pi_only: bool | None = None
    debug: str | None = None


@router.post("/mode")
@gui_property({
    "pi_only": "out0 carries P+I only (one cycle less latency, D is left out).",
    "debug": "What out1 carries: error, flag, or one of three 16-bit slices of the 48-bit accumulator (accum_upper / accum_mid / accum_lower).",
})
def set_pid_mode(body: PidMode):
    if body.debug is not None and body.debug not in DEBUG_NAMES:
        raise HTTPException(status_code=400, detail=f"debug must be one of {list(DEBUG_NAMES)}")
    if body.pi_only is not None:
        regs.pi_only = body.pi_only
    if body.debug is not None:
        regs.debug_sel = body.debug
    return get_pid_mode()


@router.get("/mode")
def get_pid_mode():
    return {"pi_only": bool(regs.pi_only), "debug": regs.debug_sel}


class PidRelay(BaseModel):
    enable: bool | None = None
    amplitude: float | None = None     # fraction of full scale


@router.post("/relay")
@gui_property({
    "enable": "Relay-tuning mode: P, I and D are bypassed, the output is +- amplitude by the sign of the error against the constant setpoint.",
    "amplitude": {"doc": "Output amplitude in relay mode, a fraction of full scale (range -1 to 1).", "unit": ""},
})
def set_pid_relay(body: PidRelay):
    if body.amplitude is not None and not (-1.0 <= body.amplitude < 1.0):
        raise HTTPException(status_code=400, detail="amplitude must be in [-1, 1)")
    if body.amplitude is not None:
        regs.relay_amplitude = body.amplitude
    if body.enable is not None:
        regs.relay_en = body.enable
    return get_pid_relay()


@router.get("/relay")
def get_pid_relay():
    return {"enable": bool(regs.relay_en), "amplitude": regs.relay_amplitude}


########################################################################
# Status and the whole configuration in one call (what the GUI polls).
########################################################################

def _latency_cycles():
    n = LATENCY_CYCLES
    if regs.filter_bypass:
        n -= LATENCY_FILTER_BYPASS
    if regs.pi_only:
        n -= LATENCY_PI_ONLY
    return n


@router.get("/status")
def get_pid_status():
    return {
        "gated": bool(regs.gated),
        "saturated": bool(regs.saturated),
        "relay_active": bool(regs.relay_active),
        "accumulator": regs.accumulator_ro,      # upper 16 bits of the 48-bit accumulator, in output counts
    }


@router.get("/config")
def get_pid_config():
    return {
        "gains": get_pid_gains(),
        "setpoint": get_pid_setpoint(),
        "filter": get_pid_filter(),
        "gate": get_pid_gate(),
        "mode": get_pid_mode(),
        "relay": get_pid_relay(),
        "status": get_pid_status(),
        "latency_cycles": _latency_cycles(),
        "clk_hz": CLK_HZ,
        "gain_div": GAIN_DIV,
    }


@router.post("/reset-accumulator")
@gui_action("Reset Integrator", doc="Clear the integrator (I term) at once.")
def reset_pid_accumulator():
    regs.accum_reset = True
    return get_pid_status()
