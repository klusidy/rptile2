// Checks src/dsp/pidResponse.js against closed forms. Run: node test/pidResponse.test.mjs
import {
  CLK_HZ, controllerResponse, logSpace, crossings, filterAOfCutoff, kpOfRaw, kiHzOfRaw, kdNsOfRaw,
  rawOfKp, rawOfKiHz, rawOfKdNs, ultimateGain, TUNING_RULES, ruleGains, gainLimits,
} from "../src/dsp/pidResponse.js";

let failures = 0;
function check(name, ok, detail = "") {
  console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`);
  if (!ok) failures++;
}
const near = (a, b, tol) => Math.abs(a - b) <= tol;

// 1. register scales (kp = 16384 is unity, like pid_core_tb's T1)
check("kp raw 16384 = unity", kpOfRaw(16384) === 1 && rawOfKp(1) === 16384);
check("kp round trip", rawOfKp(kpOfRaw(1234)) === 1234);
check("ki: one step = 1.2 kHz", near(kiHzOfRaw(1), 1214.5, 1), `(${kiHzOfRaw(1).toFixed(1)} Hz)`);
check("ki round trip", rawOfKiHz(kiHzOfRaw(77)) === 77);
check("kd: unity raw = 8 ns", near(kdNsOfRaw(16384), 8, 1e-9));
check("kd round trip", rawOfKdNs(kdNsOfRaw(555)) === 555);

// 2. pure P with no delay and no filter: flat at 20 log10 Kp, zero phase
{
  const f = logSpace(1e3, 1e7, 50);
  const r = controllerResponse({ kp: 0.5, filterA: 1 }, f);
  check("P: magnitude is 20 log10 Kp everywhere", r.magDb.every((m) => near(m, 20 * Math.log10(0.5), 1e-9)));
  check("P: phase is zero", r.phaseDeg.every((p) => near(p, 0, 1e-9)));
}

// 3. pure I: unity gain at fI, -90 degrees, -20 dB per decade
{
  const fI = 20e3;
  const f = [fI / 10, fI, fI * 10];
  const r = controllerResponse({ kp: 0, kiHz: fI, filterA: 1 }, f);
  check("I: 0 dB at the unity-gain frequency", near(r.magDb[1], 0, 0.01), `(${r.magDb[1].toFixed(4)} dB)`);
  check("I: -20 dB per decade", near(r.magDb[0] - r.magDb[1], 20, 0.05) && near(r.magDb[1] - r.magDb[2], 20, 0.05));
  check("I: phase -90 degrees", near(r.phaseDeg[1], -90, 0.1), `(${r.phaseDeg[1].toFixed(3)})`);
}

// 4. pure D: |Kd (1 - z^-1)| ~ tD w at low frequency, +90 degrees; the exact value at fs/2 is 2 Kd
{
  const tD = 20; // ns
  const f1 = 1e6;
  const r = controllerResponse({ kp: 0, kdNs: tD, filterA: 1 }, [f1, CLK_HZ / 2]);
  const expected = 20 * Math.log10(tD * 1e-9 * 2 * Math.PI * f1);
  check("D: gain tD * 2 pi f at 1 MHz", near(r.magDb[0], expected, 0.05), `(${r.magDb[0].toFixed(3)} vs ${expected.toFixed(3)} dB)`);
  check("D: at fs/2 the gain is 2 Kd", near(r.magDb[1], 20 * Math.log10(2 * tD * 1e-9 * CLK_HZ), 1e-6));
}

// 5. the error filter: -3 dB at its corner (low-frequency approximation) and a 1/f roll-off above it
{
  const fc = 100e3;
  const a = filterAOfCutoff(fc);
  const r = controllerResponse({ kp: 1, filterA: a }, [fc / 100, fc, fc * 100]);
  check("filter: 0 dB far below the corner", near(r.magDb[0], 0, 0.01), `(${r.magDb[0].toFixed(4)})`);
  check("filter: -3 dB at the corner", near(r.magDb[1], -3.01, 0.1), `(${r.magDb[1].toFixed(3)})`);
  check("filter: rolls off above it", r.magDb[2] < -35);
}

// 6. delay: phase falls by 360 f tau, magnitude untouched
{
  const f = [1e5, 1e6];
  const base = controllerResponse({ kp: 1, filterA: 1 }, f);
  const cyc = controllerResponse({ kp: 1, filterA: 1, latencyCycles: 7 }, f);
  const extra = controllerResponse({ kp: 1, filterA: 1, extraDelayNs: 100 }, f);
  check("delay: 7 clocks = 56 ns lag at 1 MHz (20.16 deg)", near(base.phaseDeg[1] - cyc.phaseDeg[1], 360 * 1e6 * 56e-9, 1e-6));
  check("delay: extra 100 ns lag at 100 kHz (3.6 deg)", near(base.phaseDeg[0] - extra.phaseDeg[0], 3.6, 1e-6));
  check("delay: magnitude unchanged", near(base.magDb[1], cyc.magDb[1], 1e-9));
}

// 7. phase unwrapping: a long delay accumulates beyond -360 without jumping
{
  const f = logSpace(1e4, 1e7, 400);
  const r = controllerResponse({ kp: 1, filterA: 1, extraDelayNs: 500 }, f);
  const steps = r.phaseDeg.slice(1).map((p, i) => Math.abs(p - r.phaseDeg[i]));
  check("unwrap: no jumps larger than 90 degrees", Math.max(...steps) < 90, `(max step ${Math.max(...steps).toFixed(1)})`);
  check("unwrap: lag at 10 MHz = 360 * 1e7 * 500 ns = 1800 deg", near(r.phaseDeg[r.phaseDeg.length - 1], -1800, 1e-3));
}

// 8. crossings
{
  const f = logSpace(1e3, 1e6, 301);
  const r = controllerResponse({ kp: 0, kiHz: 1e4, filterA: 1 }, f);
  const c = crossings(f, r.magDb, 0);
  check("crossings: the integrator crosses 0 dB at fI", c.length === 1 && near(c[0].f / 1e4, 1, 0.01), `(${c[0]?.f.toFixed(0)} Hz)`);
}

// 9. relay tuning
{
  const ku = ultimateGain(0.1, 0.02);
  check("relay: Ku = 4 d / (pi a)", near(ku, (4 * 0.1) / (Math.PI * 0.02), 1e-12) && near(ku, 6.366, 0.001), `(${ku.toFixed(3)})`);
  const pid = TUNING_RULES.find((r) => r.id === "pid");
  const g = ruleGains(pid, 4, 1e-3);          // Ku = 4, Tu = 1 ms
  check("ZN PID: Kp = 0.6 Ku", near(g.kp, 2.4, 1e-12));
  check("ZN PID: Ki = Kp / Ti with Ti = Tu / 2 -> fI = Kp / (2 pi Ti)", near(g.kiHz, 2.4 / (2 * Math.PI * 0.5e-3), 1e-6), `(${g.kiHz.toFixed(1)} Hz)`);
  check("ZN PID: D time = Kp Td, Td = Tu / 8", near(g.kdNs, 2.4 * 125e-6 * 1e9, 1e-3));
  const pOnly = ruleGains(TUNING_RULES.find((r) => r.id === "p"), 4, 1e-3);
  check("P rule has no I and no D", pOnly.kiHz === 0 && pOnly.kdNs === 0);
  check("a slow loop's integral gain falls below the smallest step", !gainLimits(ruleGains(TUNING_RULES.find((r) => r.id === "pi-tl"), 2, 5e-3)).ok);
  check("a fast loop's gains fit the registers", gainLimits({ kp: 1, kiHz: 50e3, kdNs: 5 }).ok);
  check("Kp above the register range is reported", !gainLimits({ kp: 9, kiHz: 0, kdNs: 0 }).ok);
}

console.log(failures === 0 ? "ALL PASSED" : `${failures} FAILED`);
process.exit(failures === 0 ? 0 : 1);
