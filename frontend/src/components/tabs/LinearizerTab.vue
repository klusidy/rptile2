<!--
  Linearizer "level 4". Left column: what the module does (the equations), the centring offsets in volts
  and the correction curve (CurveEditor: "curves"-style control points, CSV save / load, apply to the board).

  Right: the health check - one large square x-y plot of the linearizer's own two inputs and two outputs,
  taken from the capture ring inside the module (lin_core.sv), not from the scope, so it works while the scope
  records something else. One "snapshot" freezes the ring, reads the newest N samples of the shown signals and
  resumes (board-service/modules/lin.py /api/lin/capture); Live repeats that at the chosen transfer rate.
  Inputs (raw detector readings, before the centring offsets) and outputs (the corrected vector) share the
  plot, in two colours. The latest capture is drawn with semi-transparent dots, the previous ones (5 by
  default) fade out. The marginal histograms (top: x, right: y) and the mean markers are those of the latest
  capture. Axes always have the same limits and the drawn area is square.
-->
<template>
  <div class="lin-layout">
    <!-- left: what the module does, the offsets and the correction curve -->
    <div class="lin-left">
      <div class="q-gutter-sm">
        <q-card flat bordered>
          <q-card-section>
            <div class="row items-center no-wrap q-mb-sm">
              <div class="text-subtitle1">Correction</div>
              <q-space />
              <q-toggle v-model="bypass" label="Bypass" dense size="sm" class="text-caption" @update:model-value="setBypass">
                <q-tooltip max-width="280px">
                  On (the reset state): both inputs pass straight through, no offsets, no table. Switch it off to
                  apply the correction below.
                </q-tooltip>
              </q-toggle>
            </div>

            <div class="equations" :class="{ 'equations-off': bypass }">
              <div>ρ = (in<sub>x</sub> − offset<sub>x</sub>)<sup>2</sup> + (in<sub>y</sub> − offset<sub>y</sub>)<sup>2</sup></div>
              <div>out<sub>x</sub> = LUT[ρ] · (in<sub>x</sub> − offset<sub>x</sub>)</div>
              <div>out<sub>y</sub> = LUT[ρ] · (in<sub>y</sub> − offset<sub>y</sub>)</div>
            </div>
            <div class="text-caption text-grey q-mt-xs">
              <template v-if="bypass">Bypassed: out = in, none of this is applied.</template>
              <template v-else>Signals in units of full scale, so ρ = 1 is a vector of full-scale length (beyond it the last table entry is used).</template>
            </div>

            <div class="row no-wrap q-gutter-x-sm q-mt-sm">
              <q-input
                class="col" v-model.number="offsetV.x" type="number" step="0.001" dense outlined
                label="offset_x" suffix="V" hide-bottom-space @change="setOffset('x')"
              >
                <q-tooltip max-width="280px">
                  Subtracted from input x before everything else. Full scale is ±{{ fullScaleV.x }} V (IO channel A
                  in {{ fullScaleV.x > 1 ? "HV" : "LV" }} mode); resolution {{ (fullScaleV.x / 32768 * 1e6).toFixed(0) }} µV.
                </q-tooltip>
              </q-input>
              <q-input
                class="col" v-model.number="offsetV.y" type="number" step="0.001" dense outlined
                label="offset_y" suffix="V" hide-bottom-space @change="setOffset('y')"
              >
                <q-tooltip max-width="280px">
                  Subtracted from input y. Full scale is ±{{ fullScaleV.y }} V (IO channel B in
                  {{ fullScaleV.y > 1 ? "HV" : "LV" }} mode); resolution {{ (fullScaleV.y / 32768 * 1e6).toFixed(0) }} µV.
                </q-tooltip>
              </q-input>
            </div>
            <div v-if="configError" class="text-caption text-negative q-mt-xs">{{ configError }}</div>
          </q-card-section>
        </q-card>

        <q-card flat bordered>
          <q-card-section>
            <div class="row items-center no-wrap q-mb-sm">
              <div class="text-subtitle1">Correction curve</div>
              <q-icon name="help_outline" size="16px" class="q-ml-sm text-grey cursor-help">
                <q-tooltip max-width="300px">
                  Drag a point to move it, click on the curve to add one, right click a point to delete it. The
                  curve is smooth and passes through the points. LUT[ρ] is the factor the vector is multiplied
                  with; the dashed grey line is what the board has now. Edits only reach the board with
                  "Apply to board".
                </q-tooltip>
              </q-icon>
              <q-space />
              <q-btn-toggle
                v-model="curveMode" dense no-caps size="sm" toggle-color="primary" class="toggle-bordered"
                :options="[{ label: 'LUT[ρ]', value: 'lut' }, { label: 'Output radius', value: 'out' }]"
              />
            </div>

            <CurveEditor v-model:points="points" :mode="curveMode" :board-curve="boardCurve" />

            <div class="text-caption q-mt-xs" :class="lutError ? 'text-negative' : dirty ? 'text-warning' : 'text-grey'">
              <template v-if="lutError">{{ lutError }}</template>
              <template v-else-if="dirty">● Edited, not on the board yet &middot; {{ points.length }} points</template>
              <template v-else>The board has this curve &middot; {{ points.length }} points</template>
            </div>

            <div class="row no-wrap q-gutter-x-sm q-mt-sm">
              <q-btn class="col" label="Reset" icon="restart_alt" dense no-caps outline @click="resetCurve">
                <q-tooltip>Back to no correction (all ones). Not sent to the board until "Apply to board".</q-tooltip>
              </q-btn>
              <q-btn class="col" label="Save" icon="download" dense no-caps outline @click="saveCsv">
                <q-tooltip>Save the control points as a csv file (rho,lut).</q-tooltip>
              </q-btn>
              <q-btn class="col" label="Load" icon="upload" dense no-caps outline @click="fileInput.click()">
                <q-tooltip>Load a csv with two columns, rho and lut (a long list of rows is thinned out to a few points).</q-tooltip>
              </q-btn>
              <input ref="fileInput" type="file" accept=".csv,.txt,text/csv,text/plain" class="hidden" @change="loadCsv" />
            </div>
            <q-btn
              class="full-width q-mt-sm" label="Apply to board" icon="memory" color="primary" dense no-caps
              :loading="applying" :disable="!dirty" @click="applyToBoard"
            >
              <q-tooltip max-width="300px">
                Writes all {{ TABLE_DEPTH }} table entries (about half a second). While it runs the board uses a mix
                of old and new entries - switch Bypass on first if that matters.
              </q-tooltip>
            </q-btn>
          </q-card-section>
        </q-card>
      </div>
    </div>

    <div class="lin-right">
      <q-card flat bordered>
        <q-card-section>
          <div class="row items-center q-col-gutter-md">
            <div class="col-auto row items-center no-wrap q-gutter-x-md">
              <q-toggle v-model="showIn" label="Inputs" dense keep-color class="sig-toggle" :style="{ '--sig': IN_COLOR }" />
              <q-toggle v-model="showOut" label="Outputs" dense keep-color class="sig-toggle" :style="{ '--sig': OUT_COLOR }" />
            </div>
            <div class="col-auto" style="width: 110px">
              <q-input v-model.number="samples" type="number" dense outlined min="1" max="2048" label="Points" hide-bottom-space>
                <q-tooltip>
                  Newest N stored samples per capture, 1 to 2048 (the depth of the ring). The transfer time grows
                  with N: about {{ readCostText }} per signal pair at this setting.
                </q-tooltip>
              </q-input>
            </div>
            <div class="col-auto row no-wrap items-center">
              <q-input
                v-model.number="freq" type="number" dense outlined min="0" label="Sampling frequency"
                hide-bottom-space style="width: 150px"
              >
                <q-tooltip>
                  The module stores one sample pair every N clocks of 8 ns (plain subsampling, the same clock for all
                  four signals), so the rate is 125 MHz / N, from 1.9 kHz to 125 MHz, and the value is rounded to the
                  nearest such rate. Pick it so the capture covers several periods of the orbit, and not an exact
                  multiple of the orbit frequency (the dots would pile up).
                </q-tooltip>
              </q-input>
              <q-select v-model="freqUnit" :options="UNITS" dense outlined emit-value map-options style="width: 90px" />
            </div>
            <div class="col-auto" style="width: 110px">
              <q-input
                v-model.number="transfersPerSecond" type="number" dense outlined min="0" step="0.5"
                label="Transfers / s" hide-bottom-space
              >
                <q-tooltip>
                  Live mode: how often a new capture is transferred (default 1 per second; 0 = as fast as the board
                  can read it). It cannot go faster than one capture takes to record and read.
                </q-tooltip>
              </q-input>
            </div>
            <div class="col-auto" style="width: 110px">
              <q-input v-model.number="keep" type="number" dense outlined min="0" max="50" label="Fading trail" hide-bottom-space>
                <q-tooltip>How many previous captures stay on the plot, each fainter than the one after it (0 = only the latest).</q-tooltip>
              </q-input>
            </div>
            <div class="col-auto">
              <q-btn label="Snapshot" color="primary" dense no-caps :loading="busy && !live" :disable="live" @click="snapshot" />
            </div>
            <div class="col-auto">
              <q-toggle v-model="live" label="Live" dense />
            </div>
            <div class="col-auto row items-center no-wrap">
              <q-btn-toggle
                v-model="fixed" dense no-caps size="sm" toggle-color="primary" class="toggle-bordered"
                :options="[{ label: 'Auto scale', value: false }, { label: '±1.0 full scale', value: true }]"
              />
              <q-btn v-if="!fixed" label="Rescale" icon="center_focus_strong" dense flat no-caps size="sm" class="q-ml-xs" @click="rescale">
                <q-tooltip>Auto scale is set by the first capture and then kept (also after zooming/panning). Click to take the limit from the latest capture.</q-tooltip>
              </q-btn>
            </div>
          </div>
          <div class="text-caption text-grey q-mt-sm">{{ rateText }}</div>
          <div class="text-caption" :class="error ? 'text-negative' : 'text-grey'">
            <template v-if="error">{{ error }}</template>
            <template v-else-if="snap">
              {{ snap.samples }} points ending at sample {{ snap.count }} &middot; dt {{ snap.sample_period_ns }} ns &middot;
              read in {{ snap.elapsed_ms }} ms<span v-if="live && measuredRate"> &middot; {{ measuredRate.toFixed(1) }} transfers/s</span>
              <span v-if="snap.bypass"> &middot; module is in bypass: inputs = outputs, no centring</span>
              <span v-if="!snap.complete" class="text-warning"> &middot; ring not completely refreshed (timing) - repeat</span>
            </template>
            <template v-else>
              Press Snapshot or switch on Live. The ring runs all the time, so a snapshot shows the last samples
              before the freeze.
            </template>
          </div>
        </q-card-section>
      </q-card>

      <div class="xy-square q-mt-md">
        <PlotlyChart :data="plotData" :layout="plotLayout" />
      </div>

      <!-- mean and spread of the latest capture, the numbers behind the marginal distributions -->
      <div v-if="stats.length" class="q-mt-sm stats">
        <div v-for="s in stats" :key="s.name" :style="{ color: s.color }">
          <b>{{ s.name }}</b>: mean x {{ s.mx }}, y {{ s.my }} &middot; σ x {{ s.sx }}, y {{ s.sy }}
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onBeforeUnmount, onDeactivated, onMounted, reactive, ref, shallowRef, watch } from "vue";
import { api } from "../../api";
import CurveEditor from "../CurveEditor.vue";
import PlotlyChart from "../PlotlyChart.vue";
import {
  TABLE_DEPTH, csvToPoints, identityPoints, pointsFromSamples, pointsToCsv, pointsToTable,
} from "../../dsp/lutCurve";


