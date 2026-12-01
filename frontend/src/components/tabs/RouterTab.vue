<!--
  "Level 4" for the router module - a Vue Flow graph, since the router's
  own architecture (Plan.md decision #9 / regmap/router.toml) already *is*
  a source-select graph: every "sel_*" register is a `type = "select"`
  over the shared `router_source` enum, i.e. "pick at most one source" per
  destination - which is exactly what one incoming edge on a node's port
  means. No new backend endpoints - purely a nicer frontend consumer of
  the same generic typed register endpoints RawRegisterTable.vue already
  uses (GET/PUT /api/reg/router/...?raw=false).

  Nodes are grouped by physical module (RouterModuleBlock.vue), not one
  node per signal. Only the two physical-I/O blocks (IO Input/IO Output -
  the actual ADC/DAC connectors) are pinned in place; ASG, Scope, and each
  Filter channel are draggable so they can be arranged freely around them.

  Unlike RawRegisterTable's earlier flat one-node-per-signal draft, the
  TOPOLOGY below (which ports belong to which physical module) is genuine
  domain knowledge that isn't expressed in the flat regmap schema (the
  schema only knows individual registers/enum options, not "these are the
  same module") - so it's hand-maintained here. TOPOLOGY is allowed to
  describe more ports than the *current* bitstream actually has (e.g. a
  DPX tile that isn't loaded, a channel count this build doesn't support)
  - isPortAvailable/availableDestNames/availableSourceNames below check
  each port against the live regmap schema and draw/treat anything not
  currently real as unavailable, rather than assuming TOPOLOGY and the
  schema always match.

  Canvas is static (no zoom/pan, no minimap/controls) - "one large fixed
  rectangle" per the user's own sketch, not a pannable diagram.
-->
<template>
  <div class="router-flow-wrap">
    <div class="preset-bar">
      <div
        v-for="(preset, i) in presetStore.presets" :key="i" class="preset-chip"
        :class="{ 'preset-chip--active': presetStore.active === i }" :style="{ '--pc': PRESET_COLORS[i] }"
      >
        <q-btn dense no-caps flat class="preset-main" :label="preset.name" @click="selectPreset(i)" @dblclick="openRename(i)">
          <span v-if="presetStore.active === i && presetDiffers" class="preset-dot">&#9679;</span>
          <q-tooltip max-width="320px">
            <template v-if="presetStore.active === i && presetDiffers">
              The router no longer matches this preset (changed elsewhere, e.g. in the register table). Click to
              apply the preset again.
            </template>
            <template v-else>
              Click: switch the router to this preset (routing and block layout). Double-click: rename. While a
              preset is active, every change you make in the graph is saved into it.
            </template>
          </q-tooltip>
        </q-btn>
        <q-btn dense flat round size="xs" icon="arrow_drop_down" class="preset-menu-btn">
          <q-menu>
            <q-list dense style="min-width: 250px">
              <q-item clickable v-close-popup @click="openRename(i)">
                <q-item-section>Rename...</q-item-section>
              </q-item>
              <q-item clickable v-close-popup @click="saveCurrentInto(i)">
                <q-item-section>Save the current routing and layout here</q-item-section>
              </q-item>
              <q-item clickable>
                <q-item-section>Start from a template</q-item-section>
                <q-item-section side><q-icon name="keyboard_arrow_right" /></q-item-section>
                <q-menu anchor="top end" self="top start">
                  <q-list dense style="min-width: 190px">
                    <q-item v-for="tpl in TEMPLATES" :key="tpl.name" clickable v-close-popup @click="applyTemplate(i, tpl)">
                      <q-item-section>
                        {{ tpl.name }}
                        <q-item-label caption>{{ tpl.note }}</q-item-label>
                      </q-item-section>
                    </q-item>
                  </q-list>
                </q-menu>
              </q-item>
              <q-item clickable v-close-popup @click="askRestoreDefault(i)">
                <q-item-section>Restore this slot's default...</q-item-section>
              </q-item>
              <q-separator />
              <q-item clickable v-close-popup @click="askClearPreset(i)">
                <q-item-section class="text-negative">Empty this preset...</q-item-section>
              </q-item>
            </q-list>
          </q-menu>
        </q-btn>
      </div>
      <span v-if="presetStore.active === null" class="text-caption text-grey q-ml-sm">
        No preset active: what you change is not saved in a preset.
      </span>
    </div>

    <div ref="canvasEl" class="router-flow-canvas" :class="{ 'ctrl-down': ctrlDown }" :style="canvasStyle">
      <VueFlow
        v-if="moduleExists && !error"
        :nodes="nodes"
        :edges="edges"
        :zoom-on-scroll="false"
        :zoom-on-pinch="false"
        :zoom-on-double-click="false"
        :pan-on-drag="false"
        :pan-on-scroll="false"
        :auto-pan-on-node-drag="false"
        :auto-pan-on-connect="false"
        :nodes-connectable="true"
        :default-viewport="{ x: 0, y: 0, zoom: 1 }"
        class="router-flow"
        @connect="onConnect"
        @edges-change="onEdgesChange"
        @edge-context-menu="onEdgeContextMenu"
        @node-drag-stop="onNodeDragStop"
      >
        <template #node-block="props">
          <RouterModuleBlock v-bind="props" />
        </template>
      </VueFlow>

      <div class="router-toolbar">
        <q-btn dense flat no-caps size="sm" icon="auto_fix_high" label="Tidy ports" @click="tidyPorts">
          <q-tooltip>
            Put every connected port on the side of its block that faces the block at the other end of the line,
            ordered so the lines cross as little as possible. Unconnected ports stay where they are. Adjust by hand
            afterwards with Ctrl+drag.
          </q-tooltip>
        </q-btn>
        <q-btn dense flat no-caps size="sm" icon="restart_alt" label="Reset ports" @click="resetPorts">
          <q-tooltip>Put all ports back on their default sides.</q-tooltip>
        </q-btn>
        <q-btn dense flat no-caps size="sm" icon="delete_sweep" label="Reset all" @click="askResetAll">
          <q-tooltip>
            Remove every connection, put all ports on their default sides and move all blocks to their default
            places. In an active preset this empties that preset.
          </q-tooltip>
        </q-btn>
        <q-btn dense flat round icon="refresh" size="sm" :loading="refreshing" @click="refresh" />
      </div>

      <div v-if="undoInfo" class="router-undo">
        Removed {{ undoInfo.text }}
        <q-btn dense flat no-caps size="sm" color="primary" label="Undo" class="q-ml-sm" @click="undoRemove" />
      </div>

      <q-banner v-if="error" dense class="bg-warning text-black router-banner">
        {{ error.message }}
      </q-banner>
      <q-banner v-else-if="!moduleExists" dense class="bg-info text-black router-banner">
        No 'router' module in the currently-loaded bitstream yet.
      </q-banner>
    </div>

    <div v-if="writeError" class="text-negative text-caption q-mt-sm">{{ writeError.message }}</div>
    <div class="text-caption text-grey q-mt-xs">
      Connect by dragging from an output (gold) to an input (blue). Remove a line: right-click it (or the input it
      ends on), or click it and press Backspace. Move a port around its block (to any side): hold Ctrl and drag it.
      The coloured buttons above are presets: each remembers a routing and where the blocks and ports are.
    </div>

    <q-dialog v-model="renameDialog.open">
      <q-card style="min-width: 320px">
        <q-card-section class="text-subtitle1">Rename preset</q-card-section>
        <q-card-section class="q-pt-none">
          <q-input v-model="renameDialog.text" dense outlined autofocus maxlength="24" @keyup.enter="confirmRename" />
        </q-card-section>
        <q-card-actions align="right">
          <q-btn flat no-caps label="Cancel" @click="renameDialog.open = false" />
          <q-btn flat no-caps color="primary" label="Rename" @click="confirmRename" />
        </q-card-actions>
      </q-card>
    </q-dialog>

    <q-dialog v-model="confirmDialog.open">
      <q-card style="min-width: 340px; max-width: 480px">
        <q-card-section class="text-subtitle1">{{ confirmDialog.title }}</q-card-section>
        <q-card-section class="q-pt-none">{{ confirmDialog.text }}</q-card-section>
        <q-card-actions align="right">
          <q-btn flat no-caps label="Cancel" @click="confirmDialog.open = false" />
          <q-btn flat no-caps color="negative" :label="confirmDialog.button" @click="runConfirm" />
        </q-card-actions>
      </q-card>
    </q-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, onActivated, onBeforeUnmount, onMounted, provide, reactive, ref, watch } from "vue";
