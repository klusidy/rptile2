/**
 * A ref whose value is kept on the board (board-service /api/ui-settings/{key}, stored with the other
 * persisted state): it starts at `defaultValue`, takes the saved value as soon as that arrives and saves
 * every change (debounced). Survives reloading the page, another browser and a reboot of the board.
 * For GUI settings that are not hardware registers - a hardware register already has `persist` in its regmap.
 * Values must be JSON; an empty or non-finite number is not saved.
 */
import { ref, watch } from "vue";
import { api } from "../api";

export function useBoardSetting(key, defaultValue) {
  const value = ref(defaultValue);
  let loaded = false;
  let timer = null;

  api.get(`/api/ui-settings/${encodeURIComponent(key)}`)
    .then((r) => {
      if (r.value !== null && r.value !== undefined) value.value = r.value;
    })
    .catch(() => {})
    .finally(() => {
      loaded = true;
    });

  watch(value, (v) => {
    if (!loaded) return;
    if (typeof v === "number" && !Number.isFinite(v)) return;
    if (v === "") return;
    clearTimeout(timer);
    timer = setTimeout(() => {
      api.put(`/api/ui-settings/${encodeURIComponent(key)}`, { value: v }).catch(() => {});
    }, 500);
  });

  return value;
}
