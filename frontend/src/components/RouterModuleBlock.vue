<!--
  One "superblock" in the router's Vue Flow graph (RouterTab.vue) - a
  single module (ASG, IO Input, IO Output, one Filter channel, Scope)
  drawn as one rectangle with its large title centered and each of its
  ports as a small labeled handle along the left (targets/inputs) or
  right (sources/outputs) edge - not one node per signal, so it reads as
  "this is one module with several in/outs" rather than a flat list of
  independent boxes.

  `data.ports`: [{id, label, kind: 'source'|'target', side: 'left'|'right'|
  'top'|'bottom', unrouted?, available?}]. `id` must be globally unique
  across the whole graph (it doubles as the router_source enum name for a
  source port, or the destination register name for a target port - see
  RouterTab.vue's TOPOLOGY) and is what RouterTab.vue's onConnect/edges
  read back as sourceHandle/targetHandle. `unrouted` (target ports only,
  computed by RouterTab.vue from live routing state, not part of
  TOPOLOGY) drives the "nothing routed here yet" pulse - see
  RouterTab.vue's `.handle-unrouted` style. `available` (computed by
  RouterTab.vue against the live regmap schema, not part of TOPOLOGY
  either) is false for a port TOPOLOGY describes that doesn't correspond
  to a real register/enum option in the *currently loaded* bitstream (a
  DPX tile that isn't plugged in, a channel count this build doesn't
  have) - drawn dimmed and non-connectable rather than looking real and
  silently failing to route.

  `data.width`/`data.height` (optional, from TOPOLOGY - see RouterTab.vue):
  per-block size override. Height still has a floor of blockHeight (grows
  automatically with left/right port count so those two sides never get
  cramped) - an explicit data.height only raises that floor, never shrinks
  below it. No equivalent auto-floor for top/bottom port count - width is
  set explicitly per block anyway once you're placing ports on all 4 sides.

  Handles are positioned absolutely by Vue Flow itself (its own default
  CSS) - left/right ports are stacked via a `top:` offset per row, top/
  bottom ports via a `left:` offset per column, computed the same way
  (evenly spaced along whichever axis that side runs on) so several
  handles never land on top of each other, which is Vue Flow's default
  for a single unlabeled handle.
-->
<template>
  <div ref="rootEl" class="module-block" :style="blockStyle">
    <div class="module-title">{{ data.title }}</div>

    <template v-for="port in data.ports" :key="port.id">
      <Handle
        :id="port.id"
        :type="port.kind"
        :position="POSITION[port.side]"
        :connectable="port.available !== false"
        :class="{
          'handle-unrouted': port.kind === 'target' && port.unrouted && port.available !== false,
          'handle-unavailable': port.available === false,
        }"
        :style="{ [OFFSET_AXIS[port.side]]: offsetPercent(port.t) }"
        @contextmenu.prevent="onPortContextMenu(port)"
        @mousedown.capture="onPortMouseDown($event, port)"
      />
      <div
        v-if="port.label"
        class="port-label"
        :class="[`port-label--${port.side}`, { 'port-label-unavailable': port.available === false }]"
        :style="{ [OFFSET_AXIS[port.side]]: offsetPercent(port.t) }"
      >{{ port.label }}</div>
    </template>
  </div>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, ref } from "vue";
import { Handle, Position } from "@vue-flow/core";

const props = defineProps({
  id: { type: String, required: true },
  data: { type: Object, required: true },
});

// right-click on an input port removes the line that ends there (RouterTab.vue provides this)
const disconnect = inject("routerDisconnect", null);
function onPortContextMenu(port) {
  if (port.kind === "target" && disconnect) disconnect(port.id);
}

// Ctrl+drag on a port moves it around the block's outline - to any side, any position along it
// (RouterTab.vue owns the placement and saves it). The Ctrl check runs in the capture phase on the handle
// itself and stops the event there, so Vue Flow neither starts drawing a connection nor drags the block.
const placement = inject("routerPortPlacement", null);
const rootEl = ref(null);
const PORT_SNAP_PX = 6;      // positions along a side snap to this grid
const PORT_MARGIN_PX = 14;   // keep ports off the corners
const PORT_MIN_GAP_PX = 18;  // two ports on one side never closer than this
let dragPort = null;

function nearestOutline(px, py, w, h) {
  let side;
  if (px < 0 || px > w || py < 0 || py > h) {
    const overX = px < 0 ? -px : px > w ? px - w : 0;
    const overY = py < 0 ? -py : py > h ? py - h : 0;
    side = overX >= overY ? (px < 0 ? "left" : "right") : py < 0 ? "top" : "bottom";
  } else {
    const d = { left: px, right: w - px, top: py, bottom: h - py };
    side = Object.keys(d).reduce((a, b) => (d[b] < d[a] ? b : a));
  }
  const alongX = side === "top" || side === "bottom";
  const len = alongX ? w : h;
  return { side, len, pos: Math.min(len, Math.max(0, alongX ? px : py)) };
}