import { VueFlow, useVueFlow } from "@vue-flow/core";
import "@vue-flow/core/dist/style.css";
import "@vue-flow/core/dist/theme-default.css";
import { useRegmap } from "../../composables/useRegmap";
import { useRegisterSync } from "../../composables/useRegisterSync";
import { useBuild } from "../../composables/useBuild";
import { api } from "../../api";
import RouterModuleBlock from "../RouterModuleBlock.vue";
import defaultPresetsFile from "../../routerDefaultPresets.json";

// Fixed layout - see the file header comment for why this is hand-
// maintained rather than derived from the schema. Port ids double as
// router_source enum names (source ports) / destination register names
// (target ports) - see RouterModuleBlock.vue's own header comment.
const COMMON_TOPOLOGY = [
  { id: "asg", title: "ASG", x: 640, y: 70, fixed: false, width: 270, height:90,
    ports: [
      { id: "asg_a", label: "A", kind: "source", side: "bottom" },
      { id: "asg_b", label: "B", kind: "source", side: "bottom" },
    ] },
  // The IN/OUT boxes sit on the board's connectors; titleLeft (percent of the width) is where the title is
  // centred - left of the middle, so it stays clear of the port handles and labels on the right edge.
  // OUT1/OUT2 have two input ports: the DAC's main stream and the aux operand of the DAC mixer (io.dac_mode_*:
  // add / sub / multiply with the main stream, or a constant).
  { id: "io_in_a", title: "IN1", x: 84, y: 100, fixed: true, width: 84, height: 66, titleLeft: 38,
    ports: [
      { id: "io_adc_a", label: "", kind: "source", side: "right" },
    ] },
  { id: "io_in_b", title: "IN2", x: 62, y: 215, fixed: true, width: 84, height: 66, titleLeft: 38,
    ports: [
      { id: "io_adc_b", label: "", kind: "source", side: "right" },
    ] },
  { id: "io_out_a", title: "OUT1", x: 62, y: 325, fixed: true, width: 96, height: 90, titleLeft: 36,
    ports: [
      { id: "sel_io_dac_a", label: "main", kind: "target", side: "right" },
      { id: "sel_io_dac_a_aux", label: "aux", kind: "target", side: "right" },
    ] },
  { id: "io_out_b", title: "OUT2", x: 84, y: 440, fixed: true, width: 96, height: 90, titleLeft: 36,
    ports: [
      { id: "sel_io_dac_b", label: "main", kind: "target", side: "right" },
      { id: "sel_io_dac_b_aux", label: "aux", kind: "target", side: "right" },
    ] },


  { id: "scope", title: "Scope", x: 640, y: 445, fixed: false, width:270, height:90,
    ports: [
      { id: "sel_scope_ch0", label: "Ch 0", kind: "target", side: "top" },
      { id: "sel_scope_ch1", label: "Ch 1", kind: "target", side: "top" },
      { id: "sel_scope_ch2", label: "Ch 2", kind: "target", side: "top" },
      { id: "sel_scope_ch3", label: "Ch 3", kind: "target", side: "top" },
    ] },
  { id: "filt0", title: "Filter #0\n(biquad)", x: 230, y: 60, fixed: false, width: 190, height: 76,
    ports: [
      { id: "sel_filt_in0", label: "in", kind: "target", side: "left" },
      { id: "filt_out0", label: "out", kind: "source", side: "right" },
    ] },
  { id: "filt1", title: "Filter #1\n(biquad)", x: 440, y: 60, fixed: false, width: 190, height: 76,
    ports: [
      { id: "sel_filt_in1", label: "in", kind: "target", side: "left" },
      { id: "filt_out1", label: "out", kind: "source", side: "right" },
    ] },
  { id: "filt2", title: "Filter #2\n(ring buffer)", x: 230, y: 390, fixed: false, width: 190, height: 76,
    ports: [
      { id: "sel_filt_in2", label: "in", kind: "target", side: "left" },
      { id: "filt_out2", label: "out", kind: "source", side: "right" },
    ] },
  { id: "filt3", title: "Filter #3\n(ring buffer)", x: 440, y: 390, fixed: false, width: 190, height: 76,
    ports: [
      { id: "sel_filt_in3", label: "in", kind: "target", side: "left" },
      { id: "filt_out3", label: "out", kind: "source", side: "right" },
    ] },
];

// The tile modules (linearizer, damper, ...) are described by the build's manifest
// (router.blocks): one block per module, placed at the position of its tile, inputs (destination registers)
// on top and outputs (router sources) at the bottom. Port ids are the router's own register / enum names.
// This runs once, when the tab is created: App.vue creates the tabs only after the build was read, and a
// different build means a restarted board service, hence a reloaded page.
const REGION_GEOMETRY = {
  small: { x: 220, y: 245, width: 270, height: 100 },
  large: { x: 550, y: 245, width: 300, height: 100 },
};
const { build } = useBuild();
const BUILD_ID = build.value?.id ?? "unknown";

function userRegionBlocks(manifest) {
  return (manifest?.router?.blocks ?? []).map((b) => ({
    id: b.id,
    title: b.title,
    fixed: false,
    ...(REGION_GEOMETRY[b.region] ?? REGION_GEOMETRY.small),
    ports: [
      ...(b.inputs ?? []).map((p) => ({ id: p.port, label: p.label, kind: "target", side: "top" })),
      ...(b.outputs ?? []).map((p) => ({ id: p.port, label: p.label, kind: "source", side: "bottom" })),
    ],
  }));
}
const TOPOLOGY = [...COMMON_TOPOLOGY, ...userRegionBlocks(build.value?.manifest)];