// --- left column: bypass, offsets (volts), correction curve ---------------------------------------
const bypass = ref(true);
const offsetV = reactive({ x: 0, y: 0 });          // volts, as shown
const fullScaleV = reactive({ x: 1, y: 1 });       // volts at +-1.0 (IO channel A feeds x, B feeds y: LV 1 V, HV 20 V)
const configError = ref("");

async function refreshConfig() {
  try {
    const modes = await Promise.all(["a", "b"].map((c) => api.get(`/api/io/${c}/gain-mode`).catch(() => null)));
    fullScaleV.x = modes[0]?.mode === "HV" ? 20 : 1;
    fullScaleV.y = modes[1]?.mode === "HV" ? 20 : 1;
    const cfg = await api.get("/api/lin/config");
    bypass.value = !!cfg.bypass;
    offsetV.x = roundV(cfg.offset_x * fullScaleV.x);
    offsetV.y = roundV(cfg.offset_y * fullScaleV.y);
    configError.value = "";
  } catch (e) {
    configError.value = e.message;
  }
}
const roundV = (v) => Math.round(v * 1e6) / 1e6;

async function setBypass(on) {
  try {
    const cfg = await api.post("/api/lin/config", { bypass: on });
    bypass.value = !!cfg.bypass;
    configError.value = "";
  } catch (e) {
    configError.value = e.message;
    refreshConfig();
  }
}
async function setOffset(axis) {
  const fs = fullScaleV[axis];
  const v = Number(offsetV[axis]);
  try {
    if (!Number.isFinite(v) || Math.abs(v) >= fs) throw new Error(`offset_${axis} must be within ±${fs} V`);
    const cfg = await api.post("/api/lin/config", { [`offset_${axis}`]: v / fs });
    offsetV[axis] = roundV(cfg[`offset_${axis}`] * fs);     // as quantised by the register
    configError.value = "";
  } catch (e) {
    configError.value = e.message;
    refreshConfig();
  }
}

