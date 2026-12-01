/**
 * The build the board is running (GET /api/build, see board-service/build_manifest.py): its title and
 * version, and the manifest - which modules it has, the tile (small / large) each tile module sits in,
 * the router blocks of those modules. Fetched once and cached at module scope, like useRegmap.
 *
 * `build` is null until the first answer arrives; `error` holds the message if it never does (a board
 * service too old to know builds, or none running). Anything that lays itself out from the manifest (the
 * router picture) must only be created once `build` is set - App.vue holds the tab panels back until then.
 */
import { computed, ref } from "vue";
import { api } from "../api";

const build = ref(null);
const error = ref(null);
let fetchPromise = null;

function load() {
  if (build.value || fetchPromise) return fetchPromise;
  fetchPromise = api
    .get("/api/build")
    .then((data) => {
      build.value = data;
      error.value = null;
    })
    .catch((err) => {
      error.value = err;
      fetchPromise = null; // a later call may retry
    });
  return fetchPromise;
}

export function useBuild() {
  load();
  return {
    build,
    error,
    manifest: computed(() => build.value?.manifest ?? null),
    moduleEntry: (name) => build.value?.manifest?.modules?.find((m) => m.name === name) ?? null,
    retry: load,
  };
}

/** Caption of a router source that belongs to a tile module ("Linearizer x"), from the manifest. */
export function manifestSourceCaption(name) {
  for (const block of build.value?.manifest?.router?.blocks ?? []) {
    const out = block.outputs?.find((p) => p.port === name);
    if (out) return out.caption ?? `${block.title} ${out.label}`;
  }
  return null;
}