// destination register name -> {node, port} (port id == register name, so
// this is really just "which node owns this register") and source enum
// name -> {node, port} (port id == enum name) - built once from TOPOLOGY
// rather than duplicating the wiring a second time.
const DEST_PORT = {};
const SOURCE_PORT = {};
for (const block of TOPOLOGY) {
  for (const port of block.ports) {
    (port.kind === "target" ? DEST_PORT : SOURCE_PORT)[port.id] = block.id;
  }
}
const destinationNames = Object.keys(DEST_PORT);

// "ASG A", "Scope Ch 0", "IN1" - for the undo notice
const PORT_TEXT = {};
for (const block of TOPOLOGY) {
  for (const port of block.ports) PORT_TEXT[port.id] = port.label ? `${block.title} ${port.label}` : block.title;
}

// Dragged block positions, persisted per-browser (see file header) -
// keyed by TOPOLOGY block id, {x, y}. A rare multi-PC setup just gets its
// own independent layout rather than fighting over a shared one, which is
// an acceptable trade for not needing a server-side file/endpoint at all.
//
// Scene geometry. All positions live in a 1000 x 600 "design" space, the same space the board picture is
// drawn in (the canvas keeps the picture's 10:6 proportions), and a block is placed by its CENTRE there:
// the canvas is as wide as the window allows (SCENE_MIN_W..SCENE_MAX_W) and every position is multiplied by
// s = width / 1000, so the picture, the IN/OUT boxes on its connectors and the spacing between blocks all
// grow together, while the blocks themselves scale only between BLOCK_MIN and BLOCK_MAX - the window size
// changes the space between blocks, not (much) how large they are.
const DESIGN_W = 1000;
const DESIGN_H = 600;
const SCENE_MIN_W = 900;
const SCENE_MAX_W = 1700;
const BLOCK_SCALE_BASE = 0.75;     // blocks are drawn at 75 % of the TOPOLOGY sizes at s = 1
const BLOCK_MIN = 0.6;
const BLOCK_MAX = 0.95;

const canvasEl = ref(null);
const sceneScale = ref(1);
let resizeObserver = null;
onMounted(() => {
  resizeObserver = new ResizeObserver(() => {
    if (canvasEl.value) sceneScale.value = canvasEl.value.clientWidth / DESIGN_W;
  });
  resizeObserver.observe(canvasEl.value);
});
onBeforeUnmount(() => resizeObserver?.disconnect());

const blockScale = computed(() => Math.min(BLOCK_MAX, Math.max(BLOCK_MIN, BLOCK_SCALE_BASE * sceneScale.value)));
// text and handles follow the block scale (14 px / 12 px at the default size)
const fontPx = computed(() => Math.max(11, Math.min(16, (14 * blockScale.value) / BLOCK_SCALE_BASE)));
const handlePx = computed(() => Math.max(9, Math.min(14, (11 * blockScale.value) / BLOCK_SCALE_BASE)));
// a line under the mouse (or selected) is drawn in a lighter shade of its own colour
function lighten(hex, amount) {
  const n = parseInt(hex.slice(1), 16);
  const mix = (c) => Math.round(c + (255 - c) * amount);
  return `rgb(${mix(n >> 16)}, ${mix((n >> 8) & 255)}, ${mix(n & 255)})`;
}
const canvasStyle = computed(() => ({
  "--handle-size": `${handlePx.value}px`,
  "--edge-hover": lighten(activeColor.value, 0.6),
}));

// Dragged block centres in design space, persisted per-browser (a rare multi-PC setup just gets its own
// independent layout). v1 stored top-left corners in the old fixed canvas; converted once.
// Per build (the blocks differ); a build that has none yet starts from what the browser stored before builds
// existed (the unscoped key) - ports and blocks it does not know are simply ignored.
const scoped = (key) => `${key}.${BUILD_ID}`;
// The tile ports used to be named after the modules in them (sel_lin_in0, damp_out0, ...); stored presets,
// layouts and port placements from then are renamed when this build has the tile names (one way only: names
// that are already new are not touched).
const LEGACY_PORT_NAMES = [["sel_lin_in", "sel_small_in"], ["lin_out", "small_out"], ["sel_damp_in", "sel_large_in"], ["damp_out", "large_out"],
  ["sel_big_in", "sel_large_in"], ["big_out", "large_out"]];   // the last two: the short-lived "big" names
const modernise = (text) => (TOPOLOGY.some((b) => b.ports.some((p) => p.id === "sel_small_in0"))
  ? LEGACY_PORT_NAMES.reduce((t, [a, b]) => t.split(a).join(b), text)
  : text);
const readScoped = (key) => localStorage.getItem(scoped(key)) ?? (BUILD_ID === "cold_damping" ? localStorage.getItem(key) : null);
const LAYOUT_STORAGE_KEY = scoped("rptile2.router.layout.v2");
const LEGACY_LAYOUT_BASE_KEY = "rptile2.router.layout.v2";
const LEGACY_LAYOUT_STORAGE_KEY = "rptile2.router.layout.v1";

function loadSavedCenters() {
  try {
    const v2 = JSON.parse(readScoped(LEGACY_LAYOUT_BASE_KEY));
    if (v2) return v2;
    const v1 = JSON.parse(localStorage.getItem(LEGACY_LAYOUT_STORAGE_KEY)) ?? {};
    const centers = {};
    for (const block of TOPOLOGY) {
      if (v1[block.id]) {
        centers[block.id] = { x: v1[block.id].x + (block.width ?? 170) / 2, y: v1[block.id].y + designHeight(block) / 2 };
      }
    }
    return centers;
  } catch {
    return {};
  }
}

// a block grows with its left/right port count (RouterModuleBlock.vue's old rule), TOPOLOGY.height is a floor
function designHeight(block) {
  const left = block.ports.filter((p) => p.side === "left").length;
  const right = block.ports.filter((p) => p.side === "right").length;
  return Math.max(Math.max(left, right, 1) * 34 + 26, block.height ?? 0);
}
function defaultCenter(block) {
  return { x: block.x + (block.width ?? 170) / 2, y: block.y + designHeight(block) / 2 };
}
const savedCenters = reactive(loadSavedCenters());

function onNodeDragStop({ node }) {
  const s = sceneScale.value;
  savedCenters[node.id] = {
    x: (node.position.x + node.data.pxWidth / 2) / s,
    y: (node.position.y + node.data.pxHeight / 2) / s,
  };
  persistLayout();
}

const regmap = useRegmap();
const routerModule = computed(() => regmap.modules.value?.router ?? null);
const moduleExists = computed(() => Boolean(routerModule.value));

