// Checks src/spectrum.js against known signals (Parseval, white-noise level, averaging, edge cases). Run: node test/spectrum.test.mjs
import { psdOneSided, averagePsd } from "../src/spectrum.js";

let failures = 0;
function check(name, ok, detail = "") {
  console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`);
  if (!ok) failures++;
}
const FS = 12.5e6, N = 4096;

// 1. a bin-centred sine of amplitude A: peak in the right bin, and the density integrates to the variance A^2 / 2
{
  const A = 0.5, k0 = 100, f0 = (k0 * FS) / N;
  const x = Array.from({ length: N }, (_, i) => 0.2 + A * Math.sin((2 * Math.PI * f0 * i) / FS));   // 0.2 = DC offset, removed
  const r = psdOneSided(x, FS);
  const peak = r.psd.indexOf(Math.max(...r.psd));
  check("sine: peak at the right bin", peak === k0, `(bin ${peak})`);
  check("sine: bins/df", r.psd.length === N / 2 + 1 && Math.abs(r.df - FS / N) < 1e-9);
  const power = r.psd.reduce((s, p) => s + p, 0) * r.df;
  check("sine: integral of the PSD = variance A^2/2 (DC offset ignored)", Math.abs(power / (A * A / 2) - 1) < 0.01, `(ratio ${(power / (A * A / 2)).toFixed(4)})`);
  check("sine: DC bin ~ 0 after mean removal", r.psd[0] < 1e-12 * Math.max(...r.psd));
  check("enbw of Hann = 1.5 df", Math.abs(r.enbw / r.df - 1.5) < 1e-3, `(${(r.enbw / r.df).toFixed(4)})`);
}

// 2. white noise of std s: density 2 s^2 / fs, and averaging frames shrinks the scatter of the estimate
{
  const s = 0.01;
  let seed = 12345;
  const rand = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 2 ** 32; };
  const gauss = () => Math.sqrt(-2 * Math.log(rand() + 1e-12)) * Math.cos(2 * Math.PI * rand());
  const frame = () => Array.from({ length: N }, () => s * gauss());
  const expected = (2 * s * s) / FS;
  const one = psdOneSided(frame(), FS).psd;
  const mean = (a) => a.reduce((x, y) => x + y, 0) / a.length;
  check("white noise: mean density = 2 s^2 / fs", Math.abs(mean(one.slice(1, -1)) / expected - 1) < 0.05, `(${(mean(one.slice(1, -1)) / expected).toFixed(3)})`);
  const spread = (a) => { const m = mean(a); return Math.sqrt(mean(a.map((v) => (v - m) ** 2))) / m; };
  let avg = null;
  for (let i = 0; i < 16; i++) avg = averagePsd(avg, psdOneSided(frame(), FS).psd, 16);
  const s1 = spread(one.slice(1, -1)), s16 = spread(avg.psd.slice(1, -1));
  check("averaging 16 frames cuts the relative scatter by about 4x", s1 / s16 > 3 && s1 / s16 < 5, `(${s1.toFixed(2)} -> ${s16.toFixed(2)}, x${(s1 / s16).toFixed(1)})`);
}

// 3. averagePsd: plain mean for the first n frames, exponential after, restart when the length changes
{
  let st = averagePsd(null, [2, 2], 4);
  st = averagePsd(st, [4, 4], 4);
  check("average of 2 frames = mean", st.psd[0] === 3 && st.count === 2);
  for (let i = 0; i < 20; i++) st = averagePsd(st, [10, 10], 4);
  check("window caps the count at n and the average follows", st.count === 4 && Math.abs(st.psd[0] - 10) < 0.2);
  st = averagePsd(st, [1, 1, 1], 4);
  check("a block of another length starts again", st.psd.length === 3 && st.count === 1);
}

// 4. edge cases: length not a power of two, all zeros, constant, nothing NaN
{
  const r = psdOneSided(Array.from({ length: 3000 }, (_, i) => Math.sin(i)), FS);
  check("length 3000 uses the first 2048 samples", r.n === 2048 && r.psd.length === 1025);
  const z = psdOneSided(new Array(4096).fill(0), FS);
  check("all zeros: no NaN, all zero", z.psd.every((p) => p === 0));
  const c = psdOneSided(new Array(4096).fill(0.3), FS);
  check("constant signal: ~0 everywhere", Math.max(...c.psd) < 1e-20);
  check("integer ADC counts accepted (Int16-like numbers)", psdOneSided(Array.from({ length: 4096 }, (_, i) => (i % 7) * 100), FS).psd.every(Number.isFinite));
}

// 5. speed: four channels per frame at 10 frames/s must be cheap
{
  const x = Array.from({ length: N }, (_, i) => Math.sin(i * 0.1));
  const t = performance.now();
  for (let i = 0; i < 100; i++) psdOneSided(x, FS);
  const ms = (performance.now() - t) / 100;
  check("one 4096-point PSD is fast", ms < 5, `(${ms.toFixed(2)} ms; ${(4 * ms).toFixed(1)} ms per 4-channel frame)`);
}
console.log(failures ? `${failures} FAILED` : "ALL OK");
process.exit(failures ? 1 : 0);
