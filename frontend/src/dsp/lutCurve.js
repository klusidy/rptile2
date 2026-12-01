/**
 * Helpers for the linearizer's correction curve (LinearizerTab / CurveEditor).
 *
 * The module looks up g = LUT[rho] with rho = x^2 + y^2 (full scale squared, 0..1) in a table of
 * TABLE_DEPTH entries; entry i stands for rho = (i + 1/2) / TABLE_DEPTH (board-service/modules/lin.py).
 * The editor works with a handful of control points (rho, g) and a smooth curve through them:
 * a monotone cubic (Fritsch-Carlson "pchip"), which passes through every point and never overshoots
 * between two of them - the curve does not wiggle when a point is moved.
 *
 * Points are always kept as [{x: rho, y: g}] sorted by x, the first at rho = 0 and the last at rho = 1.
 * Display modes only transform them: radius r = sqrt(rho), output radius = g * r.
 */

export const TABLE_DEPTH = 8192;
export const G_MAX = 7.99;          // coefficients are Q4.14, [-8, 8); negative values make no physical sense
export const MAX_POINTS = 64;

export const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);

/** Evaluator of the pchip through `points` (sorted by x, at least 2). Returns f(x), clamped to [0, G_MAX]. */
export function makeCurve(points) {
  const n = points.length;
  const xs = points.map((p) => p.x);
  const ys = points.map((p) => p.y);
  if (n === 1) return () => clamp(ys[0], 0, G_MAX);
  const h = new Array(n - 1);
  const delta = new Array(n - 1);
  for (let k = 0; k < n - 1; k++) {
    h[k] = xs[k + 1] - xs[k];
    delta[k] = (ys[k + 1] - ys[k]) / h[k];
  }
  const d = new Array(n);
  if (n === 2) {
    d[0] = d[1] = delta[0];
  } else {
    for (let k = 1; k < n - 1; k++) {
      if (delta[k - 1] * delta[k] <= 0) {
        d[k] = 0;
      } else {
        const w1 = 2 * h[k] + h[k - 1];
        const w2 = h[k] + 2 * h[k - 1];
        d[k] = (w1 + w2) / (w1 / delta[k - 1] + w2 / delta[k]);
      }
    }
    const endSlope = (h0, h1, d0, d1) => {
      let s = ((2 * h0 + h1) * d0 - h0 * d1) / (h0 + h1);
      if (Math.sign(s) !== Math.sign(d0)) s = 0;
      else if (Math.sign(d0) !== Math.sign(d1) && Math.abs(s) > 3 * Math.abs(d0)) s = 3 * d0;
      return s;
    };
    d[0] = endSlope(h[0], h[1], delta[0], delta[1]);
    d[n - 1] = endSlope(h[n - 2], h[n - 3], delta[n - 2], delta[n - 3]);
  }
  return (x) => {
    if (x <= xs[0]) return clamp(ys[0], 0, G_MAX);
    if (x >= xs[n - 1]) return clamp(ys[n - 1], 0, G_MAX);
    let k = 0;
    while (xs[k + 1] < x) k++;
    const t = (x - xs[k]) / h[k];
    const t2 = t * t;
    const t3 = t2 * t;
    const y = (2 * t3 - 3 * t2 + 1) * ys[k] + (t3 - 2 * t2 + t) * h[k] * d[k]
      + (-2 * t3 + 3 * t2) * ys[k + 1] + (t3 - t2) * h[k] * d[k + 1];
    return clamp(y, 0, G_MAX);
  };
}

/** The TABLE_DEPTH coefficients LUT[i] the board gets for these control points. */
export function pointsToTable(points) {
  const f = makeCurve(points);
  const out = new Array(TABLE_DEPTH);
  for (let i = 0; i < TABLE_DEPTH; i++) out[i] = f((i + 0.5) / TABLE_DEPTH);
  return out;
}

