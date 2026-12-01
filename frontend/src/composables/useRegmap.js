/**
 * Fetches /api/modules once (static schema data - offset/name/access/
 * width/signed/reset/description/fields per register, straight from the
 * TOML-generated regmap JSON) and caches it at module scope, so every
 * tab/RawRegisterTable instance shares one fetch instead of one each.
 */
import { ref } from "vue";
import { api } from "../api";

const modules = ref(null);
const loading = ref(false);
const error = ref(null);
let fetchPromise = null;

function load() {
  if (modules.value || fetchPromise) return fetchPromise;
  loading.value = true;
  fetchPromise = api
    .get("/api/modules")
    .then((data) => {
      modules.value = data;
      error.value = null;
    })
    .catch((err) => {
      error.value = err;
    })
    .finally(() => {
      loading.value = false;
    });
  return fetchPromise;
}

export function useRegmap() {
  load();
  return {
    modules,
    loading,
    error,
    reload: () => {
      fetchPromise = null;
      modules.value = null;
      return load();
    },
  };
}
