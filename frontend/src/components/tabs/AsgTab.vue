<!--
  ASG "level 4" - one shared time-domain preview of both channels' actual
  output (GET /api/asg/{channel}/waveform/preview - amp/dc-scaled, laid out
  on a real microsecond time axis using the channel's own frequency_hz/
  table_depth, computed here rather than re-deriving the DAC math the
  backend already owns) plus one AsgChannelPanel per channel on the left,
  and the shared custom-waveform library at the bottom.

  This is deliberately a *shape* preview, not a scope capture - see the
  design discussion in chat: it reconstructs what the ASG should be
  outputting from its own configured table/frequency/amp/offset, not a
  real ADC-recorded trace.
-->
<template>
  <div class="row q-col-gutter-md">
    <div class="col-12 col-md-4">
      <div class="q-gutter-sm">
        <q-card flat bordered>
          <q-card-section class="q-py-sm">
            <div class="row no-wrap items-center q-gutter-x-sm">
              <q-btn
                class="col-auto" color="primary" no-caps no-wrap dense label="Start both"
                :loading="startBusy" @click="startBoth"
              >
                <q-tooltip>Arm both channels &amp; SW trigger. Forces both channels to respond to SW trigger.</q-tooltip>
              </q-btn>
              <div class="col column items-start">
                <q-toggle v-model="alwaysOn" label="Always on" dense :disable="startBusy" @update:model-value="setAlwaysOn" />
                <div class="always-on-note">Automatically arm &amp; trigger after board reset</div>
              </div>
              <q-btn
                class="col-auto" color="primary" no-caps no-wrap dense label="SW trigger"
                :loading="trigBusy" @click="swTrigger"
              >
                <q-tooltip>Fires the ASG software trigger. Starts the channels that are armed and respond to it.</q-tooltip>
              </q-btn>
            </div>
            <div v-if="startError" class="text-negative text-caption q-mt-xs">{{ startError }}</div>
          </q-card-section>
        </q-card>
        <AsgChannelPanel channel="a" @changed="fetchPreviews" />
        <AsgChannelPanel channel="b" @changed="fetchPreviews" />
        <AsgWaveformManager />
      </div>
    </div>

    <div class="col-12 col-md-8">
      <q-card flat bordered>
        <q-card-section>
          <div class="row items-center q-mb-sm q-col-gutter-sm">
            <div class="col text-subtitle1">Signal Preview</div>
            <q-input
              class="col-auto" v-model.number="previewWindowUs" type="number" dense outlined
              label="Window (µs)" style="width: 120px" @blur="fetchPreviews"
            />
            <q-btn dense flat round icon="refresh" size="sm" :loading="loading" @click="fetchPreviews" />
          </div>
          <q-banner v-if="error" dense class="bg-warning text-black q-mb-sm">{{ error.message }}</q-banner>
          <div style="height: 420px">
            <PlotlyChart :data="previewData" :layout="previewLayout" />
          </div>
        </q-card-section>
      </q-card>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, reactive, ref } from "vue";
import { api } from "../../api";
import AsgChannelPanel from "../AsgChannelPanel.vue";
import AsgWaveformManager from "../AsgWaveformManager.vue";
import PlotlyChart from "../PlotlyChart.vue";

const CHANNEL_COLORS = { a: "#42a5f5", b: "#ffa726" };
// Points-per-trace cap for high-frequency signals (a 10 MHz sine in a
// 100us window would otherwise need ~1000 * table_depth raw points) -
// covers the full requested window at a coarser stride instead of
// truncating it early.
const MAX_PREVIEW_POINTS = 4000;

const startBusy = ref(false);
const startError = ref("");
const alwaysOn = ref(false);

async function startBoth() {
  startBusy.value = true;
  startError.value = "";
  try {
    await api.post("/api/asg/start-both");
    await fetchPreviews();
  } catch (err) {
    startError.value = err.message;
  } finally {
    startBusy.value = false;
  }
}

const trigBusy = ref(false);
async function swTrigger() {
  trigBusy.value = true;
  startError.value = "";
  try {
    await api.post("/api/asg/sw-trigger");
    await fetchPreviews();
  } catch (err) {
    startError.value = err.message;
  } finally {
    trigBusy.value = false;
  }
}

async function setAlwaysOn(enabled) {
  startBusy.value = true;
  startError.value = "";
  try {
    const r = await api.post("/api/asg/always-on", { enabled });
    alwaysOn.value = r.enabled;
  } catch (err) {
    startError.value = err.message;
    await loadAlwaysOn();
  } finally {
    startBusy.value = false;
  }
}

