<!--
  Named custom-waveform library (board-service/waveform_library.py, via
  modules/asg.py's /api/asg/waveforms) - upload a CSV, name it, see it in
  both channel panels' "Waveform" dropdown (they share this same list via
  useWaveformLibrary.js). The per-waveform preview plot is one period, x =
  sample index (np.arange) - unlike AsgTab.vue's shared preview (real time,
  amp/dc-scaled, per channel), this is the raw stored table, independent of
  any channel - hidden by default per the GUI spec, shown by clicking a
  row's "view" icon.
-->
<template>
  <q-expansion-item label="Waveform Manager" icon="library_music" class="asg-waveform-manager">
    <q-card flat bordered>
      <q-card-section>
        <div class="row q-col-gutter-sm items-end">
          <q-input class="col-4" v-model="uploadName" dense outlined label="Name" />
          <q-file
            class="col-5" v-model="uploadFile" dense outlined label="CSV file" accept=".csv,text/csv"
          />
          <q-btn
            class="col-3" color="primary" dense label="Upload" :loading="uploading"
            :disable="!uploadName || !uploadFile" @click="upload"
          />
        </div>
        <q-banner v-if="uploadError" dense class="bg-negative text-white q-mt-sm">{{ uploadError.message }}</q-banner>

        <q-list bordered separator dense class="q-mt-md">
          <q-item v-for="row in rows" :key="row.key">
            <q-item-section>{{ row.name }}</q-item-section>
            <q-item-section side class="text-caption text-grey">{{ row.length }} samples</q-item-section>
            <q-item-section side>
              <q-btn
                flat dense round icon="visibility" size="sm"
                :color="viewed?.key === row.key ? 'primary' : undefined" @click="toggleView(row)"
              />
            </q-item-section>
            <q-item-section side>
              <q-btn
                v-if="row.kind === 'custom'" flat dense round icon="delete" size="sm" color="negative"
                @click="remove(row)"
              />
            </q-item-section>
          </q-item>
        </q-list>

        <q-slide-transition>
          <div v-if="viewed" class="q-mt-md" style="height: 220px">
            <div class="text-caption text-grey q-mb-xs">{{ viewed.name }} ({{ viewed.samples.length }} samples)</div>
            <PlotlyChart
              :data="viewedTrace"
              :layout="{ xaxis: { title: 'Sample index' }, yaxis: { title: 'Raw counts' } }"
              style="height: 190px"
            />
          </div>
        </q-slide-transition>
      </q-card-section>
    </q-card>
  </q-expansion-item>
</template>

<script setup>
import { computed, ref, watch } from "vue";
import { api } from "../api";
import { useWaveformLibrary } from "../composables/useWaveformLibrary";
import PlotlyChart from "./PlotlyChart.vue";

// Same 5 shapes AsgChannelPanel.vue's dropdown hardcodes - fixed, not
// board-state, so no need to fetch board-service/modules/asg.py's
// GET /waveform-types just to know the list (only used here to fetch a
// SAMPLE array for the "view" plot, via GET /waveform-types/{wave_type}).
const BUILTIN_LABELS = {
  sine: "Sine", square: "Square", triangle: "Triangle",
  sawtooth_up: "Sawtooth Up", sawtooth_down: "Sawtooth Down",
};
const BUILTIN_TABLE_DEPTH = 16384; // matches board-service ASG_TABLE_DEPTH - predefined shapes always fill it

const { waveforms, reload } = useWaveformLibrary();

const rows = computed(() => [
  ...Object.entries(BUILTIN_LABELS).map(([waveType, label]) => ({
    kind: "builtin", key: `builtin:${waveType}`, id: waveType,
    name: `${label} (predefined)`, length: BUILTIN_TABLE_DEPTH,
  })),
  ...waveforms.value.map((wf) => ({ kind: "custom", key: `custom:${wf.id}`, id: wf.id, name: wf.name, length: wf.length })),
]);

const uploadName = ref("");
const uploadFile = ref(null);
const uploading = ref(false);
const uploadError = ref(null);

// Defaults the name field to the CSV's own basename - only if the user
// hasn't already typed one, so picking a file never clobbers a deliberate
// custom name.
watch(uploadFile, (file) => {
  if (file && !uploadName.value) {
    uploadName.value = file.name.replace(/\.[^./\\]+$/, "");
  }
});

async function upload() {
  uploading.value = true;
  uploadError.value = null;
  try {
    const form = new FormData();
    form.append("name", uploadName.value);
    form.append("file", uploadFile.value);
    await api.postForm("/api/asg/waveforms", form);
    uploadName.value = "";
    uploadFile.value = null;
    await reload();
  } catch (err) {
    uploadError.value = err;
  } finally {
    uploading.value = false;
  }
}

async function remove(row) {
  await api.del(`/api/asg/waveforms/${row.id}`);
  if (viewed.value?.key === row.key) viewed.value = null;
  await reload();
}

const viewed = ref(null);
async function toggleView(row) {
  if (viewed.value?.key === row.key) {
    viewed.value = null;
    return;
  }
  const data = row.kind === "builtin"
    ? await api.get(`/api/asg/waveform-types/${row.id}`)
    : await api.get(`/api/asg/waveforms/${row.id}`);
  viewed.value = { key: row.key, name: row.name, samples: data.samples };
}

const viewedTrace = computed(() => {
  if (!viewed.value) return [];
  return [{
    x: viewed.value.samples.map((_, i) => i),
    y: viewed.value.samples,
    type: "scattergl",
    mode: "lines",
    line: { color: "#b39ddb", width: 1.5 },
  }];
});
</script>
