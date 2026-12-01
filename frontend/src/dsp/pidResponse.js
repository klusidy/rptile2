// Frequency response and tuning rules of the PID controller (rp_pid, pid_core.sv), in physical units.
// Pure functions, no DOM: the PID tab draws with them, test/pidResponse.test.mjs checks them.
//
// The controller, per clock (fs = 125 MHz), with z^-1 = exp(-j w T):
//
//   C(z) = F(z) * ( Kp + Ki / (1 - z^-1) + Kd (1 - z^-1) ) * z^-L * exp(-j w tau)
//
//   F(z)  = a / (1 - (1 - a) z^-1)      error filter, a = filter_pole / 65536 (1 when it is bypassed)
//   Kp    = kp / 2^14                    dimensionless
//   Ki    = ki / 2^14  = 2 pi fI / fs    per sample, fI = unity-gain frequency of the integrator path alone
//   Kd    = kd / 2^14  = tD * fs         tD = the D path's time: Kd (1 - z^-1) -> tD * s for low frequencies
//   L     = pipeline latency in clocks (pid_core.sv: 7 with the filter and the full PID)
//   tau   = any extra delay of the loop that the controller does not contain (ADC, DAC, cables, the plant's dead time)

export const CLK_HZ = 125e6;
export const GAIN_DIV = 2 ** 14;
export const RAW_MAX = 2 ** 17 - 1;
export const RAW_MIN = -(2 ** 17);

// ---- registers <-> physical units --------------------------------------------------------------------
export const kpOfRaw = (raw) => raw / GAIN_DIV;
export const kiHzOfRaw = (raw, fs = CLK_HZ) => ((raw / GAIN_DIV) * fs) / (2 * Math.PI);
export const kdNsOfRaw = (raw, fs = CLK_HZ) => (raw / GAIN_DIV / fs) * 1e9;
export const rawOfKp = (kp) => Math.round(kp * GAIN_DIV);
export const rawOfKiHz = (hz, fs = CLK_HZ) => Math.round((hz * 2 * Math.PI * GAIN_DIV) / fs);
export const rawOfKdNs = (ns, fs = CLK_HZ) => Math.round(ns * 1e-9 * fs * GAIN_DIV);
export const filterAOfCutoff = (hz, fs = CLK_HZ) => Math.min(65535, Math.max(0, Math.round(-Math.expm1((-2 * Math.PI * hz) / fs) * 65536))) / 65536;

// ---- frequency response ------------------------------------------------------------------------------
// p: { kp, kiHz, kdNs, filterA (1 = bypassed), latencyCycles, extraDelayNs, clkHz }
// returns { magDb[], phaseDeg[] } at the given frequencies; the phase is unwrapped (continuous along the list).
export function controllerResponse(p, freqs) {
  const fs = p.clkHz ?? CLK_HZ;
  const T = 1 / fs;
  const ki = (2 * Math.PI * (p.kiHz ?? 0)) / fs;
  const kd = (p.kdNs ?? 0) * 1e-9 * fs;
  const a = p.filterA ?? 1;
  const tau = (p.latencyCycles ?? 0) * T + (p.extraDelayNs ?? 0) * 1e-9;
  const magDb = [];
  const phaseDeg = [];
  let prev = 0;
  let offset = 0;
  for (const f of freqs) {
    const w = 2 * Math.PI * f;
    const c = Math.cos(w * T);
    const s = -Math.sin(w * T);                    // z^-1 = c + j s
    const zr = c, zi = s;
    // 1 - z^-1
    const omr = 1 - zr, omi = -zi;
    const omMag2 = omr * omr + omi * omi;
    // P + I + D
    let re = p.kp ?? 0, im = 0;
    if (ki !== 0) {
      if (omMag2 === 0) { re = Infinity; } else { re += (ki * omr) / omMag2; im += (-ki * omi) / omMag2; }
    }
    re += kd * omr;
    im += kd * omi;
    // F(z) = a / (1 - (1 - a) z^-1)
    if (a < 1) {
      const dr = 1 - (1 - a) * zr, di = -(1 - a) * zi;
      const d2 = dr * dr + di * di;
      const fr = (a * dr) / d2, fi = (-a * di) / d2;
      const nr = re * fr - im * fi, ni = re * fi + im * fr;
      re = nr; im = ni;
    }
    // delay
    const ph = -w * tau;
    const dr = Math.cos(ph), di = Math.sin(ph);
    const outRe = re * dr - im * di, outIm = re * di + im * dr;
    magDb.push(20 * Math.log10(Math.hypot(outRe, outIm) || 1e-300));
    let angle = Math.atan2(outIm, outRe);
    // unwrap against the previous point
    angle += offset;
    while (angle - prev > Math.PI) { angle -= 2 * Math.PI; offset -= 2 * Math.PI; }
    while (angle - prev < -Math.PI) { angle += 2 * Math.PI; offset += 2 * Math.PI; }
    prev = angle;
    phaseDeg.push((angle * 180) / Math.PI);
  }
  return { magDb, phaseDeg };
}