async function loadAlwaysOn() {
  try {
    alwaysOn.value = (await api.get("/api/asg/always-on")).enabled;
  } catch (err) {
    startError.value = err.message;
  }
}

const previewWindowUs = ref(100);
const previews = reactive({ a: null, b: null });
const loading = ref(false);
const error = ref(null);

async function fetchPreviews() {
  loading.value = true;
  error.value = null;
  try {
    const [a, b] = await Promise.all([
      api.get("/api/asg/a/waveform/preview"),
      api.get("/api/asg/b/waveform/preview"),
    ]);
    previews.a = a;
    previews.b = b;
  } catch (err) {
    error.value = err;
  } finally {
    loading.value = false;
  }
}

// ncyc > 0 means burst mode: `rnum` bursts (0 = endless) of `ncyc` table periods each, the next one
// starting `rdly` dac clocks after the previous one ENDED (0 = never: the sequence stalls after the first
// burst). Every burst starts at the channel's start phase. While gated (before the first trigger, between
// bursts, after the sequence) the output is the DC offset alone - preview.dc, in the same counts as `samples`.
// Returns y(tUs) for one trigger at t = 0, reading preview.samples at native resolution whatever the plot
// stride is, so how many points are drawn stays independent of whether each one is right.
function startIndex(preview) {
  return Math.round(((preview.start_phase_deg || 0) / 360) * preview.table_depth) % preview.table_depth;
}

function makeBurstEvaluator(preview, dtUs) {
  const { samples, table_depth, ncyc, rnum, rdly_cycles, dac_clk_hz, dc } = preview;
  const start = startIndex(preview);
  const burstUs = ncyc * dtUs * table_depth;
  const delayUs = (rdly_cycles / dac_clk_hz) * 1e6;
  const cycleUs = burstUs + delayUs;
  const lastBurst = delayUs === 0 ? 1 : rnum === 0 ? Infinity : rnum;

  return (tUs) => {
    const burstIndex = delayUs === 0 ? (tUs < burstUs ? 0 : 1) : Math.floor(tUs / cycleUs);
    if (burstIndex >= lastBurst) return dc;
    const tInCycle = tUs - burstIndex * cycleUs;
    if (tInCycle >= burstUs) return dc; // in the gap between bursts
    return samples[(Math.floor(tInCycle / dtUs) + start) % table_depth];
  };
}

function buildTimeTrace(preview, windowUs) {
  const { samples, frequency_hz, table_depth, ncyc } = preview;
  if (!samples.length) return { x: [], y: [] };
  if (!frequency_hz || frequency_hz <= 0 || !table_depth) {
    // No meaningful period (unconfigured/DC) - just show the raw table
    // once, spread flat across the window.
    return { x: samples.map((_, i) => (i / samples.length) * windowUs), y: samples };
  }

  const dtUs = 1e6 / frequency_hz / table_depth;
  const neededPoints = Math.max(1, Math.ceil(windowUs / dtUs));
  const stride = Math.max(1, Math.ceil(neededPoints / MAX_PREVIEW_POINTS));
  const stepUs = dtUs * stride;
  const pointCount = Math.min(neededPoints, MAX_PREVIEW_POINTS);

  const evalY = ncyc > 0
    ? makeBurstEvaluator(preview, dtUs)
    : (tUs) => samples[(Math.floor(tUs / dtUs) + startIndex(preview)) % table_depth];

  const x = new Array(pointCount);
  const y = new Array(pointCount);
  for (let i = 0; i < pointCount; i++) {
    const tUs = i * stepUs;
    x[i] = tUs;
    y[i] = evalY(tUs);
  }
  return { x, y };
}

const previewData = computed(() => {
  const traces = [];
  for (const ch of ["a", "b"]) {
    if (!previews[ch]) continue;
    const { x, y } = buildTimeTrace(previews[ch], previewWindowUs.value);
    traces.push({
      x, y, type: "scattergl", mode: "lines",
      name: `Channel ${ch.toUpperCase()}`,
      line: { color: CHANNEL_COLORS[ch], width: 1.5 },
    });
  }
  return traces;
});
const previewLayout = { xaxis: { title: "Time (µs)" }, yaxis: { title: "DAC counts" } };

onMounted(() => { fetchPreviews(); loadAlwaysOn(); });
// App.vue's tab panels use keep-alive - re-sync every time this tab is
// re-shown, same reasoning as RouterTab.vue/AsgChannelPanel.vue's own
// onActivated.
onActivated(() => { fetchPreviews(); loadAlwaysOn(); });
</script>

<style scoped>
.always-on-note {
  font-size: 10px;
  line-height: 1.1;
  opacity: 0.65;
}
</style>
