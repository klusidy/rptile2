<!--
  "Curves"-style editor for the linearizer's correction table (see dsp/lutCurve.js for the maths).

  The curve is a smooth (monotone cubic) line through a few control points, kept as [{x: rho, y: g}] in
  the table's own coordinates: rho = x^2 + y^2 (0..1, full scale squared) and g = LUT[rho]. The two display
  modes only change what is drawn and dragged:
    "lut"  the coefficients: x = rho, y = LUT[rho]                     (all ones = no correction)
    "out"  the correction as a transfer curve: x = input radius sqrt(rho), y = output radius LUT[rho] * sqrt(rho)
           (the diagonal = no correction). The point at rho = 0 sits at the origin there and is edited in "lut".

  Mouse: drag a point to move it; click on the curve to add a point (and drag it straight away); right click a
  point to delete it (the two end points stay). The end points are fixed in rho, they only move up and down.

  `boardCurve` ({rho: [], g: []}, optional) is drawn dashed behind the curve: what the board has now.
  Emits update:points on every change, `commit` once a drag / add / delete is finished.
-->
<template>
  <div class="curve-editor">
    <svg
      ref="svg" :viewBox="`0 0 ${W} ${H}`" class="curve-svg" @pointerdown="onDown" @pointermove="onMove"
      @pointerup="onUp" @pointercancel="onUp" @pointerleave="hover = null" @contextmenu.prevent="onContext"
    >
      <!-- grid and axes -->
      <g class="grid">
        <line v-for="t in xTicks" :key="`gx${t}`" :x1="px(t)" :x2="px(t)" :y1="T" :y2="T + PH" />
        <line v-for="t in yTicks" :key="`gy${t}`" :x1="L" :x2="L + PW" :y1="py(t)" :y2="py(t)" />
      </g>
      <rect :x="L" :y="T" :width="PW" :height="PH" class="frame" />
      <g class="ticks">
        <text v-for="t in xTicks" :key="`tx${t}`" :x="px(t)" :y="T + PH + 14" text-anchor="middle">{{ fmtTick(t) }}</text>
        <text v-for="t in yTicks" :key="`ty${t}`" :x="L - 6" :y="py(t) + 3.5" text-anchor="end">{{ fmtTick(t) }}</text>
        <text :x="L + PW / 2" :y="H - 4" text-anchor="middle" class="axis-title">{{ xTitle }}</text>
        <text :x="11" :y="T + PH / 2" text-anchor="middle" class="axis-title" :transform="`rotate(-90 11 ${T + PH / 2})`">{{ yTitle }}</text>
      </g>

      <!-- reference (no correction), what the board has, the edited curve -->
      <polyline :points="referenceLine" class="reference" />
      <polyline v-if="boardLine" :points="boardLine" class="board" />
      <polyline :points="curveLine" class="curve" />

      <!-- control points -->
      <g v-for="(p, i) in displayPoints" :key="i" :data-idx="i" class="point-group" :class="{ locked: isLocked(i) }">
        <circle :cx="p.px" :cy="p.py" r="11" class="hit" :data-idx="i" />
        <circle
          :cx="p.px" :cy="p.py" :r="active === i || hover === i ? 6.5 : 5" :data-idx="i"
          class="point" :class="{ end: i === 0 || i === points.length - 1, active: active === i }"
        />
      </g>

      <text :x="L + PW - 4" :y="T + 13" text-anchor="end" class="readout">{{ readout }}</text>
    </svg>
  </div>
</template>

<script setup>
import { computed, ref } from "vue";
import { G_MAX, MAX_POINTS, clamp, makeCurve } from "../dsp/lutCurve";

const props = defineProps({
  points: { type: Array, required: true },
  mode: { type: String, default: "lut" },           // "lut" | "out"
  boardCurve: { type: Object, default: null },
});
const emit = defineEmits(["update:points", "commit"]);

const W = 360;
const H = 310;
const L = 44;
const T = 10;
const PW = W - L - 12;
const PH = H - T - 38;
const MIN_DX = 0.002;      // closest two points may get, in rho

