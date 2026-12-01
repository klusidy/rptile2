"""Damper (cold-damping force) convenience API - human-unit configuration of the
force path (gain, anti-curl kappa, electrode rotation angle, output limits), the
radial-gain feedback (alpha / radius setpoint / low-pass time constant converted to the
precomputed register values the core wants) and a status readback, on top of the generic
regmap-driven register endpoints in main.py.

"Level 3" composite functions on top of "level 2" typed register access
(generated/damper.py's `regs`): the conversions that need maths (angle -> cos/sin,
alpha/rho_set -> alpha', tau -> lp_pole) live here, plain registers are plain attribute
access.

The core (rptile2/rtl: damper_core.sv, model: RedPitaya-FPGA/.../model/damper_model.py):
    f  = g_eff * v + kappa * (py, -px)           v = (vx, vy), p = (px, py)
    F  = R(theta) * f, clipped per axis to +-limit
    g_eff = gain                                  (radial_en = 0)
    g_eff = gain + alpha' * (rho2_f - rho2_set)   (radial_en = 1), alpha' = alpha / rho2_set
Latency vx,vy -> Fx,Fy: 7 clocks (56 ns); the radial path is slower and not delay-matched.
Single instance, no channel concept.
"""
import math

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import persistence
import state
from generated.damper import regs
from gui_action import gui_action, gui_property

router = APIRouter(prefix="/api/damper", tags=["damper"])

# Compile-time RTL facts (damper_core.sv), not readable from hardware.
CLK_HZ = 125_000_000
TS_S = 1.0 / CLK_HZ
LP_POLE_MAX = (1 << 16) - 1
ALPHA_REG_LIMIT = 16.0       # alpha' is a signed Q5.13 register: |alpha'| < 16
RHO2_SET_LIMIT = 2.0         # UQ2.23


########################################################################
# Defaults - the FPGA (damper 0.2) resets to gain 0 and the limits at full scale; these are the same
# values, written at startup for registers that were never set, so a board running an older image
# (limits reset to 0) behaves the same. Safe because the output enable resets False and is never
# persisted: the output stays off until switched on.
########################################################################

DEFAULT_GAIN = 0.0
DEFAULT_LIMIT = 1.0


def apply_defaults():
    """Gain 0, both limits 1.0 (leaves everything else alone)."""
    regs.gain = DEFAULT_GAIN
    regs.limit_x = DEFAULT_LIMIT
    regs.limit_y = DEFAULT_LIMIT


def _seed_defaults(log):
    """At startup, after the persisted registers were replayed: a register that was never
    written (so has no persisted value) gets its default above instead of the FPGA's 0."""
    have = persistence.persisted_offsets("damper")
    module = state.regmap_index.modules["damper"]
    missing = {name: value for name, value in
               (("gain", DEFAULT_GAIN), ("limit_x", DEFAULT_LIMIT), ("limit_y", DEFAULT_LIMIT))
               if module.registers[name].offset not in have}
    for name, value in missing.items():
        setattr(regs, name, value)
    if missing:
        log("damper: no stored " + ", ".join(missing) + " - defaults written (gain 0, limits 1)")


persistence.register_restorer(_seed_defaults)


########################################################################
# Force path - everything that acts on the force itself.
########################################################################

class DamperForceConfig(BaseModel):
    enable: bool | None = None
    gain: float | None = None           # force per unit velocity signal, +-32, step 2.4e-4
    kappa: float | None = None          # anti-curl cross coupling, +-32
    rotation_deg: float | None = None   # detector axes -> electrode axes
    limit_x: float | None = None        # output clip, 0..1.0 of the +-1 V DAC range
    limit_y: float | None = None


@router.post("/force")
@gui_property({
    "enable": "Output the force (True) or zero (False). Reset False, and not persisted, so a "
              "restart can never switch the damping on by itself.",
    "gain": "Velocity-path gain: force = gain * velocity input (Q6.12, range +-32, step 2.4e-4). The "
            "sign flips the force from damping to anti-damping. Reset 0.",
    "kappa": "Anti-curl cross coupling: fx += kappa*py, fy -= kappa*px on the raw position inputs. "
             "0 = off (not used in the first experiment).",
    "rotation_deg": {"doc": "Rotation that maps the detector axes onto the electrode axes, F = R(theta) f. "
                            "0 = identity. About 10 degrees on the colleague's setup.", "unit": "deg"},
    "limit_x": "Output clip for axis x as a fraction of full scale (1.0 = +-1 V on the DAC). Reset 0 = "
               "zero output until set.",
    "limit_y": "Output clip for axis y, see limit_x.",
})
def set_damper_force(body: DamperForceConfig):
    """Only touches the registers implied by the fields actually given."""
    for name in ("limit_x", "limit_y"):
        v = getattr(body, name)
        if v is not None and not (0.0 <= v <= 1.0):
            raise HTTPException(status_code=400, detail=f"{name} must be between 0 and 1.0")

    if body.gain is not None:
        regs.gain = body.gain
    if body.kappa is not None:
        regs.kappa = body.kappa
    if body.rotation_deg is not None:
        theta = math.radians(body.rotation_deg)
        regs.rot_cos = math.cos(theta)
        regs.rot_sin = math.sin(theta)
    if body.limit_x is not None:
        regs.limit_x = body.limit_x
    if body.limit_y is not None:
        regs.limit_y = body.limit_y
    if body.enable is not None:      # last: everything else is in place before the force can appear
        regs.enable = body.enable
    return get_damper_force()


