<!--
  x-y scatter of one sample pair: one semi-transparent dot per sample, so the density of an orbit shows
  where the signal spends its time. Shared by the Scope tab (live frames) and the Linearizer tab (health
  check snapshots). `xs`/`ys` are already fractions of full scale. Equal axis scaling by default (a circle
  must look like a circle), either auto-ranged or locked to the +-1.0 full-scale square.

  Optional looks, off unless asked for:
    - `xColor` / `yColor`: colour the x axis (the horizontal line through the origin, its ticks and title)
      and the y axis (the vertical one) - used to tie a plot to the trace colours of its two channels.
    - `symmetric`: auto scale with the origin dead centre, one limit +-(largest |value| of both signals)
      on all four sides.
    - `latch`: with `symmetric`, take that limit from the first frame only and keep it (no jitter from frame
      to frame, and the user's zoom/pan survives new data). It is taken again when `resetKey` changes or the
      fixed/auto mode is switched.
    - `equalAxes` (default on): same scale in x and y (pixels per unit), so a sine/cosine pair of equal
      amplitude is a circle; the range grows along the longer side of the plot box to get there. Off: both axes
      keep the same +-limit and fill the box, so a circle becomes an ellipse in a wide box.
-->
<template>
  <PlotlyChart :data="data" :layout="layout" />
</template>

<script setup>
import { computed, ref, watch } from "vue";
import PlotlyChart from "./PlotlyChart.vue";

const props = defineProps({
  xs: { type: Array, default: () => [] },
  ys: { type: Array, default: () => [] },
  color: { type: String, default: "#42a5f5" },   // dot colour
  xTitle: { type: String, default: "" },
  yTitle: { type: String, default: "" },
  xColor: { type: String, default: "" },
  yColor: { type: String, default: "" },
  fixed: { type: Boolean, default: false },      // lock both axes to +-1.0
  symmetric: { type: Boolean, default: false },  // auto scale about the origin, same limit everywhere
  equalAxes: { type: Boolean, default: true },
  latch: { type: Boolean, default: false },      // symmetric limit from the first frame only
  resetKey: { type: [Number, String], default: 0 }, // change it to take the limit / view again
});

const data = computed(() => {
  const n = Math.min(props.xs.length, props.ys.length);
  if (!n) return [];
  return [{
    x: props.xs,
    y: props.ys,
    type: "scattergl",
    mode: "markers",
    marker: { size: 3, color: props.color, opacity: 0.25 },
    showlegend: false,
  }];
});

// +-limit for the symmetric auto scale: largest magnitude over both signals, 5 % margin
function currentLimit() {
  let m = 0;
  for (const arr of [props.xs, props.ys]) {
    for (let i = 0; i < arr.length; i++) {
      const a = Math.abs(arr[i]);
      if (a > m) m = a;
    }
  }
  return m > 0 ? m * 1.05 : null;
}
const latched = ref(null);
watch(() => [props.xs, props.ys], () => {
  if (props.latch && latched.value === null) latched.value = currentLimit();
}, { immediate: true });
watch(() => [props.resetKey, props.fixed, props.symmetric, props.latch], () => {
  latched.value = props.latch ? currentLimit() : null;
});
const symmetricLimit = computed(() => (props.latch ? latched.value : currentLimit()) ?? 1);

function axisStyle(color, zeroColor) {
  if (!color) return {};
  return {
    tickfont: { color },
    linecolor: color, showline: true, linewidth: 1,
    zeroline: true, zerolinecolor: zeroColor, zerolinewidth: 2,
  };
}

const layout = computed(() => {
  let range;
  if (props.fixed) range = [-1, 1];
  else if (props.symmetric) range = [-symmetricLimit.value, symmetricLimit.value];
  const fixedRange = range !== undefined;
  return {
    xaxis: {
      title: { text: props.xTitle, ...(props.xColor ? { font: { color: props.xColor } } : {}) },
      range, autorange: !fixedRange,
      // the vertical zero line is the y axis, so it carries the y colour (and the other way round)
      ...axisStyle(props.xColor, props.yColor),
    },
    yaxis: {
      title: { text: props.yTitle, ...(props.yColor ? { font: { color: props.yColor } } : {}) },
      range, autorange: !fixedRange,
      ...(props.equalAxes ? { scaleanchor: "x", scaleratio: 1 } : {}),
      ...axisStyle(props.yColor, props.xColor),
    },
    uirevision: `${props.fixed ? "fixed" : props.symmetric ? "symmetric" : "auto"}-${props.equalAxes}-${props.resetKey}`,
  };
});
</script>
