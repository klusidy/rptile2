/**
 * Closed-form transfer function of the IO/Filter-bank "equalization filter"
 * (RedPitaya-FPGA/prj/rptile2/rtl/rtl/rp_io/adc_filter.v, reused verbatim by
 * the Filter bank module - same aa/bb/kk/pp coefficient shape, see
 * regmap/filter.toml's own header comment).
 *
 * Derived by hand-tracing adc_filter.v's clocked always-blocks into z-domain
 * difference equations (there is no vendor formula to reuse - the vendor's
 * own software (RedPitaya/rp-api/api-calib/src/filter_logic.cpp) calibrates
 * aa/bb/kk/pp by an iterative grid/gradient search against a real reference
 * signal, not a closed-form Hz-to-coefficient conversion - so this transfer
 * function exists only for *displaying* what a given (aa, bb, kk, pp)
 * combination does, not for computing coefficients from a desired cutoff).
 *
 * The RTL is a small cascade of clocked stages; treating each register as a
 * z-transform pair (reg(k+1) = f(...(k))  =>  z * Reg(z) = ZTransform{f}) and
 * multiplying the per-stage transfer functions together (see the four
 * blocks below, matching the four `//---` sections in adc_filter.v) gives:
 *
 *   H(z) = (kk / 2^32) * z^-8 * [256 + (bb/2^20 - 256) * z^-1]
 *          / [ (1 - p_aa * z^-1) * (1 - p_pp * z^-1) ]
 *
 *   p_aa = 1 - aa / 2^25   (pole from the first IIR stage - aa=0 => p_aa=1,
 *                           a pure integrator, matching adc_filter.v's own
 *                           reset-default behavior per io.toml's comment)
 *   p_pp = pp / 2^16       (pole from the second IIR stage - pp=0 => p_pp=0,
 *                           i.e. that stage is a plain 2-sample delay)
 *
 * Sanity-checked against RedPitaya/rp-api/api-calib/src/filter_logic.cpp's
 * own GAIN_LO_FILT_* seed constants (aa=0x7D93, bb=0x437C7, kk=0xd9999a,
 * pp=0x2666): DC gain comes out to ~1.07 (+0.6 dB) - close to unity, as
 * expected for a real calibration seed, not off by orders of magnitude,
 * which is what a wrong shift/scale constant would produce.
 *
 * Saturation in the RTL's final KK stage (m_axis_tdata clamps to
 * +-32767/-32768) is nonlinear and deliberately not modeled here - this is
 * the small-signal linear response, which is what a Bode plot means.
 *
 * The trailing z^-8 factor (pure pipeline latency: the 8 clocked register
 * stages the signal passes through) is deliberately dropped below - it has
 * unit magnitude everywhere so it doesn't affect the magnitude plot at all,
 * but its phase is a huge linear-in-frequency ramp (-8*omega, reaching
 * -1440 degrees at Nyquist) that has nothing to do with aa/bb/kk/pp - every
 * signal through this pipeline has that same fixed latency. Reporting it
 * would swamp the one piece of phase information a Bode plot is actually
 * for: how THIS filter's chosen coefficients shape the signal.
 */

const TWO_POW_20 = 1 << 20; // 1048576
const TWO_POW_25 = 1 << 25; // 33554432
const TWO_POW_16 = 1 << 16; // 65536
const TWO_POW_32 = 2 ** 32; // exceeds 32-bit int range, needs **

// --- minimal complex-number helpers (re, im) ---
const cAdd = (a, b) => ({ re: a.re + b.re, im: a.im + b.im });
const cSub = (a, b) => ({ re: a.re - b.re, im: a.im - b.im });
const cMul = (a, b) => ({ re: a.re * b.re - a.im * b.im, im: a.re * b.im + a.im * b.re });
const cScale = (a, s) => ({ re: a.re * s, im: a.im * s });
const cDiv = (a, b) => {
  const denom = b.re * b.re + b.im * b.im;
  return { re: (a.re * b.re + a.im * b.im) / denom, im: (a.im * b.re - a.re * b.im) / denom };
};
const cAbs = (a) => Math.hypot(a.re, a.im);
const cAngle = (a) => Math.atan2(a.im, a.re);

/** H(z) at a single angular frequency omega (radians/sample, 0..pi). */
export function eqFilterResponseAt(aa, bb, kk, pp, omega) {
  const zInv = { re: Math.cos(omega), im: -Math.sin(omega) };

  const pAa = 1 - aa / TWO_POW_25;
  const pPp = pp / TWO_POW_16;
  const bbTerm = bb / TWO_POW_20 - 256;

  const numCore = cAdd({ re: 256, im: 0 }, cScale(zInv, bbTerm));
  // z^-8 (pure pipeline latency) intentionally omitted - see header comment.
  const numerator = cScale(numCore, kk / TWO_POW_32);

  const denomAa = cSub({ re: 1, im: 0 }, cScale(zInv, pAa));
  const denomPp = cSub({ re: 1, im: 0 }, cScale(zInv, pPp));
  const denominator = cMul(denomAa, denomPp);

  return cDiv(numerator, denominator);
}

/**
 * Log-spaced Bode-plot data for one channel's (aa, bb, kk, pp).
 * `bypass` short-circuits to the identity response (matches adc_filter.v's
 * own cfg_bypass mux, which skips the filter block entirely in hardware).
 */
export function eqFilterBodeData(
  { aa, bb, kk, pp, bypass },
  sampleRateHz,
  { numPoints = 300, fMin = 100, fMax = sampleRateHz / 2 } = {},
) {
  const freqHz = [];
  const magnitudeDb = [];
  const phaseDeg = [];

  const logMin = Math.log10(fMin);
  const logMax = Math.log10(fMax);

  for (let i = 0; i < numPoints; i++) {
    const f = 10 ** (logMin + ((logMax - logMin) * i) / (numPoints - 1));
    freqHz.push(f);
    if (bypass) {
      magnitudeDb.push(0);
      phaseDeg.push(0);
      continue;
    }
    const omega = (2 * Math.PI * f) / sampleRateHz;
    const h = eqFilterResponseAt(aa, bb, kk, pp, omega);
    const mag = cAbs(h);
    magnitudeDb.push(mag > 0 ? 20 * Math.log10(mag) : -300);
    phaseDeg.push((cAngle(h) * 180) / Math.PI);
  }

  return { freqHz, magnitudeDb, phaseDeg: bypass ? phaseDeg : unwrapDeg(phaseDeg) };
}

/**
 * Standard phase-unwrap (successive differences > 180 deg get folded by
 * +-360) - without this, the z^-8 output-register delay's linear phase
 * slope wraps into a sawtooth well before Nyquist on any reasonably wide
 * sweep, which reads as noise rather than the smooth, continuous phase a
 * Bode plot is supposed to show.
 */
function unwrapDeg(deg) {
  const out = [deg[0]];
  let offset = 0;
  for (let i = 1; i < deg.length; i++) {
    const delta = deg[i] - deg[i - 1];
    if (delta > 180) offset -= 360;
    else if (delta < -180) offset += 360;
    out.push(deg[i] + offset);
  }
  return out;
}