/** Ramer-Douglas-Peucker: the fewest points of (xs, ys) that stay within `eps` (in y) of the polyline. */
export function simplify(xs, ys, eps) {
  const keep = new Uint8Array(xs.length);
  keep[0] = keep[xs.length - 1] = 1;
  const stack = [[0, xs.length - 1]];
  while (stack.length) {
    const [a, b] = stack.pop();
    let worst = -1;
    let worstDev = 0;
    for (let i = a + 1; i < b; i++) {
      const t = (xs[i] - xs[a]) / (xs[b] - xs[a]);
      const dev = Math.abs(ys[i] - (ys[a] + t * (ys[b] - ys[a])));
      if (dev > worstDev) { worstDev = dev; worst = i; }
    }
    if (worst >= 0 && worstDev > eps) {
      keep[worst] = 1;
      stack.push([a, worst], [worst, b]);
    }
  }
  const pts = [];
  for (let i = 0; i < xs.length; i++) if (keep[i]) pts.push({ x: xs[i], y: ys[i] });
  return pts;
}

/**
 * Control points from a sampled curve (rows of rho, g): sorted, duplicates dropped, extended flat to
 * rho = 0 and rho = 1, and simplified when there are more rows than MAX_POINTS.
 */
export function pointsFromSamples(rho, g, eps = 0.0015) {
  const rows = rho.map((x, i) => [x, g[i]]).filter(([x, y]) => Number.isFinite(x) && Number.isFinite(y))
    .sort((a, b) => a[0] - b[0]);
  const xs = [];
  const ys = [];
  for (const [x, y] of rows) {
    const cx = clamp(x, 0, 1);
    if (xs.length && cx - xs[xs.length - 1] < 1e-6) continue;
    xs.push(cx);
    ys.push(clamp(y, 0, G_MAX));
  }
  if (xs.length < 2) throw new Error("need at least two distinct rho values");
  if (xs[0] > 0) { xs.unshift(0); ys.unshift(ys[0]); }
  if (xs[xs.length - 1] < 1) { xs.push(1); ys.push(ys[ys.length - 1]); }
  if (xs.length <= MAX_POINTS) return xs.map((x, i) => ({ x, y: ys[i] }));
  let tol = eps;
  let pts = simplify(xs, ys, tol);
  while (pts.length > MAX_POINTS) { tol *= 1.5; pts = simplify(xs, ys, tol); }
  return pts;
}

export const identityPoints = () => [{ x: 0, y: 1 }, { x: 1, y: 1 }];

// --- CSV: two columns, rho and lut --------------------------------------------------------------

const HEADER = "rho,lut";

/** Text of the file: a header and one `rho,lut` line per control point, 6 decimals, '.' as decimal mark. */
export function pointsToCsv(points) {
  return `${HEADER}\n${points.map((p) => `${p.x.toFixed(6)},${p.y.toFixed(6)}`).join("\n")}\n`;
}

/**
 * Parses a two-column file: ',' ';' or tab as separator (';' + decimal comma is what Excel writes in some
 * locales), an optional header line, '#' comment lines. Returns control points.
 */
export function csvToPoints(text) {
  const lines = text.replace(/^﻿/, "").split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith("#"));
  const rho = [];
  const g = [];
  for (const line of lines) {
    const sep = line.includes(";") ? ";" : line.includes("\t") ? "\t" : ",";
    const cells = line.split(sep).map((c) => (sep === "," ? c.trim() : c.trim().replace(",", ".")));
    if (cells.length < 2) continue;
    const a = Number(cells[0]);
    const b = Number(cells[1]);
    if (cells[0] === "" || cells[1] === "" || !Number.isFinite(a) || !Number.isFinite(b)) {
      if (rho.length) throw new Error(`cannot read the line "${line}"`);
      continue;                     // header
    }
    rho.push(a);
    g.push(b);
  }
  if (rho.length < 2) throw new Error("the file needs at least two rows of rho,lut");
  return pointsFromSamples(rho, g);
}
