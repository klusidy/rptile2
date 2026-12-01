<!--
  Filter bank "level 4" - two entirely different channel types, not 4
  copies of one panel (board-service/modules/filter.py's own module doc):

  - ch0/ch1 (biquad): lowpass/highpass select + cutoff-frequency input + a
    small live Bode-plot preview. This hardware only cleanly supports two
    specific single-pole designs (not a general biquad), so "type +
    cutoff" is the whole story, not a generic properties table of raw
    aa/bb/kk/pp.
  - ch2/ch3 (moving-average): a window-size input (samples) + bypass, no
    cutoff/type choice and no Bode plot - filter.py's own /movavg endpoint
    derives the reciprocal and re-latches the window in one call.

  level3 is intentionally not used for either card (filter.py's setters
  carry no @gui_property tag), same as Scope's own hand-written-only
  panels.

  Bode math (biquad cards only) is the same frontend/src/dsp/eqFilter.js
  used (and then backed out of) for the IO tab - reused here against
  whatever aa/bb/kk/pp the board actually reports after a request (which
  may have clamped), so the plot always shows the real achieved response,
  not the idealized target.
-->
<template>
  <div class="row q-gutter-md">
    <q-card v-for="ch in BIQUAD_CHANNELS" :key="ch" flat bordered class="filter-card">
      <q-card-section>
        <div class="row items-center justify-between q-mb-sm">
          <div class="text-subtitle1">{{ CHANNEL_LABELS[ch] }}</div>
          <q-toggle
            :model-value="drafts[ch].bypass" label="Bypass" dense
            @update:model-value="(v) => setBypass(ch, v)"
          />
        </div>

        <q-banner v-if="errors[ch]" dense class="bg-warning text-black q-mb-sm">{{ errors[ch] }}</q-banner>

        <div class="row q-col-gutter-sm items-start">
          <div class="col-6">
            <q-select
              v-model="drafts[ch].filter_type" :options="['lowpass', 'highpass']"
              dense outlined label="Type" :disable="drafts[ch].bypass"
            />
          </div>
          <div class="col-6">
            <q-input
              v-model.number="drafts[ch].cutoff_hz" type="number" dense outlined
              label="Cutoff" suffix="Hz" :disable="drafts[ch].bypass"
            />
          </div>
        </div>

        <div class="row items-center q-col-gutter-sm q-mt-sm">
          <div class="col-6">
            <q-btn
              label="Apply" color="primary" dense class="full-width"
              :loading="applying[ch]" :disable="drafts[ch].bypass"
              @click="applyBiquad(ch)"
            />
          </div>
          <div class="col-6 text-caption text-grey" v-if="config[ch]">
            achieved: {{ achievedText(ch) }}
          </div>
        </div>

        <div style="height: 260px" class="q-mt-sm">
          <PlotlyChart :data="plotData[ch]" :layout="plotLayout" />
        </div>
      </q-card-section>
    </q-card>

    <q-card v-for="ch in MOVAVG_CHANNELS" :key="ch" flat bordered class="filter-card filter-card-movavg">
      <q-card-section>
        <div class="row items-center justify-between q-mb-sm">
          <div class="text-subtitle1">{{ CHANNEL_LABELS[ch] }}</div>
          <q-toggle
            :model-value="drafts[ch].bypass" label="Bypass" dense
            @update:model-value="(v) => setMovAvgBypass(ch, v)"
          />
        </div>

        <q-banner v-if="errors[ch]" dense class="bg-warning text-black q-mb-sm">{{ errors[ch] }}</q-banner>

        <div class="row q-col-gutter-sm items-start">
          <div class="col-12">
            <q-select
              v-model="drafts[ch].mode" :options="MOVAVG_MODES" emit-value map-options dense outlined
              label="Mode" :disable="drafts[ch].bypass"
            />
          </div>
          <div class="col-12">
            <q-input
              v-model.number="drafts[ch].window_size" type="number" dense outlined
              :label="drafts[ch].mode === 'average' ? 'Window size' : drafts[ch].mode === 'delay' ? 'Delay (window size)' : 'Baseline (window size)'"
              suffix="samples" :disable="drafts[ch].bypass"
              :min="1" :max="2048"
            />
          </div>
          <template v-if="drafts[ch].mode === 'difference'">
            <div class="col-6">
              <q-input
                v-model.number="drafts[ch].diff_gain" type="number" dense outlined
                label="Gain" :disable="drafts[ch].bypass || drafts[ch].normalize_hz > 0"
                :min="0" :max="7.99" step="0.1"
              />
            </div>
            <div class="col-6">
              <q-input
                v-model.number="drafts[ch].normalize_hz" type="number" dense outlined clearable
                label="Unit gain at" suffix="Hz" :disable="drafts[ch].bypass"
              />
            </div>
          </template>
        </div>

        <div class="row items-center q-col-gutter-sm q-mt-sm">
          <div class="col-6">
            <q-btn
              label="Apply" color="primary" dense class="full-width"
              :loading="applying[ch]" :disable="drafts[ch].bypass"
              @click="applyMovAvg(ch)"
            />
          </div>
          <div class="col-6 text-caption text-grey" v-if="config[ch]">
            {{ movAvgSummary(ch) }}
          </div>
        </div>
      </q-card-section>
    </q-card>
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, reactive } from "vue";
import { api } from "../../api";
import { useRegisterSync } from "../../composables/useRegisterSync";
import { eqFilterBodeData } from "../../dsp/eqFilter";
import PlotlyChart from "../PlotlyChart.vue";

