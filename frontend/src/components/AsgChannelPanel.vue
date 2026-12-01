<!--
  One ASG2 channel's "level 4" controls (AsgTab.vue hosts one of these per
  channel, side by side). Rewritten 2026-09-09 for the ASG2 RTL redesign
  (rptile2/new_asg.md) - see board-service/modules/asg2.py's own docstring
  for the full what-changed rundown. In short:

  - Table depth is now fixed (16384) - no more per-waveform depth tracking,
    and no more "resend frequency after a waveform change" dance (the old
    ASG's frequency math depended on the loaded table's own depth; ASG2's
    doesn't).
  - No more "enabled/zeroed" toggle (zero_{ch} register removed) - set
    amplitude to 0 for the same effect. No more Wrap/Hold=last-sample/
    Ext. gated toggles or First/Last-value fields (all removed from the
    RTL - see asg2.py's docstring for why). The old "auto-enable wrap
    whenever a new waveform loads" hack is gone too - it existed only to
    paper over the old ASG's non-power-of-2 table-wrap phase drift, which
    can't happen any more (ASG2's table is a fixed power-of-2 size, so the
    natural wraparound is always phase-perfect).
  - New: Arm (separate from Trigger - arm now and wait for an external
    trigger later), Auto-rearm, Start phase (degrees - loaded fresh at the
    start of every burst in a sequence, not just the first; useful for a
    synchronized quadrature pair across the two channels), and a live
    status readout (armed / active / finished).

  Every field applies on blur/selection-change (not live per-keystroke).
  Emits `changed` after every successful apply, so AsgTab.vue's shared
  preview plot can refetch immediately rather than waiting for its own
  independent poll.
-->
<template>
  <q-expansion-item class="asg-channel-panel" default-opened>
    <template #header>
      <q-item-section avatar>
        <q-icon name="graphic_eq" :style="{ color: style.hex }" size="sm" />
      </q-item-section>
      <q-item-section>
        <div class="text-subtitle1">Channel {{ channel.toUpperCase() }}</div>
        <div class="text-caption text-grey">
          {{ statusLabel }}<template v-if="form.frequency_hz != null">
            &middot; {{ formatFrequency(form.frequency_hz) }}</template>
        </div>
      </q-item-section>
    </template>

    <q-card flat bordered>
      <q-card-section>
        <q-banner v-if="error" dense class="bg-negative text-white q-mb-sm">{{ error.message }}</q-banner>

        <div class="row q-col-gutter-sm">
          <q-input
            class="col-6" v-model.number="form.frequency_hz" type="number" dense outlined
            label="Frequency (Hz)" @blur="applyConfig" @keyup.enter="blurOnEnter"
          />
          <q-input
            class="col-6" v-model.number="form.amplitude" type="number" step="0.01" dense outlined
            label="Amplitude (1.0 = full scale)" @blur="applyConfig" @keyup.enter="blurOnEnter"
          />
          <q-input
            class="col-6" v-model.number="form.offset" type="number" step="0.01" dense outlined
            label="Offset (+-1.0 = full scale)" @blur="applyConfig" @keyup.enter="blurOnEnter"
          />
          <q-input
            class="col-6" v-model.number="form.start_phase_deg" type="number" step="1" dense outlined
            label="Start phase (deg)" @blur="applyConfig" @keyup.enter="blurOnEnter"
          />
          <q-select
            class="col-6" v-model="waveSourceKey" :options="waveOptions"
            option-value="key" option-label="label" emit-value map-options
            dense outlined label="Waveform" @update:model-value="onWaveChange"
          />
        </div>
        <div class="row items-center justify-between q-mt-xs">
          <div class="text-caption text-grey">Table depth: {{ tableDepth ?? "?" }} samples (fixed)</div>
          <div>
            <q-btn dense flat no-caps icon="lock_clock" label="Arm" size="sm" :loading="loading" @click="manualArm">
              <q-tooltip>
                Arms this channel (output held at the DC offset, phase at the start phase) until a trigger it
                listens to arrives - see Triggers below. The header's SW trigger fires the software one.
              </q-tooltip>
            </q-btn>
          </div>
        </div>
      </q-card-section>

      <q-separator />

      <q-expansion-item dense label="Burst / Repetition" icon="repeat" class="q-mx-md q-my-xs">
        <q-card-section>
          <div class="row items-center q-mb-xs">
            <div class="text-caption text-grey">Burst sequence</div>
            <q-icon name="help_outline" size="xs" class="q-ml-xs text-grey cursor-help">
              <q-tooltip max-width="380px">
                One trigger starts a sequence. <b>Cycles per burst</b>: how many periods of the waveform one burst
                plays (0 = play continuously, no bursts). <b>Bursts per sequence</b>: how many bursts follow one
                trigger (0 = endless). <b>Delay after burst ends</b>: the pause between the end of one burst and the
                start of the next, in 8 ns clocks (0 = no next burst: the sequence stops after the first). Every burst
                starts from the Start phase; between bursts the output rests at the DC offset.
              </q-tooltip>
            </q-icon>
          </div>
          <div class="row q-col-gutter-sm">
            <q-input
              class="col-4" v-model.number="burst.ncyc" type="number" dense outlined
              label="Cycles per burst" @blur="applyBurstRegister('ncyc')" @keyup.enter="blurOnEnter"
            />
            <q-input
              class="col-4" v-model.number="burst.rnum" type="number" dense outlined
              label="Bursts per sequence" @blur="applyBurstRegister('rnum')" @keyup.enter="blurOnEnter"
            />
            <q-input
              class="col-4" v-model.number="burst.rdly" type="number" dense outlined
              label="Delay after burst (clocks)" @blur="applyBurstRegister('rdly')" @keyup.enter="blurOnEnter"
            />
          </div>
          <div class="row items-center q-mt-xs">
            <q-toggle v-model="burst.rearm" dense label="Auto-rearm after sequence" @update:model-value="applyBurstBits" />
            <q-icon name="help_outline" size="xs" class="q-ml-xs text-grey cursor-help">
              <q-tooltip max-width="340px">
                When a sequence has finished the channel normally stays idle until it is armed again. With
                auto-rearm it arms itself at once, so the next trigger alone starts a new sequence.
              </q-tooltip>
            </q-icon>
            <q-space />
            <div class="text-caption text-grey">Status: <b>{{ statusLabel }}</b></div>
          </div>
        </q-card-section>
      </q-expansion-item>

      <q-expansion-item dense label="Triggers" icon="input" class="q-mx-md q-my-xs" @show="loadTriggers">
        <q-card-section>
          <div class="row items-center q-mb-xs">
            <div class="text-caption text-grey">Start this channel (once armed) on</div>
            <q-icon name="help_outline" size="xs" class="q-ml-xs text-grey cursor-help">
              <q-tooltip max-width="340px">
                Every producer on the shared trigger bus is a checkbox; any ticked one starts the armed channel
                (OR). The header's "Start both" ticks Software trigger (ASG) for both channels.
              </q-tooltip>
            </q-icon>
          </div>
          <div class="trigger-grid">
            <q-checkbox
              v-for="src in triggers.sources" :key="src.name" :model-value="src.enabled" dense size="sm"
              :label="src.label" @update:model-value="(v) => setTrigger(src.name, v)"
            />
          </div>
          <div v-if="triggers.error" class="text-negative text-caption q-mt-xs">{{ triggers.error }}</div>
        </q-card-section>
      </q-expansion-item>
    </q-card>
  </q-expansion-item>
</template>

<script setup>
import { computed, onActivated, onMounted, reactive, ref } from "vue";
import { api } from "../api";
import { useWaveformLibrary } from "../composables/useWaveformLibrary";
import { useRegisterSync } from "../composables/useRegisterSync";

const props = defineProps({
  channel: { type: String, required: true }, // 'a' | 'b'
});
const emit = defineEmits(["changed"]);

// Hex for the icon accent, quasar for q-toggle's `color` prop - Quasar's
// built-in Material palette already ships blue/orange, so no custom SCSS
// is needed to get the blue=A/orange=B coding the GUI spec asked for.
const CHANNEL_STYLE = {
  a: { hex: "#42a5f5", quasar: "blue-5" },
  b: { hex: "#ffa726", quasar: "orange-5" },
};
const style = computed(() => CHANNEL_STYLE[props.channel]);

const BUILTIN_WAVE_TYPES = [
  { key: "builtin:sine", label: "Sine", kind: "builtin", value: "sine" },
  { key: "builtin:square", label: "Square", kind: "builtin", value: "square" },
  { key: "builtin:triangle", label: "Triangle", kind: "builtin", value: "triangle" },
  { key: "builtin:sawtooth_up", label: "Sawtooth Up", kind: "builtin", value: "sawtooth_up" },
  { key: "builtin:sawtooth_down", label: "Sawtooth Down", kind: "builtin", value: "sawtooth_down" },
];
const { waveforms } = useWaveformLibrary();
const waveOptions = computed(() => [
  ...BUILTIN_WAVE_TYPES,
  ...waveforms.value.map((wf) => ({ key: `custom:${wf.id}`, label: `${wf.name} (custom)`, kind: "custom", value: wf.id })),
]);
// The hardware only holds raw samples, so the board service remembers which built-in shape / library
// entry it loaded last (GET config -> `waveform`, persisted) and refresh() takes the selection from
// there. Blank when nothing is known; the preview then shows whatever table is loaded.
const waveSourceKey = ref(null);

const form = reactive({ frequency_hz: null, amplitude: null, offset: null, start_phase_deg: null });
const tableDepth = ref(null);
const status = reactive({ armed: false, cyc_active: false, rep_finished: false });
const burst = reactive({ ncyc: null, rnum: null, rdly: null, rearm: false });
const loading = ref(false);
const error = ref(null);
const triggers = reactive({ sources: [], error: "" });

async function loadTriggers() {
  try {
    triggers.sources = (await api.get(`/api/asg/${props.channel}/triggers`)).sources;
    triggers.error = "";
  } catch (err) {
    triggers.error = err.message;
  }
}

async function setTrigger(name, enabled) {
  const names = triggers.sources.filter((s) => (s.name === name ? enabled : s.enabled)).map((s) => s.name);
  try {
    triggers.sources = (await api.post(`/api/asg/${props.channel}/triggers`, { sources: names })).sources;
    triggers.error = "";
  } catch (err) {
    triggers.error = err.message;
    await loadTriggers();
  }
}

const statusLabel = computed(() => {
  if (status.cyc_active) return "running";
  if (status.armed) return "armed";
  if (status.rep_finished) return "finished";
  return "idle";
});

// Enter should apply immediately, same as tabbing/clicking away - forcing
// a blur is simplest since every field's real apply logic already lives in
// its own @blur handler; no separate keyup-specific apply path to keep in
// sync with it.
function blurOnEnter(event) {
  event.target.blur();
}

async function manualArm() {
  loading.value = true;
  error.value = null;
  try {
    await api.post(`/api/asg/${props.channel}/arm`);
    await refresh();
    emit("changed");
  } catch (err) {
    error.value = err;
  } finally {
    loading.value = false;
  }
}

function formatFrequency(hz) {
  if (hz >= 1e6) return `${(hz / 1e6).toFixed(3)} MHz`;
  if (hz >= 1e3) return `${(hz / 1e3).toFixed(3)} kHz`;
  return `${hz.toFixed(3)} Hz`;
}

async function refresh() {
  loading.value = true;
  error.value = null;
  try {
    const ch = props.channel;
    const [cfg, sts] = await Promise.all([
      api.get(`/api/asg/${ch}/config`),
      api.get(`/api/asg/${ch}/status`),
    ]);
    form.frequency_hz = cfg.frequency_hz;
    form.amplitude = cfg.amplitude;
    form.offset = cfg.offset;
    form.start_phase_deg = cfg.start_phase_deg;
    tableDepth.value = cfg.table_depth;
    burst.rearm = cfg.rearm;
    // what was loaded last, remembered by the board service (also across a reboot); stays as it is
    // when unknown (e.g. an arbitrary uploaded table)
    if (cfg.waveform) waveSourceKey.value = cfg.waveform;

    status.armed = sts.armed;
    status.cyc_active = sts.cyc_active;
    status.rep_finished = sts.rep_finished;

    const bulk = await api.get(`/api/reg/asg2?raw=false`);
    const regs = bulk.registers;
    loadTriggers();
    burst.ncyc = regs[`ncyc_${ch}`].value;
    burst.rnum = regs[`rnum_${ch}`].value;
    burst.rdly = regs[`rdly_${ch}`].value;
  } catch (err) {
    error.value = err;
  } finally {
    loading.value = false;
  }
}

async function applyConfig() {
  loading.value = true;
  error.value = null;
  try {
    await api.post(`/api/asg/${props.channel}/config`, {
      frequency_hz: form.frequency_hz,
      amplitude: form.amplitude,
      offset: form.offset,
      start_phase_deg: form.start_phase_deg,
    });
    await refresh();
    emit("changed");
  } catch (err) {
    error.value = err;
  } finally {
    loading.value = false;
  }
}

async function onWaveChange(key) {
  const opt = waveOptions.value.find((o) => o.key === key);
  if (!opt) return;
  loading.value = true;
  error.value = null;
  try {
    if (opt.kind === "builtin") {
      await api.post(`/api/asg/${props.channel}/waveform/builtin`, { wave_type: opt.value });
    } else {
      await api.post(`/api/asg/${props.channel}/waveform/custom/${opt.value}`);
    }
    // ASG2's table is a fixed depth (unlike the old ASG's variable-size
    // table), so - unlike the old panel - there's no need to resend
    // frequency_hz here: the phase-accumulator step doesn't depend on
    // which waveform is loaded any more.
    await refresh();
    emit("changed");
  } catch (err) {
    error.value = err;
  } finally {
    loading.value = false;
  }
}

async function applyBurstRegister(name) {
  loading.value = true;
  error.value = null;
  try {
    await api.put(`/api/reg/asg2/name/${name}_${props.channel}?raw=false`, { value: burst[name] });
    emit("changed");
  } catch (err) {
    error.value = err;
  } finally {
    loading.value = false;
  }
}

async function applyBurstBits() {
  loading.value = true;
  error.value = null;
  try {
    await api.post(`/api/asg/${props.channel}/config`, {
      rearm: burst.rearm,
    });
    emit("changed");
  } catch (err) {
    error.value = err;
  } finally {
    loading.value = false;
  }
}

onMounted(refresh);
// App.vue's tab panels use keep-alive - re-sync with hardware every time
// this tab is re-shown, same reasoning as RouterTab.vue's own onActivated.
onActivated(refresh);
// ...and immediately, not just on tab-reactivation, whenever ASG2 registers
// change from any source (the raw register drawer, this panel's own write,
// a future 3rd-party client) - see useRegisterSync.js/ws_broadcast.py.
useRegisterSync("asg2", refresh);
</script>

<style scoped>
.asg-channel-panel {
  border: 1px solid #333;
  border-radius: 4px;
}
.trigger-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 0;
}
</style>