// TOPOLOGY is hand-maintained (see file header) and can describe ports
// that don't exist in the *current* bitstream yet - a DPX tile that isn't
// loaded, a scope channel count this build doesn't have, etc. Rather than
// hardcode which ones, check each port's id against what /api/modules
// actually reports right now: a target port is real iff its id is a
// register on this module; a source port is real iff its id is an option
// of the router_source enum. (The regmap is fixed for the life of the board
// service: another build means a restarted service and a reloaded page.)
const availableDestNames = computed(
  () => new Set((routerModule.value?.registers ?? []).map((r) => r.name)),
);
const availableSourceNames = computed(
  () => new Set(Object.keys(routerModule.value?.enums?.router_source?.options ?? {})),
);
function isPortAvailable(port) {
  return port.kind === "target" ? availableDestNames.value.has(port.id) : availableSourceNames.value.has(port.id);
}

// destination register name -> current source enum name ("none" if unrouted)
const currentSource = reactive({});

// Reads currentSource[port.id] while building each node, so this computed
// re-derives (and RouterModuleBlock.vue re-renders) whenever routing
// changes, not just when TOPOLOGY itself changes - that's what drives the
// "nothing routed here yet" pulse on unrouted target ports.
// Port placement: every port sits on one side of its block at a position t (0..1, from the top or the left
// along that side). TOPOLOGY gives the default (side, evenly spaced among the ports TOPOLOGY puts on that
// side); Ctrl+drag (RouterModuleBlock.vue), Tidy ports and Reset ports change it. Overrides are saved
// per-browser like the block positions.
const PORTS_BASE_KEY = "rptile2.router.ports.v1";
const PORTS_STORAGE_KEY = scoped(PORTS_BASE_KEY);
const BLOCK_OF_PORT = {};
const DEFAULT_PORT_T = {};
for (const block of TOPOLOGY) {
  const perSide = {};
  for (const port of block.ports) {
    BLOCK_OF_PORT[port.id] = block.id;
    (perSide[port.side] ??= []).push(port);
  }
  for (const list of Object.values(perSide)) {
    list.forEach((port, i) => { DEFAULT_PORT_T[port.id] = (i + 1) / (list.length + 1); });
  }
}
const portPlacement = reactive((() => {
  try {
    const saved = readScoped(PORTS_BASE_KEY);
    return saved ? JSON.parse(modernise(saved)) : {};
  } catch {
    return {};
  }
})());

const persistPorts = () => persistLayout();

// Vue Flow caches where each handle is; after a handle moved it has to measure the node again, or the
// lines keep ending at the old place.
const { updateNodeInternals } = useVueFlow();
function refreshNodes(ids) {
  nextTick(() => updateNodeInternals(ids));
}

provide("routerPortPlacement", {
  set(portId, side, t) {
    portPlacement[portId] = { side, t };
    refreshNodes([BLOCK_OF_PORT[portId]]);
  },
  commit: persistPorts,
});

const ctrlDown = ref(false);
function onKeyChange(e) {
  ctrlDown.value = e.ctrlKey;
}
function onWindowBlur() {
  ctrlDown.value = false;
}
onMounted(() => {
  window.addEventListener("keydown", onKeyChange);
  window.addEventListener("keyup", onKeyChange);
  window.addEventListener("blur", onWindowBlur);
});
onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKeyChange);
  window.removeEventListener("keyup", onKeyChange);
  window.removeEventListener("blur", onWindowBlur);
});

function resetPorts() {
  for (const key of Object.keys(portPlacement)) delete portPlacement[key];
  persistPorts();
  refreshNodes(TOPOLOGY.map((b) => b.id));
}

// One-shot suggestion, not a layout engine: for every movable block, each CONNECTED port goes to the side
// that faces the block(s) at the other end of its lines, and the ports on a side are ordered by the direction
// of those partners (so lines to partners further round the block start at ports further round: no
// crossing). Unconnected ports keep their default side and go after the connected ones.
// `routes`: destination register -> source name; `centerOf(blockId)`: block centre in design space.
function computeTidyPlacement(routes, centerOf) {
  const partners = {};   // port id -> ids of the blocks at the other end of its lines
  for (const [dest, sourceName] of Object.entries(routes)) {
    if (!sourceName || sourceName === "none" || !DEST_PORT[dest] || !SOURCE_PORT[sourceName]) continue;
    (partners[dest] ??= []).push(SOURCE_PORT[sourceName]);
    (partners[sourceName] ??= []).push(DEST_PORT[dest]);
  }
  const result = {};
  for (const block of TOPOLOGY) {
    if (block.fixed) continue;
    const c = centerOf(block.id);
    const hw = (block.width ?? 170) / 2;
    const hh = designHeight(block) / 2;
    const groups = { left: [], right: [], top: [], bottom: [] };
    block.ports.forEach((port, order) => {
      const others = (partners[port.id] ?? []).filter((id) => id !== block.id);
      if (!others.length) {
        groups[port.side].push({ port, key: null, order });
        return;
      }
      const mean = others.map(centerOf).reduce((a, p) => ({ x: a.x + p.x / others.length, y: a.y + p.y / others.length }), { x: 0, y: 0 });
      const vx = mean.x - c.x;
      const vy = mean.y - c.y;
      const side = Math.abs(vx) / hw >= Math.abs(vy) / hh ? (vx < 0 ? "left" : "right") : vy < 0 ? "top" : "bottom";
      // order along the side = the angle of the partner as seen from the block centre, measured so that it
      // increases the way t does on that side (left->right on top and bottom, top->bottom on left and right)
      const norm = (a) => { while (a > Math.PI) a -= 2 * Math.PI; while (a <= -Math.PI) a += 2 * Math.PI; return a; };
      const angle = Math.atan2(vy, vx);   // screen coordinates (y down): right 0, down +pi/2, left pi, up -pi/2
      const key = side === "top" ? norm(angle + Math.PI / 2)
        : side === "right" ? norm(angle)
        : side === "bottom" ? -norm(angle - Math.PI / 2)
        : -norm(angle - Math.PI);
      groups[side].push({ port, key, order });
    });
    for (const [side, list] of Object.entries(groups)) {
      list.sort((a, b) => (a.key === null) - (b.key === null) || (a.key ?? 0) - (b.key ?? 0) || a.order - b.order);
      list.forEach(({ port }, i) => {
        result[port.id] = { side, t: (i + 1) / (list.length + 1) };
      });
    }
  }
  return result;
}

const blockById = (id) => TOPOLOGY.find((b) => b.id === id);
const centerOfBlock = (id) => savedCenters[id] ?? defaultCenter(blockById(id));
const defaultCenterOfBlock = (id) => defaultCenter(blockById(id));

function currentRoutes() {
  const routes = {};
  for (const dest of destinationNames) {
    if (currentSource[dest] && currentSource[dest] !== "none") routes[dest] = currentSource[dest];
  }
  return routes;
}

function tidyPorts() {
  Object.assign(portPlacement, computeTidyPlacement(currentRoutes(), centerOfBlock));
  persistLayout();
  refreshNodes(TOPOLOGY.map((b) => b.id));
}