// n log-spaced frequencies from f0 to f1
export function logSpace(f0, f1, n) {
  const out = [];
  for (let i = 0; i < n; i++) out.push(f0 * Math.pow(f1 / f0, i / (n - 1)));
  return out;
}

// frequencies at which a curve crosses `level` (linear interpolation on the log axis)
export function crossings(freqs, values, level) {
  const out = [];
  for (let i = 1; i < freqs.length; i++) {
    const a = values[i - 1] - level, b = values[i] - level;
    if ((a < 0 && b >= 0) || (a > 0 && b <= 0)) {
      const t = a / (a - b);
      const f = Math.exp(Math.log(freqs[i - 1]) + t * (Math.log(freqs[i]) - Math.log(freqs[i - 1])));
      out.push({ f, value: values[i - 1] + t * (values[i] - values[i - 1]), index: i });
    }
  }
  return out;
}

// ---- relay tuning (Astrom-Haegglund) -----------------------------------------------------------------
// The relay drives the process with +-d (fraction of full scale) and the loop oscillates; a is the amplitude of that
// oscillation on the process variable (peak value, fraction of full scale), tu its period (seconds). Describing-function
// result: the ultimate gain is 4 d / (pi a), the ultimate period the period of the oscillation.
export const ultimateGain = (d, a) => (4 * d) / (Math.PI * a);

// classic rules on (Ku, Tu): Kp, integral time Ti, derivative time Td (0 = not used)
export const TUNING_RULES = [
  { id: "p", name: "P", kp: 0.5, ti: Infinity, td: 0 },
  { id: "pi", name: "PI (Ziegler-Nichols)", kp: 0.45, ti: 1 / 1.2, td: 0 },
  { id: "pid", name: "PID (Ziegler-Nichols)", kp: 0.6, ti: 0.5, td: 0.125 },
  { id: "pid-lo", name: "PID, little overshoot", kp: 0.33, ti: 0.5, td: 1 / 3 },
  { id: "pid-no", name: "PID, no overshoot", kp: 0.2, ti: 0.5, td: 1 / 3 },
  { id: "pi-tl", name: "PI (Tyreus-Luyben)", kp: 0.31, ti: 2.2, td: 0 },
  { id: "pid-tl", name: "PID (Tyreus-Luyben)", kp: 0.45, ti: 2.2, td: 1 / 6.3 },
];

// a rule's result in the controller's units: Kp, the integrator's unity-gain frequency (Ki = Kp / Ti -> fI = Kp / (2 pi Ti)),
// the D time (D path = Kp Td s). `ti`/`td` are factors of Tu in the table, seconds here.
export function ruleGains(rule, ku, tu) {
  const kp = rule.kp * ku;
  const ti = rule.ti * tu;
  const td = rule.td * tu;
  return {
    kp,
    kiHz: Number.isFinite(ti) ? kp / (2 * Math.PI * ti) : 0,
    kdNs: kp * td * 1e9,
  };
}

// what the registers can do with a set of gains: the raw values and what is lost
export function gainLimits(g, fs = CLK_HZ) {
  const raw = { kp: rawOfKp(g.kp), ki: rawOfKiHz(g.kiHz, fs), kd: rawOfKdNs(g.kdNs, fs) };
  const notes = [];
  const range = (name, r) => { if (r > RAW_MAX || r < RAW_MIN) notes.push(`${name} is out of range`); };
  range("Kp", raw.kp); range("the integral gain", raw.ki); range("the D time", raw.kd);
  if (g.kiHz > 0 && raw.ki === 0) notes.push(`the integral gain is below the smallest step (${kiHzOfRaw(1, fs).toFixed(0)} Hz) and becomes 0`);
  if (g.kdNs > 0 && raw.kd === 0) notes.push("the D time is below the smallest step and becomes 0");
  return { raw, notes, ok: notes.length === 0 };
}