function onPortMouseMove(e) {
  if (!dragPort || !rootEl.value || !placement) return;
  const r = rootEl.value.getBoundingClientRect();
  const { side, len, pos } = nearestOutline(e.clientX - r.left, e.clientY - r.top, r.width, r.height);
  const lo = PORT_MARGIN_PX;
  const hi = len - PORT_MARGIN_PX;
  const others = props.data.ports.filter((p) => p.id !== dragPort.id && p.side === side).map((p) => p.t * len);
  const snapped = Math.round(pos / PORT_SNAP_PX) * PORT_SNAP_PX;
  // nearest free spot: the snapped position, else step outwards on either side of it
  for (let k = 0; k * PORT_SNAP_PX <= len; k++) {
    for (const c of k === 0 ? [snapped] : [snapped + k * PORT_SNAP_PX, snapped - k * PORT_SNAP_PX]) {
      if (c < lo || c > hi) continue;
      if (others.every((o) => Math.abs(o - c) >= PORT_MIN_GAP_PX)) {
        placement.set(dragPort.id, side, c / len);
        return;
      }
    }
  }
}

function stopPortDrag() {
  window.removeEventListener("mousemove", onPortMouseMove);
  window.removeEventListener("mouseup", stopPortDrag);
  if (dragPort && placement) placement.commit();
  dragPort = null;
}

function onPortMouseDown(e, port) {
  if (!e.ctrlKey || !placement || e.button !== 0) return;
  e.stopImmediatePropagation();
  e.preventDefault();
  dragPort = port;
  window.addEventListener("mousemove", onPortMouseMove);
  window.addEventListener("mouseup", stopPortDrag);
}
onBeforeUnmount(stopPortDrag);

const POSITION = { left: Position.Left, right: Position.Right, top: Position.Top, bottom: Position.Bottom };
// left/right ports are stacked vertically (offset = top %); top/bottom
// ports are stacked horizontally (offset = left %) - each side's own axis.
const OFFSET_AXIS = { left: "top", right: "top", top: "left", bottom: "left" };

// Size and text size are decided by RouterTab.vue (the scene scale, clamped) and arrive in pixels.
// With ports on the left or right the title keeps clear of their labels ("in", "out", handle included)
const hasSidePorts = computed(() => props.data.ports.some((p) => p.side === "left" || p.side === "right"));
const blockStyle = computed(() => ({
  width: props.data.pxWidth + "px",
  height: props.data.pxHeight + "px",
  fontSize: (props.data.fontPx ?? 14) + "px",
  "--title-width": props.data.titleLeft != null ? "auto" : hasSidePorts.value ? `calc(100% - 2 * (var(--handle-size, 12px) + 1.6em))` : "76%",
  "--title-left": props.data.titleLeft != null ? `${props.data.titleLeft}%` : "50%",
}));

function offsetPercent(t) {
  return `${t * 100}%`;
}
</script>

<style scoped>
.module-block {
  position: relative;
  background: #2a2530;
  border: 1px solid #4a4356;
  border-radius: 6px;
  color: #fff;
}
.module-title {
  position: absolute;
  top: 50%;
  left: var(--title-left, 50%);
  transform: translate(-50%, -50%);
  font-weight: 700;
  font-size: 0.95em;
  text-align: center;
  white-space: pre-line;   /* "\n" in a title = line break */
  width: var(--title-width, 76%);
  pointer-events: none;
}
.port-label {
  position: absolute;
  font-size: 0.72em;
  color: #cfcfcf;
  white-space: nowrap;
  pointer-events: none;
}
.port-label--left {
  left: calc(var(--handle-size, 12px) + 2px);
  transform: translateY(-50%);
}
.port-label--right {
  right: calc(var(--handle-size, 12px) + 2px);
  transform: translateY(-50%);
}
.port-label--top {
  top: calc(var(--handle-size, 12px) + 2px);
  transform: translateX(-50%);
}
.port-label--bottom {
  bottom: calc(var(--handle-size, 12px) + 2px);
  transform: translateX(-50%);
}
.port-label-unavailable {
  opacity: 0.35;
  font-style: italic;
}
/* Handle is a direct child in this component's own template, so its root
   element gets this component's scope attribute too (Vue's scoped-CSS
   rule for child-component roots) - no :deep() needed here, unlike
   RouterTab.vue which reaches Handle through VueFlow's node-block slot. */
.handle-unavailable {
  opacity: 0.3;
  cursor: not-allowed;
}
</style>