const nodes = computed(() =>
  TOPOLOGY.map((block) => {
    const b = blockScale.value;
    const s = sceneScale.value;
    const pxWidth = (block.width ?? 170) * b;
    const pxHeight = designHeight(block) * b;
    const center = savedCenters[block.id] ?? defaultCenter(block);
    return {
    id: block.id,
    type: "block",
    position: { x: center.x * s - pxWidth / 2, y: center.y * s - pxHeight / 2 },
    draggable: !block.fixed,
    data: {
      title: block.title,
      titleLeft: block.titleLeft,
      pxWidth,
      pxHeight,
      fontPx: fontPx.value,
      ports: block.ports.map((port) => ({
        ...port,
        side: portPlacement[port.id]?.side ?? port.side,
        t: portPlacement[port.id]?.t ?? DEFAULT_PORT_T[port.id],
        available: isPortAvailable(port),
        unrouted: port.kind === "target" && (!currentSource[port.id] || currentSource[port.id] === "none"),
      })),
    },
    };
  }),
);

const error = ref(null);
const writeError = ref(null);
const refreshing = ref(false);

async function refresh() {
  if (!moduleExists.value) return;
  error.value = null;
  refreshing.value = true;
  try {
    const data = await api.get("/api/reg/router?raw=false");
    for (const name of destinationNames) {
      currentSource[name] = data.registers[name]?.value ?? "none";
    }
  } catch (err) {
    error.value = err;
  } finally {
    refreshing.value = false;
  }
}

const edges = computed(() =>
  destinationNames
    .filter((destRegName) => currentSource[destRegName] && currentSource[destRegName] !== "none")
    .map((destRegName) => {
      const sourceName = currentSource[destRegName];
      return {
        id: `e:${destRegName}`,
        source: SOURCE_PORT[sourceName],
        sourceHandle: sourceName,
        target: DEST_PORT[destRegName],
        targetHandle: destRegName,
        class: "router-edge",
        // Vue Flow's own built-in flow animation (marching dashes along
        // the path, source->target) - see .router-edge.animated below for
        // the speed/dash tuning, no custom keyframe needed for this one.
        animated: true,
        // wide invisible hit area around the thin line (Vue Flow's default is 20 px)
        interactionWidth: 30,
        style: { stroke: activeColor.value },
      };
    }),
);

async function setSource(destRegName, sourceName) {
  writeError.value = null;
  const previous = currentSource[destRegName];
  currentSource[destRegName] = sourceName; // optimistic
  try {
    await api.put(`/api/reg/router/name/${destRegName}?raw=false`, { value: sourceName });
  } catch (err) {
    currentSource[destRegName] = previous; // roll back on failure
    writeError.value = err;
  }
}

// Removing a line = routing nothing to its destination. Right-click on the line or on the input port it
// ends on; Backspace/Delete on a selected line takes the same path (onEdgesChange). The last removal stays
// undoable for a few seconds.
const undoInfo = ref(null);
let undoTimer = null;

function removeRoute(destRegName) {
  const sourceName = currentSource[destRegName];
  if (!sourceName || sourceName === "none") return;
  undoInfo.value = {
    dest: destRegName,
    source: sourceName,
    text: `${PORT_TEXT[sourceName] ?? sourceName} \u2192 ${PORT_TEXT[destRegName] ?? destRegName}`,
  };
  clearTimeout(undoTimer);
  undoTimer = setTimeout(() => { undoInfo.value = null; }, 6000);
  userSetSource(destRegName, "none");
}

function undoRemove() {
  if (!undoInfo.value) return;
  const { dest, source } = undoInfo.value;
  undoInfo.value = null;
  clearTimeout(undoTimer);
  userSetSource(dest, source);
}

function onEdgeContextMenu({ event, edge }) {
  event.preventDefault();
  removeRoute(edge.id.replace(/^e:/, ""));
}

// RouterModuleBlock.vue: right-click on an input port
provide("routerDisconnect", removeRoute);
onBeforeUnmount(() => clearTimeout(undoTimer));

function onConnect(connection) {
  // Handle ids ARE the register/enum names directly (see TOPOLOGY above),
  // so no node-id bookkeeping is needed here. RouterModuleBlock.vue's
  // :connectable="port.available" already stops a drag from starting/
  // landing on a not-currently-real port - this is just defense in depth
  // against a stale connection object slipping through some other path.
  if (!availableDestNames.value.has(connection.targetHandle)) return;
  if (!availableSourceNames.value.has(connection.sourceHandle)) return;
  userSetSource(connection.targetHandle, connection.sourceHandle);
}

// Catches edge *removal* (Delete/Backspace on a selected edge) - anything
// else (selection change etc.) is ignored. Removing an edge means "route
// nothing here", i.e. the destination's source goes back to 'none'.
function onEdgesChange(changes) {
  for (const change of changes) {
    if (change.type !== "remove") continue;
    const destRegName = change.id.replace(/^e:/, "");
    if (destRegName in currentSource) removeRoute(destRegName);
  }
}

// ---------------------------------------------------------------------------------------------------------
// Presets: six slots, each remembers a routing (destination register -> source) AND the layout (block centres
// and port placement). At most one is active; while one is, every change made in the graph is saved into it
// (routing: userSetSource, layout: persistLayout) and the lines are drawn in its colour. Switching moves the
// blocks to the preset's places (animated) and writes its routing to the router. Stored on the board
// (/api/ui-settings/router.presets), so every browser sees the same presets. With no preset active the layout
// is kept per-browser, as before.
// ---------------------------------------------------------------------------------------------------------
const PRESET_COLORS = ["#e0b43a", "#5aa9ff", "#6fcf6f", "#ff9347", "#b58cff", "#ff6fa8"];
const PRESETS_BASE_KEY = "router.presets";
const PRESETS_KEY = `${PRESETS_BASE_KEY}.${BUILD_ID}`;

