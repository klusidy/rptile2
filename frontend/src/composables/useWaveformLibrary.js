/**
 * Shared, module-scope list of named custom ASG waveforms (board-service's
 * waveform_library.py, via modules/asg.py's /api/asg/waveforms) - same
 * "fetch once, share the ref" pattern as useRegmap.js. Both channel panels'
 * wave-type dropdowns and the Waveform Manager list need the same data;
 * this way a rename/upload/delete in one place is visible everywhere
 * without prop-drilling through AsgTab.vue.
 */
import { ref } from "vue";
import { api } from "../api";

const waveforms = ref([]);
const loading = ref(false);
const error = ref(null);
let fetchPromise = null;

function load() {
  if (fetchPromise) return fetchPromise;
  loading.value = true;
  fetchPromise = api
    .get("/api/asg/waveforms")
    .then((data) => {
      waveforms.value = data;
      error.value = null;
    })
    .catch((err) => {
      error.value = err;
    })
    .finally(() => {
      loading.value = false;
      fetchPromise = null;
    });
  return fetchPromise;
}

load();

export function useWaveformLibrary() {
  return { waveforms, loading, error, reload: load };
}