@router.post("/defaults")
@gui_action("Default Gain And Limits", doc="Gain 0, both output limits 1.0 (the starting values of a new board); "
                                          "anti-curl, rotation, radial feedback and the output switch stay as they are.")
def set_damper_defaults():
    apply_defaults()
    return get_damper_force()


@router.get("/force")
def get_damper_force():
    return {
        "enable": regs.enable,
        "gain": regs.gain,
        "kappa": regs.kappa,
        "rotation_deg": math.degrees(math.atan2(regs.rot_sin, regs.rot_cos)),
        "limit_x": regs.limit_x,
        "limit_y": regs.limit_y,
    }


########################################################################
# Radial gain feedback - g_eff = gain + alpha * (rho2_f / rho2_set - 1).
########################################################################

class DamperRadialConfig(BaseModel):
    radial_enable: bool | None = None
    alpha: float | None = None          # gain change at rho2 = 2 * rho2_set
    rho_set: float | None = None        # radius setpoint, fraction of full scale
    lp_tau_us: float | None = None      # time constant of the rho2 low-pass


def _read_rho_set():
    return math.sqrt(regs.rho2_set)


def _tau_us_from_pole(pole):
    return float("inf") if pole == 0 else TS_S * (1 << 16) / pole * 1e6


@router.post("/radial")
@gui_property({
    "radial_enable": "g_eff = gain + alpha*(rho2/rho2_set - 1) when True, plain gain when False.",
    "alpha": "Strength of the radial feedback in gain units: how much the effective gain moves when the "
             "squared radius is twice the setpoint (the register holds alpha/rho_set^2, computed here, "
             "range |alpha/rho_set^2| < 16). Set rho_set first when changing both.",
    "rho_set": "Radius setpoint as a fraction of full scale (rho2_set = rho_set^2, must stay below "
               "sqrt(2)). Detector noise adds an offset to the measured radius, so calibrate this from "
               "rho_ro in /status.",
    "lp_tau_us": {"doc": "Time constant of the low-pass on rho2 (pole = 8 ns/tau). Usable 0.5 us to 500 us: "
                         "fast against the radial loop, slow against the 2*f0 ripple of rho2. Reset 4 us.",
                  "unit": "us"},
})
def set_damper_radial(body: DamperRadialConfig):
    if body.rho_set is not None and not (0.0 < body.rho_set < math.sqrt(RHO2_SET_LIMIT)):
        raise HTTPException(status_code=400, detail=f"rho_set must be in (0, {math.sqrt(RHO2_SET_LIMIT):.3f})")
    if body.lp_tau_us is not None and not (0.5 <= body.lp_tau_us <= 500.0):
        raise HTTPException(status_code=400, detail="lp_tau_us must be between 0.5 and 500")

    # alpha is stored as alpha/rho2_set, so the setpoint it is divided by must be the new one
    # when both arrive together, and the stored alpha must be rescaled when only rho_set moves.
    alpha_user = body.alpha if body.alpha is not None else get_damper_radial()["alpha"]
    if body.rho_set is not None:
        regs.rho2_set = body.rho_set ** 2
    if body.alpha is not None or body.rho_set is not None:
        rho2_set = regs.rho2_set
        if rho2_set <= 0:
            if alpha_user != 0:
                raise HTTPException(status_code=400, detail="set rho_set (> 0) before alpha")
            regs.alpha = 0.0
        else:
            alpha_reg = alpha_user / rho2_set
            if abs(alpha_reg) >= ALPHA_REG_LIMIT:
                raise HTTPException(
                    status_code=400,
                    detail=f"alpha/rho_set^2 = {alpha_reg:.2f} exceeds the register range (+-{ALPHA_REG_LIMIT:g}); "
                           "use a smaller alpha or a larger rho_set")
            regs.alpha = alpha_reg
    if body.lp_tau_us is not None:
        pole = round(TS_S * (1 << 16) / (body.lp_tau_us * 1e-6))
        regs.lp_pole = min(max(pole, 1), LP_POLE_MAX) / (1 << 16)
    if body.radial_enable is not None:
        regs.radial_en = body.radial_enable
    return get_damper_radial()


@router.get("/radial")
def get_damper_radial():
    rho2_set = regs.rho2_set
    pole_raw = round(regs.lp_pole * (1 << 16))
    return {
        "radial_enable": regs.radial_en,
        "alpha": regs.alpha * rho2_set,
        "alpha_register": regs.alpha,
        "rho_set": math.sqrt(rho2_set),
        "lp_tau_us": _tau_us_from_pole(pole_raw),
        "lp_pole_register": pole_raw,
    }


########################################################################
# Status - live readback, one call.
########################################################################

@router.get("/status")
@gui_action("Refresh Status", doc="Read the sticky limit/saturation flags and the low-passed radius the radial "
                                  "feedback sees (use it to calibrate rho_set).")
def get_damper_status():
    rho2 = regs.rho2_ro
    return {
        "lim_x": regs.lim_x,
        "lim_y": regs.lim_y,
        "sat_f": regs.sat_f,
        "sat_geff": regs.sat_geff,
        "rho2_ro": rho2,
        "rho_ro": math.sqrt(rho2),
    }


@router.post("/clear-flags")
@gui_action("Clear Flags", doc="Clear the sticky limit/saturation flags (lim_x, lim_y, sat_f, sat_geff).")
def clear_damper_flags():
    regs.clear_flags = True
    return get_damper_status()