// Starting points, also offered per slot in its menu. Routes are destination register -> source name.
// `builds`: the builds a template is meant for (absent = every build). `seed`: the builds in which it is one of
// the first slots of a fresh board (in the order listed here). A template is also dropped when this build's router
// picture lacks one of its ports.
const ALL_TEMPLATES = [
  { name: "IO loopback", note: "ASG to OUT1/OUT2, IN1/IN2 to the scope (cable from OUT to IN)",
    seed: ["cold_damping"],
    routes: { sel_io_dac_a: "asg_a", sel_io_dac_b: "asg_b", sel_scope_ch0: "io_adc_a", sel_scope_ch1: "io_adc_b",
      sel_scope_ch2: "asg_a", sel_scope_ch3: "asg_b" } },
  { name: "Signal generator", note: "ASG to OUT1/OUT2 and to the scope",
    routes: { sel_io_dac_a: "asg_a", sel_io_dac_b: "asg_b", sel_scope_ch0: "asg_a", sel_scope_ch1: "asg_b" } },

  // cold_damping: linearizer in the small tile, damper in the large one
  { name: "QPD alignment", note: "IN1/IN2 through the linearizer to the scope, raw inputs beside it",
    builds: ["cold_damping"], seed: ["cold_damping"],
    routes: { sel_small_in0: "io_adc_a", sel_small_in1: "io_adc_b", sel_scope_ch0: "small_out0", sel_scope_ch1: "small_out1",
      sel_scope_ch2: "io_adc_a", sel_scope_ch3: "io_adc_b" } },
  { name: "Cold damping", note: "QPD, linearizer, delay/difference filters, damper to OUT1/OUT2",
    builds: ["cold_damping"], seed: ["cold_damping"],
    routes: { sel_small_in0: "io_adc_a", sel_small_in1: "io_adc_b", sel_filt_in2: "small_out0", sel_filt_in3: "small_out1",
      sel_large_in0: "filt_out2", sel_large_in1: "filt_out3", sel_large_in2: "small_out0", sel_large_in3: "small_out1",
      sel_io_dac_a: "large_out0", sel_io_dac_b: "large_out1", sel_scope_ch0: "small_out0", sel_scope_ch1: "small_out1",
      sel_scope_ch2: "large_out0", sel_scope_ch3: "large_out1" } },
  { name: "Linearizer test", note: "ASG A/B as a synthetic QPD through the linearizer to the scope",
    builds: ["cold_damping"],
    routes: { sel_small_in0: "asg_a", sel_small_in1: "asg_b", sel_scope_ch0: "small_out0", sel_scope_ch1: "small_out1",
      sel_scope_ch2: "asg_a", sel_scope_ch3: "asg_b" } },
  { name: "Damper curl test", note: "ASG quadrature pair into the damper's position inputs, force on the scope",
    builds: ["cold_damping"],
    routes: { sel_large_in2: "asg_a", sel_large_in3: "asg_b", sel_scope_ch0: "large_out0", sel_scope_ch1: "large_out1",
      sel_scope_ch2: "asg_a", sel_scope_ch3: "asg_b" } },

  // iqd_pid: PID in the small tile, IQ demodulation in the large one. ASG B carries the phase counter of ASG A
  // (set its channel B output to the phase), which is what the demodulator's phase input expects.
  { name: "NA averaging", note: "ASG A drives OUT1 and the device under test, IN1 is demodulated against ASG B's phase; I/Q and the input go to the scope",
    builds: ["iqd_pid"], seed: ["iqd_pid"],
    routes: { sel_io_dac_a: "asg_a", sel_large_in0: "io_adc_a", sel_large_in1: "asg_b",
      sel_scope_ch0: "large_out0", sel_scope_ch1: "large_out1", sel_scope_ch2: "io_adc_a", sel_scope_ch3: "asg_a" } },
  { name: "PFD lock", note: "IN1 against ASG B's phase: the PFD integral (IQD out1 = PFD) goes through the PID to OUT1 (the oscillator's tuning input)",
    builds: ["iqd_pid"], seed: ["iqd_pid"],
    routes: { sel_large_in0: "io_adc_a", sel_large_in1: "asg_b", sel_small_in0: "large_out1", sel_io_dac_a: "small_out0",
      sel_scope_ch0: "large_out1", sel_scope_ch1: "small_out0", sel_scope_ch2: "io_adc_a", sel_scope_ch3: "asg_b" } },
  { name: "PDH lock", note: "ASG A modulates through OUT2, the photodiode on IN1 is demodulated against ASG B's phase, the error (I) goes through the PID to OUT1 (the laser)",
    builds: ["iqd_pid"], seed: ["iqd_pid"],
    routes: { sel_io_dac_b: "asg_a", sel_io_dac_a: "small_out0", sel_large_in0: "io_adc_a", sel_large_in1: "asg_b",
      sel_small_in0: "large_out0", sel_scope_ch0: "io_adc_a", sel_scope_ch1: "large_out0", sel_scope_ch2: "small_out0", sel_scope_ch3: "asg_a" } },
  { name: "PID loop", note: "IN1 (the process) through the PID to OUT1, the process input; input and control on the scope",
    builds: ["iqd_pid"],
    routes: { sel_small_in0: "io_adc_a", sel_io_dac_a: "small_out0", sel_scope_ch0: "io_adc_a", sel_scope_ch1: "small_out0",
      sel_scope_ch2: "small_out1", sel_scope_ch3: "asg_a" } },
];
// a template is offered only if it is meant for this build and every port it routes exists in this build's router picture
const TEMPLATES = ALL_TEMPLATES.filter((t) => (!t.builds || t.builds.includes(BUILD_ID))
  && Object.entries(t.routes).every(([dest, src]) => DEST_PORT[dest] && SOURCE_PORT[src]));
// slots 1-3 (or more) start as the seeded templates; the rest start empty
const SEEDS = TEMPLATES.filter((t) => t.seed?.includes(BUILD_ID));
const SEED_COUNT = SEEDS.length > 0 ? Math.min(SEEDS.length, PRESET_COLORS.length - 1) : Math.min(3, TEMPLATES.length);
const SEED_LIST = SEEDS.length > 0 ? SEEDS : TEMPLATES.slice(0, SEED_COUNT);
const SLOT_NAMES = ["Yellow", "Blue", "Green", "Orange", "Violet", "Pink"];  // slots after the seeded ones start empty, named after their colour

const emptyLayout = () => ({ centers: {}, ports: {} });
const clone = (x) => JSON.parse(JSON.stringify(x));

function templatePreset(tpl) {
  return {
    name: tpl.name,
    routes: { ...tpl.routes },
    layout: { centers: {}, ports: computeTidyPlacement(tpl.routes, defaultCenterOfBlock) },
  };
}

// The defaults of the seeded slots come from src/routerDefaultPresets.json when it holds presets for this build
// (a copy of what GET /api/ui-settings/router.presets.<build> returns on a board whose presets were arranged by
// hand), else from the build's seeded templates. The other slots start empty. Used when the board has no stored
// presets and by "Restore this slot's default".
function fileDefaultPresets() {
  const file = defaultPresetsFile?.[BUILD_ID];
  const list = Array.isArray(file?.presets) ? file.presets : Array.isArray(file) ? file : [];
  // only presets whose ports all exist in this build
  return list.filter(
    (p) => p && typeof p.name === "string" && p.routes && p.layout
      && Object.entries(p.routes).every(([dest, src]) => DEST_PORT[dest] && (src === "none" || SOURCE_PORT[src])),
  );
}

function defaultPresets() {
  const fromFile = fileDefaultPresets();
  return Array.from({ length: PRESET_COLORS.length }, (_, i) => {
    if (i < SEED_COUNT && fromFile[i]) return clone(fromFile[i]);
    if (i < SEED_COUNT) return templatePreset(SEED_LIST[i]);
    return { name: SLOT_NAMES[i] ?? `Slot ${i + 1}`, routes: {}, layout: emptyLayout() };
  });
}

const presetStore = reactive({ active: null, presets: [] });

let saveTimer = null;
function savePresetsNow() {
  clearTimeout(saveTimer);
  saveTimer = null;
  api.put(`/api/ui-settings/${PRESETS_KEY}`, {
    value: { version: 1, active: presetStore.active, presets: clone(presetStore.presets) },
  }).catch(() => {});
}
function savePresets() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(savePresetsNow, 400);
}
onBeforeUnmount(() => {
  if (saveTimer) savePresetsNow();
});