const curveMode = ref("lut");
const points = ref(identityPoints());
const appliedKey = ref(JSON.stringify(identityPoints()));   // the points the board table was last made from
const boardCurve = ref(null);                               // {rho, g} read back from the board, for the dashed line
const applying = ref(false);
const lutError = ref("");
const fileInput = ref(null);
const dirty = computed(() => JSON.stringify(points.value) !== appliedKey.value);

// the board's table, thinned out (every 16th of the 8192 entries; the backend names the radius axis rho)
async function readBoardTable() {
  const res = await api.get("/api/lin/table?decimate=16");
  return { rho: res.rho.map((r) => r * r), g: res.coefficients };
}
async function refreshBoardCurve(adoptAsPoints) {
  try {
    boardCurve.value = await readBoardTable();
    if (adoptAsPoints) {
      points.value = pointsFromSamples(boardCurve.value.rho, boardCurve.value.g, 0.003);
      appliedKey.value = JSON.stringify(points.value);
    }
    lutError.value = "";
  } catch (e) {
    lutError.value = `could not read the table from the board: ${e.message}`;
  }
}
async function applyToBoard() {
  applying.value = true;
  try {
    await api.post("/api/lin/table", { coefficients: pointsToTable(points.value) });
    appliedKey.value = JSON.stringify(points.value);
    lutError.value = "";
    await refreshBoardCurve(false);
  } catch (e) {
    lutError.value = e.message;
  } finally {
    applying.value = false;
  }
}
function resetCurve() {
  points.value = identityPoints();
  lutError.value = "";
}
function saveCsv() {
  const url = URL.createObjectURL(new Blob([pointsToCsv(points.value)], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = "lin_curve.csv";
  a.click();
  URL.revokeObjectURL(url);
}
async function loadCsv(ev) {
  const file = ev.target.files?.[0];
  ev.target.value = "";            // the same file can be chosen again
  if (!file) return;
  try {
    points.value = csvToPoints(await file.text());
    lutError.value = "";
  } catch (e) {
    lutError.value = `${file.name}: ${e.message}`;
  }
}

onMounted(async () => {
  await refreshConfig();
  await refreshBoardCurve(true);
});
onActivated(refreshConfig);

const IN_COLOR = "#ffb300";      // inputs: yellow-orange
const OUT_COLOR = "#42a5f5";     // outputs: blue (drain; inputs are the orange source)
const CLK_HZ = 125e6;
const DEPTH = 2048;
const MAX_CLOCKS = 65536;
const READ_US_PER_WORD = 54;     // measured API cost of one bus read
const GROUPS = [
  { id: "in", label: "Input", color: IN_COLOR, keys: ["in0", "in1"] },
  { id: "out", label: "Output", color: OUT_COLOR, keys: ["out0", "out1"] },
];
const UNITS = [
  { label: "Hz", value: 1 },
  { label: "kHz", value: 1e3 },
  { label: "MHz", value: 1e6 },
];
const BASE_OPACITY = 0.5;
const BINS = 60;

const showIn = ref(true);
const showOut = ref(true);
const samples = ref(DEPTH);
const freq = ref(15.625);          // = 125 MHz / 8, the old default of one sample per 64 ns
const freqUnit = ref(1e6);
const transfersPerSecond = ref(1);
const keep = ref(5);
const fixed = ref(false);
const live = ref(false);
const busy = ref(false);
const error = ref("");
const snap = ref(null);
const history = shallowRef([]);     // the latest captures, oldest first (newest = snap)
const measuredRate = ref(0);
const limit = ref(null);            // +-limit of the auto scale, taken from one capture and kept
const viewKey = ref(0);             // bumped by Rescale: forget the user's zoom/pan

const shown = (g) => (g.id === "in" ? showIn.value : showOut.value);
const samplesClamped = computed(() => {
  const n = Math.round(Number(samples.value));
  return Number.isFinite(n) ? Math.min(Math.max(n, 1), DEPTH) : DEPTH;
});
const keepClamped = computed(() => {
  const n = Math.round(Number(keep.value));
  return Number.isFinite(n) ? Math.min(Math.max(n, 0), 50) : 5;
});
// clocks per stored sample actually requested
const decimateClamped = computed(() => {
  const hz = Number(freq.value) * Number(freqUnit.value);
  if (!(hz > 0)) return MAX_CLOCKS;
  return Math.min(Math.max(Math.round(CLK_HZ / hz), 1), MAX_CLOCKS);
});

function timeText(ns) {
  if (ns >= 1e6) return `${(ns / 1e6).toPrecision(3)} ms`;
  if (ns >= 1e3) return `${(ns / 1e3).toPrecision(3)} µs`;
  return `${ns.toPrecision(3)} ns`;
}
function rateStr(hz) {
  if (hz >= 1e6) return `${(hz / 1e6).toPrecision(5)} MHz`;
  if (hz >= 1e3) return `${(hz / 1e3).toPrecision(5)} kHz`;
  return `${hz.toPrecision(5)} Hz`;
}
const rateText = computed(() => {
  const dt = decimateClamped.value * 8;
  return `actual ${rateStr(CLK_HZ / decimateClamped.value)} (${timeText(dt)}) · ${samplesClamped.value} points span ${timeText(dt * samplesClamped.value)}`;
});
const readCostText = computed(() => {
  const ms = (samplesClamped.value * READ_US_PER_WORD) / 1000;
  return `${ms.toFixed(ms < 10 ? 1 : 0)} ms`;
});

// +-limit that holds every shown signal of one capture, 5 % margin
function limitOf(cap) {
  let m = 0;
  for (const g of GROUPS) {
    if (!shown(g)) continue;
    for (const k of g.keys) {
      for (const v of cap?.[k] ?? []) m = Math.max(m, Math.abs(v));
    }
  }
  return m > 0 ? (m / cap.full_scale) * 1.05 : null;
}
function rescale() {
  limit.value = snap.value ? limitOf(snap.value) : null;
  viewKey.value++;
}
watch(fixed, () => { if (!fixed.value) rescale(); });

async function capture() {
  const signals = [];
  if (showIn.value) signals.push("in0", "in1");
  if (showOut.value) signals.push("out0", "out1");
  if (!signals.length) throw new Error("Switch on Inputs and/or Outputs.");
  const res = await api.post("/api/lin/capture", {
    signals, samples: samplesClamped.value, decimate: decimateClamped.value,
  });
  snap.value = res;
  history.value = [...history.value, res].slice(-(keepClamped.value + 1));
  if (!fixed.value && limit.value === null) limit.value = limitOf(res);
  error.value = "";
}

async function snapshot() {
  busy.value = true;
  try {
    await capture();
  } catch (e) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}

let looping = false;
async function liveLoop() {
  if (looping) return;
  looping = true;
  busy.value = true;
  let last = performance.now();
  try {
    while (live.value) {
      const started = performance.now();
      await capture();
      const now = performance.now();
      measuredRate.value = 1000 / (now - last);
      last = now;
      // pace to the chosen transfer rate (0 = back to back); yield at least once so the UI can draw
      const tps = Number(transfersPerSecond.value);
      const wait = tps > 0 ? Math.max(0, 1000 / tps - (now - started)) : 0;
      await new Promise((r) => setTimeout(r, wait));
    }
  } catch (e) {
    error.value = e.message;
    live.value = false;
  } finally {
    looping = false;
    busy.value = false;
  }
}
watch(live, (on) => { if (on) liveLoop(); });
// the tab stays mounted (keep-alive): do not keep freezing the ring in the background
onDeactivated(() => { live.value = false; });
onBeforeUnmount(() => { live.value = false; });

// --- the plot: dots of the latest and the faded earlier captures, marginal histograms, mean markers ---
const lim = computed(() => (fixed.value ? 1 : limit.value ?? 1));
const mean = (a) => a.reduce((s, v) => s + v, 0) / (a.length || 1);
const hasGroup = (cap, g) => shown(g) && cap[g.keys[0]] && cap[g.keys[1]];

function histogram(values, fs, L) {
  const counts = new Array(BINS).fill(0);
  for (const v of values) {
    const i = Math.floor(((v / fs + L) / (2 * L)) * BINS);
    if (i >= 0 && i < BINS) counts[i]++;
  }
  const n = values.length || 1;
  const w = (2 * L) / BINS;
  return { centres: counts.map((_, i) => -L + (i + 0.5) * w), frac: counts.map((c) => c / n), width: w };
}

const plotData = computed(() => {
  const out = [];
  const caps = history.value;
  const N = caps.length;
  const L = lim.value;
  // dots, oldest first so the newest ends up on top; opacity falls with the age of the capture
  caps.forEach((cap, idx) => {
    const age = N - 1 - idx;
    const opacity = BASE_OPACITY * (1 - age / (keepClamped.value + 1));
    for (const g of GROUPS) {
      if (!hasGroup(cap, g)) continue;
      const fs = cap.full_scale;
      out.push({
        x: cap[g.keys[0]].map((v) => v / fs), y: cap[g.keys[1]].map((v) => v / fs),
        type: "scattergl", mode: "markers", showlegend: false, hoverinfo: "skip",
        marker: { size: 3, color: g.color, opacity },
      });
    }
  });
  // latest capture: mean markers and the two marginal distributions
  const cap = snap.value;
  if (cap) {
    const fs = cap.full_scale;
    for (const g of GROUPS) {
      if (!hasGroup(cap, g)) continue;
      const hx = histogram(cap[g.keys[0]], fs, L);
      const hy = histogram(cap[g.keys[1]], fs, L);
      out.push({
        x: [mean(cap[g.keys[0]]) / fs], y: [mean(cap[g.keys[1]]) / fs], type: "scatter", mode: "markers",
        showlegend: false, hoverinfo: "skip",
        marker: { symbol: "cross-thin-open", size: 16, color: g.color, line: { color: g.color, width: 2 } },
      });
      out.push({
        x: hx.centres, y: hx.frac, type: "bar", xaxis: "x2", yaxis: "y2", width: hx.width, showlegend: false,
        marker: { color: g.color, opacity: 0.5 }, hoverinfo: "skip",
      });
      out.push({
        x: hy.frac, y: hy.centres, type: "bar", orientation: "h", xaxis: "x3", yaxis: "y3", width: hy.width,
        showlegend: false, marker: { color: g.color, opacity: 0.5 }, hoverinfo: "skip",
      });
    }
  }
  return out;
});

// the drawn area is square: the plot box is square and l + r = t + b, the main plot takes 80 % of both sides
const MAIN = 0.8;
const plotLayout = computed(() => {
  const L = lim.value;
  const meanShapes = [];
  const cap = snap.value;
  if (cap) {
    for (const g of GROUPS) {
      if (!hasGroup(cap, g)) continue;
      const fs = cap.full_scale;
      const mx = mean(cap[g.keys[0]]) / fs;
      const my = mean(cap[g.keys[1]]) / fs;
      const line = { color: g.color, width: 2, dash: "dot" };
      meanShapes.push(
        { type: "line", xref: "x2", yref: "y2 domain", x0: mx, x1: mx, y0: 0, y1: 1, line },
        { type: "line", xref: "x3 domain", yref: "y3", x0: 0, x1: 1, y0: my, y1: my, line },
      );
    }
  }
  const quiet = { showticklabels: false, showgrid: false, zeroline: false, showline: false };
  return {
    margin: { l: 62, r: 34, t: 34, b: 62 },       // l + r = t + b: a square plot area; the top strip is for the modebar
    showlegend: false,
    bargap: 0,
    barmode: "overlay",
    shapes: meanShapes,
    xaxis: {
      domain: [0, MAIN], anchor: "y", range: [-L, L], autorange: false,
      title: { text: "x (fraction of full scale)" }, zeroline: true, zerolinewidth: 1.5,
    },
    yaxis: {
      domain: [0, MAIN], anchor: "x", range: [-L, L], autorange: false, scaleanchor: "x", scaleratio: 1,
      title: { text: "y (fraction of full scale)" }, zeroline: true, zerolinewidth: 1.5,
    },
    xaxis2: { ...quiet, domain: [0, MAIN], anchor: "y2", matches: "x" },
    yaxis2: { ...quiet, domain: [MAIN + 0.03, 1], anchor: "x2", rangemode: "tozero", fixedrange: true },
    xaxis3: { ...quiet, domain: [MAIN + 0.03, 1], anchor: "y3", rangemode: "tozero", fixedrange: true },
    yaxis3: { ...quiet, domain: [0, MAIN], anchor: "x3", matches: "y" },
    uirevision: `${fixed.value ? "fixed" : "auto"}-${viewKey.value}`,
  };
});

// mean and standard deviation of the latest capture, as fractions of full scale and in volts
const stats = computed(() => {
  const cap = snap.value;
  if (!cap) return [];
  const fs = cap.full_scale;
  const f = (v, axis) => `${v.toFixed(4)} (${(v * fullScaleV[axis] * 1000).toFixed(1)} mV)`;
  const sd = (a, m) => Math.sqrt(a.reduce((s, v) => s + (v - m) ** 2, 0) / (a.length || 1));
  return GROUPS.filter((g) => hasGroup(cap, g)).map((g) => {
    const x = cap[g.keys[0]].map((v) => v / fs);
    const y = cap[g.keys[1]].map((v) => v / fs);
    const mx = mean(x);
    const my = mean(y);
    return { name: g.label + "s", color: g.color, mx: f(mx, "x"), my: f(my, "y"), sx: f(sd(x, mx), "x"), sy: f(sd(y, my), "y") };
  });
});
</script>

<style scoped>
/* left control column: fixed width; the health check takes the rest of the width */
.lin-layout {
  display: flex;
  gap: 16px;
  align-items: flex-start;
}
.lin-left {
  flex: 0 0 400px;
  width: 400px;
  position: sticky;
  top: 0;
  max-height: calc(100vh - 80px - 32px);
  overflow-y: auto;
  padding-right: 4px;
}
.lin-right {
  flex: 1 1 0;
  min-width: 0;
}
/* square box for the plot, as large as the width and the window height allow */
.xy-square {
  width: min(100%, max(440px, calc(100vh - 300px)));
  aspect-ratio: 1 / 1;
  position: relative;
}
.xy-square > :deep(*) {
  position: absolute;
  inset: 0;
}
.sig-toggle { color: var(--sig); }
.sig-toggle :deep(.q-toggle__inner) { color: var(--sig); }
.stats {
  font-size: 12px;
  font-family: monospace;
}
.equations {
  font-family: "Times New Roman", "Cambria Math", serif;
  font-size: 1.15rem;
  line-height: 1.7;
  padding: 6px 12px;
  background: rgba(255, 255, 255, 0.05);
  border-radius: 4px;
}
.equations-off { opacity: 0.45; }
.equations sub, .equations sup { font-size: 0.7em; line-height: 0; }
@media (max-width: 1023px) {
  .lin-layout { flex-direction: column; align-items: stretch; }
  .lin-left { flex: none; width: auto; position: static; max-height: none; }
}
</style>