const svg = ref(null);
const active = ref(null);
const hover = ref(null);
const cursor = ref(null);          // cursor in data space {x: rho, y: g}, for the readout
const frozenYMax = ref(null);      // the y range does not change while a point is dragged

const isOut = computed(() => props.mode === "out");

// --- data <-> display -----------------------------------------------------------------------------
const toDisp = (rho, g) => (isOut.value ? [Math.sqrt(rho), g * Math.sqrt(rho)] : [rho, g]);
function fromDisp(dx, dy) {
  if (!isOut.value) return [dx, dy];
  return [dx * dx, dx > 1e-6 ? dy / dx : NaN];
}

const yMax = computed(() => {
  if (frozenYMax.value !== null) return frozenYMax.value;
  let m = 0;
  for (const p of props.points) m = Math.max(m, toDisp(p.x, p.y)[1]);
  const base = isOut.value ? 1 : 1.5;
  return Math.max(base, Math.ceil((m * 1.15) / 0.25) * 0.25);
});
const px = (dx) => L + dx * PW;
const py = (dy) => T + PH - (dy / yMax.value) * PH;
const unpx = (sx) => (sx - L) / PW;
const unpy = (sy) => ((T + PH - sy) / PH) * yMax.value;

const xTicks = [0, 0.25, 0.5, 0.75, 1];
const yTicks = computed(() => {
  const step = yMax.value <= 2.5 ? 0.25 : yMax.value <= 5 ? 0.5 : 1;
  const out = [];
  for (let t = 0; t <= yMax.value + 1e-9; t += step) out.push(t);
  return out;
});
const fmtTick = (t) => (Number.isInteger(t) ? String(t) : t.toFixed(2).replace(/0$/, ""));
const xTitle = computed(() => (isOut.value ? "input radius √ρ  (full scale)" : "ρ = x² + y²  (full scale²)"));
const yTitle = computed(() => (isOut.value ? "output radius" : "LUT[ρ]"));

// --- drawn shapes -----------------------------------------------------------------------------
const f = computed(() => makeCurve(props.points));
const curveLine = computed(() => {
  const n = 240;
  const out = [];
  for (let j = 0; j <= n; j++) {
    const dx = j / n;
    const rho = isOut.value ? dx * dx : dx;
    const [, dy] = toDisp(rho, f.value(rho));
    out.push(`${px(dx).toFixed(1)},${py(Math.min(dy, yMax.value * 1.02)).toFixed(1)}`);
  }
  return out.join(" ");
});
const referenceLine = computed(() => (isOut.value
  ? `${px(0)},${py(0)} ${px(1)},${py(1)}`
  : `${px(0)},${py(1)} ${px(1)},${py(1)}`));
const boardLine = computed(() => {
  const b = props.boardCurve;
  if (!b || !b.rho?.length) return "";
  return b.rho.map((rho, i) => {
    const [dx, dy] = toDisp(rho, b.g[i]);
    return `${px(dx).toFixed(1)},${py(Math.min(dy, yMax.value * 1.02)).toFixed(1)}`;
  }).join(" ");
});
const displayPoints = computed(() => props.points.map((p) => {
  const [dx, dy] = toDisp(p.x, p.y);
  return { px: px(dx), py: py(dy) };
}));
const isLocked = (i) => isOut.value && i === 0;     // sits at the origin in the output-radius view

const readout = computed(() => {
  const p = active.value !== null ? props.points[active.value]
    : hover.value !== null ? props.points[hover.value]
      : cursor.value ? { x: cursor.value.x, y: f.value(cursor.value.x) } : null;
  if (!p) return "";
  const r = Math.sqrt(p.x);
  return `ρ ${p.x.toFixed(3)}  LUT ${p.y.toFixed(3)}  r ${r.toFixed(3)}  out ${(p.y * r).toFixed(3)}`;
});

// --- interaction -----------------------------------------------------------------------------
function svgPoint(e) {
  const r = svg.value.getBoundingClientRect();
  return [((e.clientX - r.left) * W) / r.width, ((e.clientY - r.top) * H) / r.height];
}
const round4 = (v) => Math.round(v * 1e4) / 1e4;