async function loadPresets() {
  let stored = null;
  try {
    stored = (await api.get(`/api/ui-settings/${PRESETS_KEY}`)).value;
    // presets stored before there were builds belong to the only build there was then
    if ((stored === null || stored === undefined) && BUILD_ID === "cold_damping") stored = (await api.get(`/api/ui-settings/${PRESETS_BASE_KEY}`)).value;
  } catch {
    // board service without the settings store: presets work for this session only
  }
  let renamed = false;
  if (stored) {
    const text = JSON.stringify(stored);
    const modern = modernise(text);
    if (modern !== text) {
      stored = JSON.parse(modern);
      renamed = true;
    }
  }
  const valid = stored && Array.isArray(stored.presets) && stored.presets.length === PRESET_COLORS.length;
  presetStore.presets = valid ? stored.presets : defaultPresets();
  presetStore.active = valid && stored.active !== null && stored.active < PRESET_COLORS.length ? stored.active : null;
  if (!valid || renamed) savePresetsNow();
  // the router keeps its last routing across reboots by itself: only the layout is applied here
  if (presetStore.active !== null) applyLayout(presetStore.presets[presetStore.active].layout, false);
}
onMounted(loadPresets);

const activeColor = computed(() => (presetStore.active === null ? "#d4af37" : PRESET_COLORS[presetStore.active]));

// the router was changed behind the active preset's back (register table, another client)
const presetDiffers = computed(() => {
  if (presetStore.active === null) return false;
  const routes = presetStore.presets[presetStore.active]?.routes ?? {};
  return destinationNames.some((d) => (routes[d] ?? "none") !== (currentSource[d] ?? "none"));
});

// --- layout: save / apply (animated)
function persistLayout() {
  if (animating) return;
  const i = presetStore.active;
  if (i !== null) {
    presetStore.presets[i].layout = { centers: clone(savedCenters), ports: clone(portPlacement) };
    savePresets();
    return;
  }
  try {
    localStorage.setItem(LAYOUT_STORAGE_KEY, JSON.stringify(savedCenters));
    localStorage.setItem(PORTS_STORAGE_KEY, JSON.stringify(portPlacement));
  } catch {
    // not persisted (private browsing, quota) - nothing more to do
  }
}

let animFrame = null;
let animating = false;
const PRESET_ANIM_MS = 450;

// Blocks glide to `target` centres ({blockId: {x, y}}; a block not listed goes to its default place). Done by
// stepping the reactive centres, so Vue Flow moves the nodes and the lines follow every frame.
function animateCenters(target, ms) {
  cancelAnimationFrame(animFrame);
  const movable = TOPOLOGY.filter((b) => !b.fixed);
  const from = {};
  const to = {};
  for (const b of movable) {
    from[b.id] = { ...centerOfBlock(b.id) };
    to[b.id] = target[b.id] ? { ...target[b.id] } : defaultCenter(b);
  }
  const finish = () => {
    for (const b of movable) {
      if (target[b.id]) savedCenters[b.id] = { ...target[b.id] };
      else delete savedCenters[b.id];
    }
    animating = false;
  };
  if (ms <= 0) {
    finish();
    return;
  }
  animating = true;
  const t0 = performance.now();
  const step = (now) => {
    const k = Math.min(1, (now - t0) / ms);
    const e = k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
    for (const b of movable) {
      savedCenters[b.id] = {
        x: from[b.id].x + (to[b.id].x - from[b.id].x) * e,
        y: from[b.id].y + (to[b.id].y - from[b.id].y) * e,
      };
    }
    if (k < 1) animFrame = requestAnimationFrame(step);
    else finish();
  };
  animFrame = requestAnimationFrame(step);
}
onBeforeUnmount(() => cancelAnimationFrame(animFrame));

function applyLayout(layout, animate = true) {
  for (const key of Object.keys(portPlacement)) delete portPlacement[key];
  Object.assign(portPlacement, clone(layout?.ports ?? {}));
  refreshNodes(TOPOLOGY.map((b) => b.id));
  animateCenters(layout?.centers ?? {}, animate ? PRESET_ANIM_MS : 0);
}

// --- routing: apply / capture
async function applyRoutes(routes) {
  for (const dest of destinationNames) {
    if (!availableDestNames.value.has(dest)) continue;
    let want = routes[dest] ?? "none";
    if (want !== "none" && !availableSourceNames.value.has(want)) want = "none";
    if ((currentSource[dest] ?? "none") !== want) await setSource(dest, want);
  }
}

function captureRoutes() {
  const i = presetStore.active;
  if (i === null) return;
  presetStore.presets[i].routes = currentRoutes();
  savePresets();
}

async function userSetSource(dest, source) {
  await setSource(dest, source);
  captureRoutes();
}

// --- preset actions
async function selectPreset(i) {
  if (presetStore.active === i && !presetDiffers.value) return;
  presetStore.active = i;
  savePresets();
  const preset = presetStore.presets[i];
  applyLayout(preset.layout, true);
  await applyRoutes(preset.routes);
}

const renameDialog = reactive({ open: false, index: 0, text: "" });
function openRename(i) {
  renameDialog.index = i;
  renameDialog.text = presetStore.presets[i].name;
  renameDialog.open = true;
}
function confirmRename() {
  const name = renameDialog.text.trim();
  if (name) {
    presetStore.presets[renameDialog.index].name = name;
    savePresets();
  }
  renameDialog.open = false;
}

function saveCurrentInto(i) {
  const preset = presetStore.presets[i];
  preset.routes = currentRoutes();
  preset.layout = { centers: clone(savedCenters), ports: clone(portPlacement) };
  presetStore.active = i;
  savePresets();
}

function applyTemplate(i, tpl) {
  presetStore.presets[i] = templatePreset(tpl);
  presetStore.active = null;   // force the switch below to run
  selectPreset(i);
}

const confirmDialog = reactive({ open: false, title: "", text: "", button: "", action: null });
function askConfirm(title, text, button, action) {
  Object.assign(confirmDialog, { open: true, title, text, button, action });
}
function runConfirm() {
  confirmDialog.open = false;
  confirmDialog.action?.();
}

function askRestoreDefault(i) {
  askConfirm("Restore default", `Replace "${presetStore.presets[i].name}" with the default of this slot (name, routing and layout)?`, "Restore", async () => {
    presetStore.presets[i] = defaultPresets()[i];
    presetStore.active = i;
    savePresets();
    applyLayout(presetStore.presets[i].layout, true);
    await applyRoutes(presetStore.presets[i].routes);
  });
}

function askClearPreset(i) {
  askConfirm("Empty preset", `Remove all connections from "${presetStore.presets[i].name}" and reset its layout?`, "Empty it", async () => {
    presetStore.presets[i].routes = {};
    presetStore.presets[i].layout = emptyLayout();
    if (presetStore.active === i) {
      applyLayout(null, true);
      await applyRoutes({});
    }
    savePresets();
  });
}

