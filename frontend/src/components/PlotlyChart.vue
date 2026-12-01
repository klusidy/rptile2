<!--
  Thin Plotly wrapper - Plotly owns its own DOM subtree entirely (newPlot/
  react/purge), which doesn't mix with Vue's own vdom diffing, so this
  isolates that imperative lifecycle behind a normal `data`/`layout` props
  interface for AsgTab.vue/AsgWaveformManager.vue to use like any other
  component. Plotly.react (not newPlot) on every data/layout change - it
  diffs against the existing plot instead of tearing down and rebuilding,
  which is both cheaper and avoids a visible flash on every register poll.
-->
<template>
  <div ref="el" class="plotly-chart"></div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import Plotly from "plotly.js-dist-min";

const props = defineProps({
  data: { type: Array, required: true },
  layout: { type: Object, default: () => ({}) },
});

const el = ref(null);
let resizeObserver = null;

// Dark-theme defaults matching the app's own palette (main.js sets Quasar's
// `dark: true` globally) - merged under whatever the caller passes in
// `layout`, so a caller only needs to override what's actually different
// (axis titles/ranges) rather than repeating the theming every time.
const BASE_LAYOUT = {
  paper_bgcolor: "transparent",
  plot_bgcolor: "transparent",
  font: { color: "#cfcfcf" },
  margin: { l: 50, r: 20, t: 20, b: 40 },
  xaxis: { gridcolor: "#3a3444", zerolinecolor: "#4a4356" },
  yaxis: { gridcolor: "#3a3444", zerolinecolor: "#4a4356" },
  legend: { orientation: "h" },
  // Constant across react() calls (unless a caller's own `layout` prop sets
  // its own uirevision) so a data-only update - a new live-preview frame,
  // a register poll - keeps whatever zoom/pan the user has already done.
  // Without this, Plotly.react resets the axis ranges to autorange on
  // every call, which makes zoom/pan unusable on anything that updates
  // repeatedly (see ScopeTab.vue's live preview).
  uirevision: "static",
};

function mergedLayout() {
  return {
    ...BASE_LAYOUT,
    ...props.layout,
    xaxis: { ...BASE_LAYOUT.xaxis, ...props.layout.xaxis },
    yaxis: { ...BASE_LAYOUT.yaxis, ...props.layout.yaxis },
  };
}

// Modebar on (zoom/pan/autoscale/reset-axes/download) + scroll-wheel zoom -
// the "default Plotly controls" the user asked for. Combined with
// uirevision above: zoom/pan survives repeated data updates instead of
// resetting on every new frame.
const CONFIG = { displayModeBar: true, scrollZoom: true, responsive: true };

onMounted(() => {
  Plotly.newPlot(el.value, props.data, mergedLayout(), CONFIG);
  resizeObserver = new ResizeObserver(() => {
    // ResizeObserver.disconnect() (onBeforeUnmount below) stops *future*
    // notifications, but a callback already queued when a fast tab-switch
    // resizes/hides this element can still fire once after Plotly.purge()
    // has already run - confirmed the hard way (console: "Resize must be
    // passed a displayed plot div element."). isConnected guards that.
    if (el.value?.isConnected) Plotly.Plots.resize(el.value);
  });
  resizeObserver.observe(el.value);
});

watch(
  () => [props.data, props.layout],
  () => {
    if (el.value) Plotly.react(el.value, props.data, mergedLayout(), CONFIG);
  },
  { deep: true },
);

onBeforeUnmount(() => {
  resizeObserver?.disconnect();
  if (el.value) Plotly.purge(el.value);
});
</script>

<style scoped>
.plotly-chart {
  width: 100%;
  height: 100%;
}
</style>
