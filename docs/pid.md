# PID controller - the `pid` module

The small tile of the `iqd_pid` build: one SISO controller, 125 MS/s, one sample per clock. This page says what
it does, what its settings mean in physical units, and how to use the GUI tab "PID" or the API (`/api/pid/...`).

## What it computes

```
 r  setpoint (constant or stream) ─┐
                                   ├─► e = r − y ─► error filter ─┬─► P = Kp · e_f ────────┐
 y  signal ────────────────────────┘     (single pole, bypassable) ├─► I = Ki · Σ e_f ──────┼─► Σ ─► clamp ─► u (out₀)
                                                                   └─► D = Kd · (e_f − e_f′)┘      (frozen while gated)
```

`out₁` is a debug stream: the error, the flags, or one of three 16-bit slices of the 48-bit integrator.
The output is clamped at full scale; a clamp sets the `saturated` flag and stops the integrator from winding up further.
While the signal is outside the **gate** range `[low, high]` the output is frozen and the integrator decays.

**Reset values matter:** the error-filter coefficient resets to 0 (it then blocks the error completely: set a corner
frequency or bypass it) and the gate range resets to `[0, 0]` (the output stays frozen until you open it, for example to
−1 and 1). The GUI header warns about both.

## Units

| Setting | Meaning | Register step | Range |
|---|---|---|---|
| `K p` | proportional gain, a ratio | 2⁻¹⁴ (16384 = unity) | about ±8 |
| `f I` | frequency at which the integrator path alone has unity gain (Ki = 2π f I) | about 1.2 kHz | up to about 160 MHz |
| `T D` | the D path is `T D · s` | about 0.49 ps | up to about 64 ns |
| error filter corner | `a = 1 − exp(−2π f / fs)` in a 16-bit coefficient | | 0 to 62.5 MHz |

Derivation (from `pid_core.sv`): the error is read 8 bits up in the 25-bit DSP window and the sum is shifted down by 22, so one
register step of a gain is 2⁻¹⁴ per sample. In continuous time `Ki = ki/2¹⁴ · fs` per second, and the D term `kd/2¹⁴ · (e_f − e_f′)` is
`kd/2¹⁴ / fs · s`. Two consequences of the 18-bit registers: an integrator slower than about 1.2 kHz cannot be set (a slow loop needs a
low `K p` in front of it, or the signal brought down in rate first), and the derivative only matters in the MHz range.

## Frequency response and delay

The plot in the tab shows what the controller does to a sine of a given frequency:

```
C(z) = F(z) · ( Kp + Ki / (1 − z⁻¹) + Kd (1 − z⁻¹) ) · z⁻ᴸ · exp(−j ω τ)
```

`F` is the error filter, `L` the pipeline latency (7 clocks = 56 ns from the signal input to `out₀` with the filter and the full PID;
bypassing the filter or leaving D out of the output saves one clock each, as `pid_core.sv`'s comments count them) and `τ` the
**extra delay** field: whatever the loop has that the controller does not contain (ADC and DAC pipelines, cables, the plant's dead
time). It only adds phase lag, 360° · f · τ; measure it with a loopback and a step on the scope, or leave it 0 to see the
controller alone. The faint phase line is the phase without any delay, so the cost of the delay is visible at a glance.
The numbers under the plot give the integrator and PI/PD corners and the last 0 dB crossing with the phase there.

The curve is the controller only, not the closed loop (that would need a model of the process).

## Relay tuning (Åström–Hägglund)

In relay mode the output is `+A` or `−A` by the sign of the error against the constant setpoint; P, I and D are bypassed.
A process with enough phase lag then oscillates around the setpoint, and the oscillation gives the ultimate gain and period:

```
Ku = 4 A / (π a)        Tu = period of the oscillation
```

with `A` the relay amplitude and `a` the peak amplitude of the signal's oscillation, both as fractions of full scale. Procedure in the tab:
close the loop in the Router, set the setpoint to the operating point, **Start relay**, read amplitude and period of the oscillation on the
scope, enter them, pick a rule (P, PI and PID by Ziegler–Nichols and Tyreus–Luyben variants) and **Apply**. The table says when a rule's
gains do not fit the registers (for example a slow loop's integral gain below the smallest step); the gains are applied rounded to what the
registers can hold.

The oscillation is read from the scope and typed in by hand; reading it automatically is not implemented.

## Where to look in the code

| What | Where |
|---|---|
| RTL | `RedPitaya-FPGA/prj/rptile2/rtl/rtl/rp_pid/` (`pid_core.sv` has the whole data flow and the latency numbers) |
| register map | `RedPitaya-FPGA/prj/rptile2/regmap/pid.toml` |
| API | `board-service/modules/pid.py` |
| GUI | `frontend/src/components/tabs/PidTab.vue`, the maths in `frontend/src/dsp/pidResponse.js` |
| tests | `pid_core_tb` (`Tests: Run xsim testbenches`, group `pid`), `node frontend/test/pidResponse.test.mjs` |