const ADC_CLK_HZ = 125_000_000;
const BIQUAD_CHANNELS = ["ch0", "ch1"];
const MOVAVG_CHANNELS = ["ch2", "ch3"];
const MOVAVG_MODES = [
  { label: "Moving average", value: "average" },
  { label: "Delay line", value: "delay" },
  { label: "Difference (differentiator)", value: "difference" },
];
const channels = [...BIQUAD_CHANNELS, ...MOVAVG_CHANNELS];
const CHANNEL_LABELS = {
  ch0: "Filter #0 (biquad)", ch1: "Filter #1 (biquad)",
  ch2: "Filter #2 (ring buffer)", ch3: "Filter #3 (ring buffer)",
};

const config = reactive(Object.fromEntries(channels.map((ch) => [ch, null])));
const drafts = reactive(Object.fromEntries(channels.map((ch) => [
  ch,
  BIQUAD_CHANNELS.includes(ch)
    ? { filter_type: "lowpass", cutoff_hz: 10000, bypass: true }
    : { window_size: 256, bypass: true, mode: "average", diff_gain: 1.0, normalize_hz: null },
])));
const applying = reactive({});
const errors = reactive({});

async function loadChannel(ch) {
  try {
    const c = await api.get(`/api/filter/${ch}/summary`);
    config[ch] = c;
    drafts[ch].bypass = c.bypass;
    if (c.type === "biquad") {
      if (c.filter_type === "lowpass" || c.filter_type === "highpass") {
        drafts[ch].filter_type = c.filter_type;
        drafts[ch].cutoff_hz = Math.round(c.cutoff_hz);
      }
    } else {
      drafts[ch].window_size = c.window_size;
      drafts[ch].mode = c.mode;
      if (c.mode === "difference") drafts[ch].diff_gain = Math.round(c.diff_gain * 1000) / 1000;
    }
    errors[ch] = null;
  } catch (err) {
    errors[ch] = err.message;
  }
}

function loadAll() {
  channels.forEach(loadChannel);
}

onMounted(loadAll);
onActivated(loadAll);
useRegisterSync("filter", loadAll);

async function setBypass(ch, bypass) {
  applying[ch] = true;
  try {
    config[ch] = await api.post(`/api/filter/${ch}/config`, { bypass });
    drafts[ch].bypass = bypass;
    errors[ch] = null;
  } catch (err) {
    errors[ch] = err.message;
  } finally {
    applying[ch] = false;
  }
}

async function applyBiquad(ch) {
  applying[ch] = true;
  errors[ch] = null;
  try {
    config[ch] = await api.post(`/api/filter/${ch}/config`, {
      filter_type: drafts[ch].filter_type,
      cutoff_hz: drafts[ch].cutoff_hz,
      bypass: false,
    });
    drafts[ch].cutoff_hz = Math.round(config[ch].cutoff_hz);
  } catch (err) {
    errors[ch] = err.message;
  } finally {
    applying[ch] = false;
  }
}

async function setMovAvgBypass(ch, bypass) {
  applying[ch] = true;
  try {
    config[ch] = await api.post(`/api/filter/${ch}/movavg`, { bypass });
    drafts[ch].bypass = bypass;
    errors[ch] = null;
  } catch (err) {
    errors[ch] = err.message;
  } finally {
    applying[ch] = false;
  }
}

async function applyMovAvg(ch) {
  applying[ch] = true;
  errors[ch] = null;
  try {
    const body = { window_size: drafts[ch].window_size, mode: drafts[ch].mode, bypass: false };
    if (drafts[ch].mode === "difference") {
      if (drafts[ch].normalize_hz > 0) body.diff_normalize_hz = drafts[ch].normalize_hz;
      else body.diff_gain = drafts[ch].diff_gain;
    }
    config[ch] = await api.post(`/api/filter/${ch}/movavg`, body);
    drafts[ch].window_size = config[ch].window_size;
    if (config[ch].mode === "difference") drafts[ch].diff_gain = Math.round(config[ch].diff_gain * 1000) / 1000;
  } catch (err) {
    errors[ch] = err.message;
  } finally {
    applying[ch] = false;
  }
}

function movAvgSummary(ch) {
  const c = config[ch];
  if (c.bypass) return "bypassed (raw passthrough)";
  if (c.mode === "delay") return `delay ${c.delay_clocks} clocks (${c.delay_ns.toFixed(0)} ns)`;
  if (c.mode === "difference") {
    return `difference, gain ${c.diff_gain.toFixed(3)}, baseline ${c.baseline_ns.toFixed(0)} ns`
      + (c.saturated ? " - SATURATED" : "");
  }
  return `average of ${c.window_size} samples`;
}

function achievedText(ch) {
  const c = config[ch];
  if (!c) return "";
  if (c.bypass) return "bypassed (raw passthrough)";
  if (c.filter_type === "custom") return "non-standard raw coefficients (edited via raw registers?)";
  return `${c.filter_type} @ ${c.cutoff_hz.toFixed(1)} Hz`;
}

const plotData = computed(() => {
  const out = {};
  for (const ch of BIQUAD_CHANNELS) {
    const c = config[ch];
    if (!c) {
      out[ch] = [];
      continue;
    }
    const bode = eqFilterBodeData(c, ADC_CLK_HZ, { numPoints: 150 });
    out[ch] = [
      {
        x: bode.freqHz, y: bode.magnitudeDb,
        type: "scattergl", mode: "lines", line: { color: "#42a5f5", width: 1.5 }, showlegend: false,
      },
    ];
  }
  return out;
});

const plotLayout = {
  xaxis: { type: "log", title: { text: "Hz" } },
  yaxis: { title: { text: "dB" } },
  margin: { l: 40, r: 10, t: 10, b: 30 },
};
</script>

<style scoped>
.filter-card {
  width: 480px;
}
.filter-card-movavg {
  width: 320px;
}
</style>
