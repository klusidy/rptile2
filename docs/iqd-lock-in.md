# IQ demodulation (lock-in) - the `iqd` module

The large tile of the `iqd_pid` build. It multiplies the input signal with a sine and a cosine of one frequency,
low-pass filters both products and outputs them as I and Q: the amplitude and phase of the input at that
frequency, relative to the reference. This page says what it does and how to use it from the GUI (tab
"IQ Demod") or the API (`/api/iqd/...`).

## Data flow

```
 in0  signal ──────────────┐
                           ├─► x sin ─► low-pass (2 stages) ─► I ─► x gain_i ─► out0
 in1  phase counter ─┐     │                                                  (I, or NA I)
 (from an ASG2)      ├─► sin / cos table ──┤
 in2  ref I ─────────┤     (or the external │                                   out1
 in3  ref Q ─────────┘      streams as they ├─► x cos ─► low-pass (2 stages) ─► Q ─► x gain_q ─► (Q, or NA Q, or PFD)
                            are)            │
```

| Input | Meaning |
|---|---|
| `in0` | the signal to demodulate |
| `in1` | the phase counter of an ASG2 (channel B set to `out_sel_b` = phase accumulator, 16 bit) |
| `in2` | external reference, I channel (replaces the sine) |
| `in3` | external reference, Q channel (replaces the cosine) |

All streams are 16-bit signed (Q1.15), 125 MS/s.

## Reference

`ref_sel` chooses where sine and cosine come from:

- **phase** (default): a table lookup from the phase counter on `in1`, plus `phase_shift` (degrees, in the API).
  Optionally at twice the frequency (`2f` for the sine and the cosine separately).
- **external**: the two streams on `in2` and `in3` are used as they are. The module is then simply "multiply by
  two arbitrary signals, low-pass, output"; time-align them with the signal on `in0` in the router/filters.
  `-32768` is clamped to `-32767`.

## Filters

Each quadrature goes through two first-order low-pass stages (`y += (x - y) * 2^(shift - 24)` every clock). One
configuration word sets both channels. The corner of a stage is about `1.2 Hz * 2^shift`: shifts 0 to 23 are
about 1.2 Hz to 10 MHz, and the board can only set these powers of two. The API takes a cutoff in Hz and rounds to
the nearest shift. A stage can also be switched off or turned into a high-pass.

The filter settling time after a change of frequency or phase is a few time constants of the slower stage.

## Output and gain

`out0 = gain_i * I`, `out1 = gain_q * Q` by default, with the gains as signed Q3.15 numbers (range about +-4,
`1.0` = 32768, unity at reset). An output that exceeds full scale is clamped, and a **sticky flag** (`sat_i`,
`sat_q` in the status register, shown as chips in the GUI) records it until cleared (`clear-flags`). If a chip
lights up, lower the gain or the signal.

`out0_sel` / `out1_sel` pick what the outputs carry: `out0` is I or the accumulated NA I, `out1` is Q, the
accumulated NA Q or the PFD integral.

## Network-analyzer mode (NA)

For measuring a frequency response point by point: after a trigger the module waits `sleep` cycles (so the filters
settle at the new frequency), then adds up the unrounded I and Q for `acc` cycles. The 48-bit sums are read back
over the register bus and turned into the mean I, mean Q, amplitude (`2 * hypot(I, Q)`) and phase
(`atan2(Q, I)`) in Python (`GET /api/iqd/na/result`). Arm it with `POST /api/iqd/na/arm`; the trigger source is one
of the trigger-bus bits (`/api/iqd/triggers`).

## Phase-frequency detector (PFD)

Counts the rising edges of the signal against those of the reference and integrates the difference: the integral is
the frequency difference times the window. It compares the sign of the signal with the MSB of the phase counter
(internal reference) or the sign of the I reference on `in2` (external reference). The integral is only available
as a stream on `out1` (no register shows it): route it to the scope to read it, or to a controller (for example the
PID in the small tile).

## Where to look in the code

| What | Where |
|---|---|
| RTL | `RedPitaya-FPGA/prj/rptile2/rtl/rtl/rp_iqd/` (`iqd_core.sv` has the whole data flow; `iqd_filter.sv`, `iqd_lpf_stage.sv`, `iqd_pfd.sv`, `iqd_na.sv`, `iqd_fgen.sv`, `iqd_demod.sv`) |
| register map | `RedPitaya-FPGA/prj/rptile2/regmap/iqd.toml` |
| API | `board-service/modules/iqd.py` |
| GUI | `frontend/src/components/tabs/IqdTab.vue` |
| testbenches | `iqd_core_tb`, `iqd_filter_tb`, `iqd_fgen_tb` (`Tests: Run xsim testbenches`, group `iqd`) |