function setPoint(i, rho, g) {
  const pts = props.points;
  const last = pts.length - 1;
  const x = i === 0 ? 0 : i === last ? 1 : clamp(rho, pts[i - 1].x + MIN_DX, pts[i + 1].x - MIN_DX);
  const y = Number.isFinite(g) ? clamp(g, 0, G_MAX) : pts[i].y;
  const next = pts.slice();
  next[i] = { x: round4(x), y: round4(y) };
  emit("update:points", next);
}

function onDown(e) {
  if (e.button !== 0) return;
  const idxAttr = e.target.getAttribute?.("data-idx");
  const [sx, sy] = svgPoint(e);
  if (idxAttr !== null && idxAttr !== undefined) {
    const i = Number(idxAttr);
    if (isLocked(i)) return;
    active.value = i;
  } else {
    // click on the curve: add a point there
    const dx = unpx(sx);
    if (dx <= 0.004 || dx >= 0.996 || props.points.length >= MAX_POINTS) return;
    const rho = isOut.value ? dx * dx : dx;
    const [, dy] = toDisp(rho, f.value(rho));
    if (Math.abs(py(dy) - sy) > 12) return;
    if (props.points.some((p) => Math.abs(px(toDisp(p.x, p.y)[0]) - sx) < 8)) return;
    const next = props.points.concat({ x: round4(rho), y: round4(f.value(rho)) }).sort((a, b) => a.x - b.x);
    emit("update:points", next);
    active.value = next.findIndex((p) => p.x === round4(rho));
  }
  frozenYMax.value = yMax.value;
  svg.value.setPointerCapture(e.pointerId);
}

function onMove(e) {
  const [sx, sy] = svgPoint(e);
  const dx = clamp(unpx(sx), 0, 1);
  cursor.value = { x: isOut.value ? dx * dx : dx };
  if (active.value === null) {
    const idxAttr = e.target.getAttribute?.("data-idx");
    hover.value = idxAttr !== null && idxAttr !== undefined ? Number(idxAttr) : null;
    return;
  }
  const [rho, g] = fromDisp(dx, unpy(sy));
  setPoint(active.value, rho, g);
}

function onUp(e) {
  if (active.value === null) return;
  active.value = null;
  frozenYMax.value = null;
  if (svg.value?.hasPointerCapture(e.pointerId)) svg.value.releasePointerCapture(e.pointerId);
  emit("commit");
}

function onContext(e) {
  const idxAttr = e.target.getAttribute?.("data-idx");
  if (idxAttr === null || idxAttr === undefined) return;
  const i = Number(idxAttr);
  if (i === 0 || i === props.points.length - 1) return;      // the end points stay
  hover.value = null;
  emit("update:points", props.points.filter((_, k) => k !== i));
  emit("commit");
}
</script>

<style scoped>
.curve-editor { width: 100%; }
.curve-svg {
  width: 100%;
  height: auto;
  display: block;
  touch-action: none;
  user-select: none;
  cursor: crosshair;
}
.frame { fill: rgba(255, 255, 255, 0.03); stroke: rgba(255, 255, 255, 0.35); stroke-width: 1; }
.grid line { stroke: rgba(255, 255, 255, 0.1); stroke-width: 1; }
.ticks text { fill: #9e9e9e; font-size: 10px; }
.ticks .axis-title { font-size: 11px; fill: #bdbdbd; }
.reference { fill: none; stroke: rgba(255, 255, 255, 0.45); stroke-width: 1; stroke-dasharray: 2 4; }
.board { fill: none; stroke: #9e9e9e; stroke-width: 1.5; stroke-dasharray: 6 4; }
.curve { fill: none; stroke: #42a5f5; stroke-width: 2.5; }
.hit { fill: transparent; cursor: pointer; }
.point { fill: #fff; stroke: #42a5f5; stroke-width: 2; cursor: pointer; }
.point.end { fill: #42a5f5; stroke: #fff; }
.point.active { fill: #ffa726; stroke: #fff; }
.locked .point, .locked .hit { cursor: not-allowed; opacity: 0.55; }
.readout { fill: #e0e0e0; font-size: 10.5px; font-family: monospace; }
</style>
