<!--
  Scope "level 4" - first-cut live preview MVP (board-service/modules/
  scope.py's /api/scope/preview WS feed). A sampling-frequency control (the
  user-facing framing of the one real hardware knob, dec_factor - see
  hzToDecFactor below) applied via dec_factor on the WS query string - no
  software-side reduction, see scope.py's own comments - and a start/stop
  toggle that opens/closes the WS connection and plots whatever arrives.

  Layout: a fixed-width control column on the left (same on any monitor),
  the plots on the right sized to the window - line plot in the upper,
  slightly larger part, the two x-y plots below - so nothing needs scrolling.
  Explanations live in "?" hover tooltips, not in the page.

  The long-capture box (/api/scope/long-capture/*) stacks below Live
  Preview in that same narrow left column, not spanning the full width -
  it's a control panel, not something that needs the plot's own width.
  Hand-written, not auto-generated - a real capture returns a WAV file,
  not a JSON blob a generic action card could show, and blocks for roughly
  the requested duration (no async job/progress infra yet, see scope.py's
  own long_capture_download docstring), so it needs its own busy state.
-->
<template>
  <div class="scope-layout">
    <div class="scope-left">
      <div class="left-stack">
        <q-card flat bordered>
          <q-card-section>
            <div class="row items-center no-wrap q-mb-sm">
              <div class="text-subtitle1">Live Preview</div>
              <q-space />
              <q-toggle v-model="previewRampTest" label="Ramp test" dense size="sm" class="text-caption" :disable="streaming">
                <q-tooltip>Diagnostic ramp instead of the ADC data</q-tooltip>
              </q-toggle>
            </div>

            <q-banner v-if="error" dense class="bg-warning text-black q-mb-sm">{{ error }}</q-banner>
            <q-banner v-else-if="!activeChannels.length" dense class="bg-info text-black q-mb-sm">
              No channels routed - use the Router tab to feed something into Scope Ch0-3 first.
            </q-banner>

            <div class="row items-center no-wrap q-gutter-x-sm">
              <q-input
                class="col" v-model.number="previewFreqHz" type="number" dense outlined
                label="Sampling frequency (Hz)" :min="1" :max="ADC_CLK_HZ" :disable="streaming"
              />
              <q-btn
                :label="streaming ? 'Stop' : 'Start'" :color="streaming ? 'negative' : 'primary'"
                :icon="streaming ? 'stop' : 'play_arrow'" no-wrap class="start-stop" @click="toggleStreaming"
              />
            </div>
            <div class="text-caption text-grey q-mt-xs">
              decimation factor: {{ decFactor }} &middot; actual rate: {{ formatHz(ADC_CLK_HZ / decFactor) }}
            </div>

            <div class="channel-legend q-mt-sm">
              <div v-for="ch in [0, 1, 2, 3]" :key="ch" class="channel-legend-item">
                <q-icon name="circle" :style="{ color: CHANNEL_COLORS[ch] }" size="8px" class="q-mr-xs" />{{ channelLabel(ch) }}
              </div>
            </div>
          </q-card-section>
        </q-card>

        <q-card flat bordered>
          <q-card-section>
            <div class="row items-center no-wrap q-mb-sm">
              <div class="text-subtitle1">Trigger</div>
              <q-icon name="help_outline" size="16px" class="q-ml-sm text-grey cursor-help">
                <q-tooltip>One shared trigger for all channels.</q-tooltip>
              </q-icon>
            </div>

            <q-banner v-if="triggerError" dense class="bg-warning text-black q-mb-sm">{{ triggerError }}</q-banner>

            <q-select
              class="q-mb-md" v-model="triggerSource" :options="triggerSourceOptions" emit-value map-options
              dense outlined label="Trigger source" @update:model-value="setTriggerSource"
            />
            <q-btn
              v-if="triggerSource === 'sw_scope'" label="Pulse SW Trigger" color="primary" outline dense
              class="full-width q-mb-md" @click="pulseSwTrigger"
            />

            <div class="row items-center no-wrap q-mb-xs">
              <div class="text-subtitle2">Trigger setup</div>
              <q-icon name="help_outline" size="16px" class="q-ml-sm text-grey cursor-help">
                <q-tooltip max-width="260px">
                  Only channels #0 and #1 can be trigger sources. Channels #2 and #3 are missing the comparator and
                  divider capabilities.
                </q-tooltip>
              </q-icon>
            </div>
            <div v-for="ch in triggerCapableChannels" :key="ch" class="trigger-row">
              <div class="row items-center no-wrap q-mb-xs">
                <q-icon name="circle" :style="{ color: CHANNEL_COLORS[ch] }" size="10px" class="q-mr-sm" />
                <div class="text-body2">{{ channelLabel(ch) }}</div>
              </div>
              <div class="row items-center no-wrap q-gutter-x-sm">
                <q-btn-toggle
                  v-model="triggerChannels[ch].edge" dense no-caps no-wrap unelevated
                  :toggle-color="channelColorName(ch)" toggle-text-color="black"
                  :options="[
                    { label: 'Rise', value: false, icon: 'arrow_upward' },
                    { label: 'Fall', value: true, icon: 'arrow_downward' },
                  ]"
                  class="edge-toggle toggle-bordered"
                  @update:model-value="(v) => setTriggerEdge(ch, v)"
                />
                <q-space />
                <q-input
                  v-model.number="triggerChannels[ch].low" type="number" step="0.01" dense outlined label="Low"
                  class="level-input" @change="setTriggerLow(ch, triggerChannels[ch].low)"
                >
                  <q-tooltip>Low threshold, fraction of full scale (±1.0)</q-tooltip>
                </q-input>
                <q-input
                  v-model.number="triggerChannels[ch].high" type="number" step="0.01" dense outlined label="High"
                  class="level-input" @change="setTriggerHigh(ch, triggerChannels[ch].high)"
                >
                  <q-tooltip>High threshold, fraction of full scale (±1.0)</q-tooltip>
                </q-input>
              </div>
            </div>

            <div class="text-caption text-grey q-mt-sm">
              Trigger-bus debug latch: <span class="text-mono">{{ triggerBusLatchDisplay }}</span>
              <q-btn label="Clear" dense flat size="sm" class="q-ml-sm" @click="clearTriggerLatch" />
            </div>
          </q-card-section>
        </q-card>

        <q-card flat bordered>
          <q-card-section>
            <div class="row items-center no-wrap q-mb-sm">
              <div class="text-subtitle1">Long Capture</div>
              <q-icon name="help_outline" size="16px" class="q-ml-sm text-grey cursor-help">
                <q-tooltip max-width="280px">
                  Downloads a .wav. Blocks for roughly the capture duration. Note that the duration/sampling
                  frequency settings are different from the live preview.
                </q-tooltip>
              </q-icon>
              <q-space />
              <q-toggle v-model="longRampTest" label="Ramp test" dense size="sm" class="text-caption" :disable="longCaptureBusy">
                <q-tooltip>Diagnostic ramp instead of the ADC data</q-tooltip>
              </q-toggle>
            </div>

            <q-banner v-if="longCaptureError" dense class="bg-warning text-black q-mb-md">
              {{ longCaptureError }}
            </q-banner>

            <div class="text-caption text-grey q-mb-xs">Channels to save</div>
            <div class="channel-checks q-mb-sm">
              <q-checkbox
                v-for="ch in [0, 1, 2, 3]" :key="ch" size="40px"
                v-model="longChannels" :val="ch" :disable="longCaptureBusy" keep-color
                :color="channelColorName(ch)" :label="channelLabel(ch)"
              />
            </div>

            <div class="row no-wrap q-gutter-x-sm">
              <q-input
                class="col" v-model.number="longDurationS" type="number" dense outlined
                label="Duration (s)" :min="0" step="0.01" :disable="longCaptureBusy"
              />
              <q-input
                class="col" v-model.number="longFreqHz" type="number" dense outlined
                label="Sampling frequency (Hz)" :min="1" :max="ADC_CLK_HZ" :disable="longCaptureBusy"
              />
            </div>
            <div class="text-caption text-grey q-mt-xs q-mb-sm">
              decimation factor: {{ longDecFactor }} &middot; actual rate: {{ formatHz(ADC_CLK_HZ / longDecFactor) }}
            </div>

            <div class="capture-limit q-mb-sm" :class="{ 'capture-limit-over': overMaxDuration }">
              <div class="text-caption">Max duration at this decimation/channel count</div>
              <div class="text-h6">
                <span v-if="maxDurationS !== null">{{ maxDurationS.toFixed(3) }} s</span>
                <span v-else>-</span>
              </div>
              <div class="text-caption">
                Requested: {{ (longDurationS * ADC_CLK_HZ / Math.max(longDecFactor, 1) / 1e6).toFixed(3) }}M
                samples/channel
              </div>
            </div>
            <q-btn
              label="Download WAV" color="primary" icon="download" class="full-width"
              :loading="longCaptureBusy" :disable="!longChannels.length || longDurationS <= 0"
              @click="downloadLongCapture"
            />
          </q-card-section>
        </q-card>
      </div>
    </div>

    <!-- upper ~55 %: line plot, lower ~45 %: the two x-y plots, sized to the window so nothing needs scrolling -->
    <div class="scope-right">
      <q-card flat bordered class="plot-card">
        <q-card-section class="plot-section">
          <div class="row items-center q-gutter-sm view-toolbar">
            <q-btn-toggle
              v-model="viewMode" dense no-caps size="sm" toggle-color="primary" class="toggle-bordered"
              :options="[{ label: 'Time', value: 'time' }, { label: 'Spectrum', value: 'spectrum' }]"
            />
            <template v-if="viewMode === 'spectrum'">
              <span class="text-caption text-grey">x</span>
              <q-btn-toggle
                v-model="specLogX" dense no-caps size="sm" toggle-color="primary" class="toggle-bordered"
                :options="[{ label: 'lin', value: false }, { label: 'log', value: true }]"
              />
              <span class="text-caption text-grey">y</span>
              <q-btn-toggle
                v-model="specLogY" dense no-caps size="sm" toggle-color="primary" class="toggle-bordered"
                :options="[{ label: 'lin', value: false }, { label: 'log', value: true }]"
              />
              <q-select
                v-model="specAverage" :options="SPEC_AVERAGE_OPTIONS" dense outlined options-dense
                label="Average" class="average-select"
              />
              <q-icon name="help_outline" size="16px" class="text-grey cursor-help">
                <q-tooltip max-width="320px">
                  Power spectral density of the live frames (Hann window, mean removed), in full scale squared per
                  Hz. The resolution is the sampling frequency divided by the 4096 samples of a frame: lower the
                  sampling frequency to resolve narrower lines. Average = the number of successive frames the
                  spectrum is averaged over.
                </q-tooltip>
              </q-icon>
              <span class="text-caption text-grey spectrum-info">{{ spectrumInfo }}</span>
            </template>
          </div>
          <div class="plot-box"><PlotlyChart :data="plotData" :layout="plotLayout" /></div>
        </q-card-section>
      </q-card>

      <!-- x-y scatter views of the same live frames: ch0 vs ch1 and ch2 vs ch3 -->
      <div class="xy-area">
        <div class="row items-center q-gutter-sm xy-toolbar">
          <div class="text-subtitle2">x-y view</div>
          <q-icon name="help_outline" size="16px" class="text-grey cursor-help">
            <q-tooltip max-width="280px">
              One dot per sample of the current frame. Lower the sampling frequency so a frame spans several periods
              of the signal.
            </q-tooltip>
          </q-icon>
          <q-btn-toggle
            v-model="xyFixedRange" dense no-caps size="sm" toggle-color="primary" class="toggle-bordered"
            :options="[{ label: 'Auto scale', value: false }, { label: '±1.0 full scale', value: true }]"
          />
          <q-btn v-if="!xyFixedRange" label="Rescale" icon="center_focus_strong" dense flat no-caps size="sm" @click="xyResetKey++">
            <q-tooltip>Auto scale is set by the first frame and then kept (also after zooming/panning). Click to take the limit from the current frame.</q-tooltip>
          </q-btn>
          <q-toggle v-model="xyEqualAxes" label="Equal axes" dense size="sm" class="text-caption">
            <q-tooltip>Same scale on x and y, so a sine/cosine pair is a circle. Off: the plot fills its box.</q-tooltip>
          </q-toggle>
        </div>
        <div class="xy-row">
          <q-card v-for="pair in xyPairs" :key="pair.id" flat bordered class="plot-card">
            <q-card-section class="plot-section">
              <div class="text-caption text-grey xy-caption">
                <span :style="{ color: CHANNEL_COLORS[pair.x] }">{{ channelLabel(pair.x) }}</span> (x) vs
                <span :style="{ color: CHANNEL_COLORS[pair.y] }">{{ channelLabel(pair.y) }}</span> (y)
                <span v-if="pair.points"> &middot; {{ pair.points }} points</span>
                <span v-else> &middot; waiting for data</span>
              </div>
              <div class="plot-box">
                <XyScatter
                  :xs="pair.xs" :ys="pair.ys" color="#ffffff" symmetric latch :equal-axes="xyEqualAxes" :reset-key="xyResetKey"
                  :x-color="CHANNEL_COLORS[pair.x]" :y-color="CHANNEL_COLORS[pair.y]"
                  :x-title="channelLabel(pair.x)" :y-title="channelLabel(pair.y)" :fixed="xyFixedRange"
                />
              </div>
            </q-card-section>
          </q-card>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onBeforeUnmount, onMounted, reactive, ref, shallowReactive, toRaw, watch } from "vue";
import { api } from "../../api";
import { useBoardSetting } from "../../composables/useBoardSetting";
import PlotlyChart from "../PlotlyChart.vue";
import XyScatter from "../XyScatter.vue";
import { sourceLabel } from "../../routerSourceLabels";
import { averagePsd, psdOneSided } from "../../spectrum";

const CHANNEL_COLORS = { 0: "#42a5f5", 1: "#ffa726", 2: "#66bb6a", 3: "#ef5350" };

const ADC_CLK_HZ = 125_000_000;

// Sampling frequency is the user-facing control (decimation factor is a
// hardware implementation detail most users shouldn't need to know about,
// let alone compute by hand against a 125MHz ADC clock) - decFactor is
// derived from it and shown as small print underneath, per-channel actual
// rate included since integer decimation rarely lands exactly on the
// requested frequency.
function hzToDecFactor(hz) {
  return Math.max(1, Math.round(ADC_CLK_HZ / Math.max(hz, 1)));
}
function formatHz(hz) {
  if (hz >= 1e6) return `${(hz / 1e6).toFixed(3)} MHz`;
  if (hz >= 1e3) return `${(hz / 1e3).toFixed(3)} kHz`;
  return `${hz.toFixed(1)} Hz`;
}

// kept on the board (survives reload and reboot); 12.5 MHz = decimation 10
const DEFAULT_FREQ_HZ = 12_500_000;
const previewFreqHz = useBoardSetting("scope.preview_freq_hz", DEFAULT_FREQ_HZ);
const decFactor = computed(() => hzToDecFactor(previewFreqHz.value));
const streaming = ref(false);
const previewRampTest = ref(false);
const error = ref(null);
const activeChannels = ref([]);
// channel -> router_source enum name ('none' if unrouted) - drives the
// "#0 IN1"-style labels below instead of a bare "Ch 0", see
// routerSourceLabels.js. Defaults to 'none' for all 4 until the first
// refreshActiveChannels() response arrives.
const channelSources = reactive({ 0: "none", 1: "none", 2: "none", 3: "none" });
function channelLabel(ch) {
  return `#${ch} ${sourceLabel(channelSources[ch])}`;
}
const sampleRateHz = ref(ADC_CLK_HZ);
const frames = reactive({});  // channel -> latest sample array

// --- spectrum view: the same live frames as a power spectral density, computed here in the browser ---
// Kept on the board like the other GUI settings. The frame is 4096 samples, so the resolution is
// sampling frequency / 4096; successive frames are averaged to calm the scatter of a single estimate.
const viewMode = useBoardSetting("scope.view_mode", "time");        // "time" | "spectrum"
const specLogX = useBoardSetting("scope.spectrum_log_x", true);
const specLogY = useBoardSetting("scope.spectrum_log_y", true);
const specAverage = useBoardSetting("scope.spectrum_average", 4);   // frames
const SPEC_AVERAGE_OPTIONS = [1, 4, 16, 64];
const spectra = shallowReactive({});  // channel -> {freqs, psd, count, df, enbw, n, fs}, replaced as a whole per frame

function updateSpectrum(ch) {
  const samples = frames[ch];
  if (!samples) return;
  const fs = sampleRateHz.value;
  const r = psdOneSided(Array.from(toRaw(samples), (v) => v / STREAM_FULL_SCALE), fs);
  const prev = spectra[ch];
  const avg = averagePsd(prev && prev.fs === fs ? prev : null, r.psd, specAverage.value);
  spectra[ch] = { freqs: r.freqs, psd: avg.psd, count: avg.count, df: r.df, enbw: r.enbw, n: r.n, fs };
}
function clearSpectra() {
  for (const ch of Object.keys(spectra)) delete spectra[ch];
}
// switching to the spectrum view: show something at once, from the frames already there
watch(viewMode, (mode) => {
  if (mode === "spectrum") for (const ch of Object.keys(frames)) updateSpectrum(ch);
});

let ws = null;

// --- Trigger (source select + per-channel comparator setup + debug latch) ---

const TRIGGER_SOURCE_LABELS = {
  immediate: "Immediate (no wait)",
  ch0: "Channel 0", ch1: "Channel 1", ch2: "Channel 2", ch3: "Channel 3",
  asg_a: "ASG Channel A", asg_b: "ASG Channel B",
  sw_asg: "Software (ASG)", sw_scope: "Software (Scope)",
  ext_dio0_p: "External DIO0_P", ext_dio0_n: "External DIO0_N",
};
// Populated on mount from GET /api/scope/trigger-source's own `available`
// list, not hardcoded here - board-service's TRIGGER_SOURCES is the source
// of truth for which names are actually valid.
const triggerSourceNames = ref([]);
// Scope channels without a comparator (see channelCapabilities below) are not offered as sources, and the
// ones that are get named after what is routed into them.
const triggerSourceOptions = computed(() =>
  triggerSourceNames.value
    .filter((v) => {
      const m = /^ch(\d)$/.exec(v);
      return !m || channelCapabilities[Number(m[1])]?.has_trigger;
    })
    .map((v) => {
      const m = /^ch(\d)$/.exec(v);
      return { label: m ? `Scope #${m[1]} ${sourceLabel(channelSources[Number(m[1])])}` : (TRIGGER_SOURCE_LABELS[v] ?? v), value: v };
    }),
);
// Quasar palette names matching CHANNEL_COLORS (blue-5, orange-5, green-5, red-5), for components that take a
// palette colour (checkbox, toggle) instead of a CSS colour
const CHANNEL_COLOR_NAMES = { 0: "blue-5", 1: "orange-5", 2: "green-5", 3: "red-5" };
const channelColorName = (ch) => CHANNEL_COLOR_NAMES[ch];

const triggerSource = ref("immediate");
const triggerError = ref(null);
const triggerChannels = reactive({
  0: { edge: false, low: 0, high: 0 },
  1: { edge: false, low: 0, high: 0 },
  2: { edge: false, low: 0, high: 0 },
  3: { edge: false, low: 0, high: 0 },
});
const triggerBusLatch = ref(0);
const triggerBusLatchDisplay = computed(() => `0x${triggerBusLatch.value.toString(16).padStart(4, "0")}`);

// ch0/ch1 keep the level comparator (and the divider-based averaging
// decimator); ch2/ch3 have neither - see /api/scope/channel-capabilities
// (board-service/modules/scope.py). Fetched, not hardcoded, so this
// follows a future hardware change instead of silently going stale.
const channelCapabilities = reactive({
  0: { has_divider: true, has_trigger: true },
  1: { has_divider: true, has_trigger: true },
  2: { has_divider: false, has_trigger: false },
  3: { has_divider: false, has_trigger: false },
});
const triggerCapableChannels = computed(() => [0, 1, 2, 3].filter((ch) => channelCapabilities[ch].has_trigger));

async function refreshChannelCapabilities() {
  try {
    const data = await api.get("/api/scope/channel-capabilities");
    for (const ch of [0, 1, 2, 3]) {
      if (data[ch]) channelCapabilities[ch] = data[ch];
    }
  } catch {
    // Non-fatal - falls back to the ch0/1-have-it/ch2/3-don't defaults
    // above, which match every board this project has shipped so far.
  }
}

async function refreshTriggerSource() {
  try {
    const data = await api.get("/api/scope/trigger-source");
    triggerSource.value = data.source;
    triggerSourceNames.value = data.available;
  } catch (err) {
    triggerError.value = err.message;
  }
}

async function setTriggerSource(value) {
  triggerError.value = null;
  try {
    await api.post(`/api/scope/trigger-source?source=${encodeURIComponent(value)}`);
  } catch (err) {
    triggerError.value = err.message;
  }
}

async function pulseSwTrigger() {
  triggerError.value = null;
  try {
    await api.post("/api/scope/sw-trigger");
  } catch (err) {
    triggerError.value = err.message;
  }
}

async function refreshTriggerChannels() {
  try {
    for (const ch of triggerCapableChannels.value) {
      const data = await api.get(`/api/scope/ch${ch}/trigger-level`);
      triggerChannels[ch].edge = data.trig_edge;
      triggerChannels[ch].low = data.low;
      triggerChannels[ch].high = data.high;
    }
  } catch (err) {
    triggerError.value = err.message;
  }
}

async function setTriggerEdge(ch, value) {
  triggerError.value = null;
  try {
    await api.post(`/api/scope/ch${ch}/trigger-level`, { trig_edge: value });
  } catch (err) {
    triggerError.value = err.message;
  }
}
async function setTriggerLow(ch, value) {
  triggerError.value = null;
  try {
    await api.post(`/api/scope/ch${ch}/trigger-level`, { low: value });
  } catch (err) {
    triggerError.value = err.message;
  }
}
async function setTriggerHigh(ch, value) {
  triggerError.value = null;
  try {
    await api.post(`/api/scope/ch${ch}/trigger-level`, { high: value });
  } catch (err) {
    triggerError.value = err.message;
  }
}

async function refreshTriggerLatch() {
  try {
    const data = await api.get("/api/reg/oscilloscope/name/trig_bus_latch");
    triggerBusLatch.value = data.value;
  } catch (err) {
    triggerError.value = err.message;
  }
}
async function clearTriggerLatch() {
  triggerError.value = null;
  try {
    await api.put("/api/reg/oscilloscope/name/trig_bus_latch", { value: 0 });
    await refreshTriggerLatch();
  } catch (err) {
    triggerError.value = err.message;
  }
}

async function refreshActiveChannels() {
  try {
    const data = await api.get("/api/scope/active-channels");
    activeChannels.value = data.channels;
    if (data.sources) Object.assign(channelSources, data.sources);
    if (!longChannels.value.length) longChannels.value = [...data.channels];
  } catch (err) {
    error.value = err.message;
  }
}

// --- Long capture (/api/scope/long-capture/*) ---

const longChannels = ref([]);
const longDurationS = useBoardSetting("scope.long_duration_s", 0.1);
const longFreqHz = useBoardSetting("scope.long_freq_hz", DEFAULT_FREQ_HZ);
const longDecFactor = computed(() => hzToDecFactor(longFreqHz.value));
const longRampTest = ref(false);
const longCaptureBusy = ref(false);
const longCaptureError = ref(null);
const capacity = ref(null);  // {reservation_bytes, chunk_bytes_max, adc_clk_hz, bytes_per_sample}

async function refreshCapacity() {
  try {
    capacity.value = await api.get("/api/scope/long-capture/capacity");
  } catch (err) {
    longCaptureError.value = err.message;
  }
}

// Client-side estimate only, so the GUI can show a live number as duration/
// decimation/channel-count change - the backend re-derives and validates
// the real thing itself on every request and is the actual source of truth
// (a request that doesn't fit gets a clear 400, not a silent truncation).
//
// No warmup overhead to account for (2026-08-26: WARMUP_CHUNKS_PER_CHANNEL
// reverted in favor of the RTL's own per-channel chan_en - see Scope
// module.md) - _compute_layout's per-channel pool is exactly
// chunks_per_channel * chunk_bytes, which _plan_chunking already sizes to
// just cover the requested total, so the whole per-channel budget is
// usable with no subtraction.
const maxDurationS = computed(() => {
  if (!capacity.value || !longChannels.value.length) return null;
  const { reservation_bytes, bytes_per_sample, max_samples_per_channel } = capacity.value;
  const usableBytes = reservation_bytes / longChannels.value.length;
  const sampleRate = ADC_CLK_HZ / Math.max(longDecFactor.value, 1);
  // the reservation is split between the channels, and one capture is also limited by what the 24-bit
  // trig_post_samp register can count (max_samples_per_channel, 134 ms at full rate)
  const samples = Math.min(usableBytes / bytes_per_sample, max_samples_per_channel ?? Infinity);
  return samples / sampleRate;
});

// requested duration does not fit the capture buffer: the max-duration box turns red
const overMaxDuration = computed(() => maxDurationS.value !== null && longDurationS.value > maxDurationS.value);

// YYYYMMDDTHHMMSS in this computer's local time
function localStamp() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}T${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
}

async function downloadLongCapture() {
  longCaptureError.value = null;
  longCaptureBusy.value = true;
  try {
    const params = new URLSearchParams({
      duration_s: String(longDurationS.value),
      // Sorted, not raw click order - longChannels is a Quasar checkbox
      // group (v-model appends/removes whatever's toggled, in toggle
      // order), and the WAV's own channel order matches this list's order
      // exactly (board-service/modules/scope.py's _stream_wav_chunks).
      // board-service now sorts defensively too either way, but keeping
      // this predictable here as well beats depending on that alone.
      channels: [...longChannels.value].sort((a, b) => a - b).join(","),
      dec_factor: String(longDecFactor.value),
      ramp_test: String(longRampTest.value),
      // the file name carries OUR local time: the board has no battery-backed clock and is usually hours off
      stamp: localStamp(),
    });
    const resp = await fetch(`/api/scope/long-capture/download?${params}`);
    if (!resp.ok) {
      let detail = resp.statusText;
      try {
        detail = (await resp.json()).detail ?? detail;
      } catch {
        // non-JSON error body - fall back to statusText
      }
      throw new Error(detail);
    }
    const blob = await resp.blob();
    const match = (resp.headers.get("content-disposition") || "").match(/filename="([^"]+)"/);
    const filename = match ? match[1] : "capture.wav";

    const objectUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(objectUrl);
  } catch (err) {
    longCaptureError.value = err.message;
  } finally {
    longCaptureBusy.value = false;
  }
}

function connect() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${location.host}/api/scope/preview?dec_factor=${decFactor.value}&ramp_test=${previewRampTest.value}`;
  ws = new WebSocket(url);
  ws.onopen = () => {
    error.value = null;
  };
  ws.onmessage = (event) => {
    const frame = JSON.parse(event.data);
    if (frame.error) {
      error.value = frame.error;
      return;
    }
    error.value = null;
    sampleRateHz.value = frame.sample_rate_hz;
    for (const ch of Object.keys(frame.channels)) {
      frames[ch] = frame.channels[ch];
    }
    activeChannels.value = Object.keys(frame.channels).map(Number);
    for (const ch of Object.keys(spectra)) if (!(ch in frame.channels)) delete spectra[ch];
    if (viewMode.value === "spectrum") for (const ch of Object.keys(frame.channels)) updateSpectrum(ch);
  };
  ws.onerror = () => {
    error.value = "WebSocket connection error";
  };
  ws.onclose = () => {
    streaming.value = false;
  };
}

function toggleStreaming() {
  if (streaming.value) {
    ws?.close();
    ws = null;
    streaming.value = false;
  } else {
    for (const ch of Object.keys(frames)) delete frames[ch];   // the first new frame sets the x-y auto scale
    clearSpectra();
    xyResetKey.value++;
    connect();
    streaming.value = true;
  }
}

// Raw samples arrive as int16 counts (unchanged wire format - converting
// server-side would cost real memory/CPU on a multi-megasample capture for
// no benefit, since this is purely a display concern). Scaled by 1/32768
// here, client-side, only for the plot - so the trace lines up visually
// against the trigger Low/High fields above, which are already +-1.0
// (2026-09-04 Q1.15 change) - the two would otherwise show incomparable
// units in the same panel.
const STREAM_FULL_SCALE = 32768;

const timeTraces = computed(() =>
  Object.keys(frames).map((ch) => {
    const samples = frames[ch];
    const dtUs = 1_000_000 / sampleRateHz.value;
    return {
      x: samples.map((_, i) => i * dtUs),
      y: samples.map((v) => v / STREAM_FULL_SCALE),
      type: "scattergl",
      mode: "lines",
      name: channelLabel(Number(ch)),
      line: { color: CHANNEL_COLORS[ch], width: 1 },
    };
  }),
);

const SPECTRUM_FLOOR = 1e-30;   // a log axis cannot show 0

// bin 0 (DC, mean removed) is left out: it is ~0 and has no place on a log frequency axis
const spectrumTraces = computed(() =>
  Object.keys(spectra).map((ch) => {
    const spec = spectra[ch];
    return {
      x: spec.freqs.slice(1),
      y: spec.psd.slice(1).map((p) => Math.max(p, SPECTRUM_FLOOR)),
      type: "scattergl",
      mode: "lines",
      name: channelLabel(Number(ch)),
      line: { color: CHANNEL_COLORS[ch], width: 1 },
    };
  }),
);

const plotData = computed(() => (viewMode.value === "spectrum" ? spectrumTraces.value : timeTraces.value));

// what the user needs to know about the resolution of the spectrum on screen
const spectrumInfo = computed(() => {
  const first = Object.values(spectra)[0];
  if (!first) return "waiting for data";
  return `N = ${first.n} \u00b7 \u0394f = ${formatHz(first.df)} \u00b7 noise bandwidth ${formatHz(first.enbw)} (Hann) ` +
    `\u00b7 averaged ${first.count}/${specAverage.value} frames`;
});

// A different uirevision per view/scale: zoom and pan survive new frames, but not a change of what is plotted.
const plotLayout = computed(() =>
  viewMode.value === "spectrum"
    ? {
        xaxis: {
          title: { text: "frequency" }, type: specLogX.value ? "log" : "linear",
          tickformat: ".3~s", ticksuffix: "Hz", hoverformat: ".4~s",
        },
        yaxis: {
          title: { text: "PSD (full scale\u00b2 / Hz)" }, type: specLogY.value ? "log" : "linear",
          exponentformat: "power",
        },
        legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom" },
        margin: { l: 70, r: 20, t: 35, b: 45 },
        uirevision: `spectrum-${specLogX.value}-${specLogY.value}`,
      }
    : {
        xaxis: { title: { text: "time (\u00b5s)" } },
        yaxis: { title: { text: "amplitude (\u00b11.0 = full scale)" } },
        // legend above the plot: below it, it ran into the time axis title on a short plot
        legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom" },
        margin: { l: 55, r: 20, t: 35, b: 45 },
        uirevision: "time",
      },
);

// --- x-y scatter plots: in1 vs in2 and in3 vs in4 (scope channels 0/1 and 2/3) ---
// Semi-transparent dots, so the density of the orbit shows where the signal spends its time. Equal axis
// scaling (a circle must look like a circle) either auto-ranged or locked to the full-scale square.
const XY_PAIR_DEFS = [
  { id: "xy01", x: 0, y: 1, color: "#42a5f5" },
  { id: "xy23", x: 2, y: 3, color: "#66bb6a" },
];
const xyFixedRange = ref(false);
const xyEqualAxes = ref(true);
const xyResetKey = ref(0);   // bumped on every Start and by the Rescale button: the auto scale is taken again

const xyPairs = computed(() =>
  XY_PAIR_DEFS.map((def) => {
    const xs = frames[def.x];
    const ys = frames[def.y];
    const n = xs && ys ? Math.min(xs.length, ys.length) : 0;
    return {
      ...def,
      points: n,
      xs: n ? Array.from({ length: n }, (_, i) => xs[i] / STREAM_FULL_SCALE) : [],
      ys: n ? Array.from({ length: n }, (_, i) => ys[i] / STREAM_FULL_SCALE) : [],
    };
  }),
);

// Live-polled (not just on mount/clear) - a sticky latch is only useful for
// debugging if you can actually watch it change in real time. A signal
// that's genuinely, continuously crossing its comparator thresholds will
// re-populate the latch within milliseconds of any clear - polling is what
// makes that visible as "yes, still pulsing" instead of looking like the
// clear silently did nothing.
let triggerLatchPollId = null;

onMounted(async () => {
  refreshActiveChannels();
  refreshCapacity();
  refreshTriggerSource();
  await refreshChannelCapabilities();
  refreshTriggerChannels();
  refreshTriggerLatch();
  triggerLatchPollId = setInterval(refreshTriggerLatch, 500);
});
onBeforeUnmount(() => {
  if (triggerLatchPollId) clearInterval(triggerLatchPollId);
});
onActivated(refreshActiveChannels);
onBeforeUnmount(() => ws?.close());
</script>

<style scoped>
/* left control column: fixed width on any monitor; right side takes the rest, sized to the window */
.scope-layout {
  display: flex;
  gap: 16px;
  align-items: flex-start;
}
.scope-left {
  flex: 0 0 400px;
  width: 400px;
  /* on a short window only this column scrolls, the plots stay put (same height as .scope-right) */
  max-height: calc(100vh - 80px - 32px);
  overflow-y: auto;
  padding-right: 4px;
}
.left-stack {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.start-stop {
  width: 110px;
  height: 40px;
}
/* #0 and #1 in one column, #2 and #3 in the next */
.channel-checks {
  display: grid;
  grid-template-columns: 1fr 1fr;
  grid-template-rows: auto auto;
  grid-auto-flow: column;
}
/* window minus the 80 px header and the 16 px padding of the tab panel on both sides */
.scope-right {
  flex: 1 1 0;
  min-width: 0;
  display: grid;
  grid-template-rows: 11fr 9fr;
  gap: 12px;
  height: calc(100vh - 80px - 32px);
  min-height: 520px;
}
.plot-card {
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.plot-section {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 8px;
}
.plot-box {
  flex: 1;
  min-height: 0;
  position: relative;
}
.plot-box > :deep(*) {
  position: absolute;
  inset: 0;
}
.xy-area {
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.xy-toolbar {
  flex: none;
}
.view-toolbar {
  flex: none;
  margin-bottom: 2px;
}
/* the Time / Spectrum / lin / log buttons all the same, a little wider width */
.view-toolbar :deep(.q-btn) {
  min-width: 72px;
}
.average-select {
  width: 104px;
}
.spectrum-info {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}
.xy-row {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.xy-caption {
  flex: none;
  line-height: 1.2;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.channel-legend {
  display: flex;
  flex-wrap: nowrap;
  gap: 8px;
  font-size: 11px;
  color: #9e9e9e;
}
.channel-legend-item {
  flex: 1 1 0;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.trigger-row + .trigger-row {
  margin-top: 12px;
}
.edge-toggle :deep(.q-btn) {
  padding: 3px 9px;
  font-size: 0.82rem;
}
.level-input {
  width: 88px;
}
.capture-limit {
  padding: 8px 12px;
  border-left: 4px solid #42a5f5;
  background: rgba(66, 165, 245, 0.14);
  border-radius: 4px;
}
.capture-limit-over {
  border-left-color: #ef5350;
  background: rgba(239, 83, 80, 0.16);
}
@media (max-width: 1023px) {
  .scope-layout {
    flex-direction: column;
    align-items: stretch;
  }
  .scope-left {
    flex: none;
    width: auto;
    max-height: none;
    overflow-y: visible;
    padding-right: 0;
  }
  .scope-right {
    height: auto;
    grid-template-rows: 420px 380px;
  }
}
</style>