// Reset all: no connections, default ports, blocks back at their default places. In an active preset that
// empties the preset (it is what the preset holds now).
function askResetAll() {
  const where = presetStore.active === null ? "" : ` This also empties the active preset "${presetStore.presets[presetStore.active].name}".`;
  askConfirm("Reset all", "Remove every connection, put all ports on their default sides and move all blocks to their default places." + where, "Reset all", async () => {
    applyLayout(null, true);
    await applyRoutes({});
    if (presetStore.active !== null) {
      presetStore.presets[presetStore.active].routes = {};
      presetStore.presets[presetStore.active].layout = emptyLayout();
      savePresets();
    } else {
      try {
        localStorage.removeItem(LAYOUT_STORAGE_KEY);
        localStorage.removeItem(PORTS_STORAGE_KEY);
      } catch {
        // nothing more to do
      }
    }
  });
}

watch(routerModule, () => refresh(), { immediate: true });

// App.vue's tab panels use keep-alive, so this component only mounts once
// ever - without this, refresh() never runs again after the very first
// load, and routing changes made elsewhere (the raw drawer, another
// browser tab, a fresh mock-server restart) silently stop showing up here.
// onActivated fires every time keep-alive re-shows this tab, not just on
// first mount.
onActivated(() => refresh());
// ...and now immediately, not just on tab-reactivation, via the same
// register-change broadcast RawRegisterTable/AsgChannelPanel use - see
// useRegisterSync.js/ws_broadcast.py. onActivated stays as a fallback
// resync (e.g. covers a missed/dropped WS message).
useRegisterSync("router", () => refresh());
</script>

<style scoped>
.router-flow-wrap {
  width: 100%;
  min-width: 900px;   /* SCENE_MIN_W: narrower windows scroll */
  /* SCENE_MAX_W, and never taller than the window (height = 0.6 x width, minus the tab bar and the notes below) */
  max-width: min(1700px, calc((100vh - 170px) / 0.6));
}
/* Overlay container for the refresh button/banners - position: relative so
   they can be absolutely positioned ON TOP of the canvas (router-refresh-btn/
   router-banner below) instead of being laid out above/around it, which used
   to shift the whole graph down and change router-flow-wrap's effective
   canvas height depending on whether a banner was showing. */
.router-flow-canvas {
  position: relative;
  width: 100%;
  aspect-ratio: 10 / 6;   /* the board picture's proportions (DESIGN_W : DESIGN_H) */
}
.router-flow {
  position: absolute;
  inset: 0;
  border: 2px solid #4a4356;
  border-radius: 6px;
  background-color: #000;
  /*background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 800 480'%3E%3Cpath d='M40,60 Q40,20 90,20 L710,20 Q760,20 760,60 L760,420 Q760,460 700,460 L100,460 Q40,460 40,420 Z' fill='none' stroke='%23332d3d' stroke-width='3'/%3E%3C/svg%3E");*/
  background-image: url('../../assets/router_bg.svg');
  background-repeat: no-repeat;
  background-position: center;
  background-size: 100% 100%;
}
.preset-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}
.preset-chip {
  display: inline-flex;
  align-items: center;
  border: 2px solid var(--pc);
  border-radius: 6px;
  color: #fff;
}
.preset-chip .preset-main {
  padding: 0 8px 0 10px;
  color: inherit;
}
.preset-chip--active {
  background: var(--pc);
  color: #14121a;
  font-weight: 700;
}
.preset-dot {
  margin-left: 6px;
  font-size: 0.8em;
  color: #ff5252;
}
.router-toolbar {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 5;
  display: flex;
  gap: 2px;
  background: rgba(30, 28, 36, 0.7);
  border-radius: 4px;
}
/* Ctrl held: ports can be moved, show it */
.ctrl-down :deep(.vue-flow__handle) {
  cursor: move !important;
}
.router-undo {
  position: absolute;
  left: 8px;
  bottom: 8px;
  z-index: 5;
  background: rgba(30, 28, 36, 0.92);
  border: 1px solid #4a4356;
  border-radius: 4px;
  padding: 2px 6px 2px 10px;
  font-size: 0.8em;
  color: #fff;
}
.router-banner {
  position: absolute;
  top: 6px;
  left: 6px;
  right: 270px;   /* clear of the toolbar */
  z-index: 5;
}

/* Deep because these target Vue Flow's own internal DOM (the Handle
   component inside RouterModuleBlock.vue, and the edge <path> Vue Flow
   itself renders), not markup this component owns directly.

   Colored by KIND (source/target - Vue Flow puts this as a plain class
   directly on the handle, same as it does with position) rather than by
   which side of the block the port happens to sit on, since a port's
   side is now just a layout choice (RouterModuleBlock.vue supports all
   4) and shouldn't affect its color. */
.router-flow :deep(.vue-flow__handle) {
  width: var(--handle-size, 12px);
  height: var(--handle-size, 12px);
}
.router-flow :deep(.vue-flow__handle.target) {
  background: #22d3ee;
}
.router-flow :deep(.vue-flow__handle.source) {
  background: #d4af37;
}

/* "Nothing routed here yet" - RouterModuleBlock.vue adds this class only
   to target handles with no active incoming edge (data.ports[].unrouted,
   computed live in RouterTab.vue's `nodes`). Box-shadow/opacity, not
   stroke-* (those are SVG-path-only properties and silently no-op on a
   plain background-colored div, which is what a Handle actually is). */
.router-flow :deep(.vue-flow__handle.handle-unrouted) {
  animation: handle-unrouted-pulse 1.4s ease-in-out infinite;
}
@keyframes handle-unrouted-pulse {
  0%, 100% { opacity: 0.5; box-shadow: 0 0 0 0 rgba(34, 211, 238, 0.55); }
  50% { opacity: 1; box-shadow: 0 0 7px 3px rgba(34, 211, 238, 0.55); }
}

/* The "flow" animation itself is edges[].animated (RouterTab.vue's own
   edges computed) - Vue Flow's built-in marching-dashes keyframe,
   already imported via style.css. This just tunes dash size/speed and
   keeps the gold color while it's running. */
/* only the visible line - a plain `path` selector also hit the invisible, wide interaction path
   Vue Flow draws around it and shrank the clickable area to the line width */
.router-flow :deep(.router-edge.animated .vue-flow__edge-path) {
  stroke-width: 2;
  stroke-dasharray: 6 4;
  animation-duration: 0.8s;
}
/* Hover (over the wide hit area, not only the thin line) and selection: thicker and brighter, so it is
   clear which line a right-click or Backspace will remove. */
.router-flow :deep(.router-edge:hover .vue-flow__edge-path),
.router-flow :deep(.router-edge.selected .vue-flow__edge-path) {
  stroke: var(--edge-hover, #ffe27a) !important;
  stroke-width: 4;
}
.router-flow :deep(.router-edge) {
  cursor: pointer;
}
</style>
