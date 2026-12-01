<template>
  <q-layout view="hHh lpR fFf">
    <q-header style="background-color: #241f31" class="text-white">
      <div class="row items-center no-wrap q-px-md" style="height: 80px">
        <img src="./assets/rptile2_logo_dark.svg" alt="rptile2" class="q-mr-md" style="height: 70px; width: 70px" />

        <q-tabs
          v-model="activeTab"
          align="left"
          no-caps
          dense
          indicator-color="primary"
          class="col tabs-large"
        >
          <q-tab v-for="tab in visibleTabs" :key="tab.name" :name="tab.name">
            <div class="tab-main">{{ tab.label }}</div>
            <div class="tab-sub">{{ tab.sublabel }}</div>
          </q-tab>
        </q-tabs>

        <div v-if="build" class="build-chip q-mr-md" :class="{ 'build-chip-dev': build.timestamp === null, 'build-chip-bad': build.bitstream_matches === false }">
          <div class="build-title">
            <q-icon v-if="build.bitstream_matches === false" name="warning" size="1.1em" class="q-mr-xs" />{{ build.title }}
          </div>
          <div class="build-sub">v{{ build.version }}{{ build.timestamp ? ` · ${build.timestamp}` : " · dev" }}</div>
          <q-tooltip max-width="360px">
            <div>Build <b>{{ build.id }}</b> {{ build.version }}</div>
            <div v-if="build.description">{{ build.description }}</div>
            <div v-if="build.fpga_git">FPGA {{ build.fpga_git.slice(0, 10) }}{{ build.fpga_dirty ? " (uncommitted changes)" : "" }}</div>
            <div v-if="build.timestamp === null">Development build (no bitstream package).</div>
            <div v-if="build.bitstream_matches === false">
              <b>The bitstream in the FPGA does not belong to this build</b> (it reports tag {{ build.bitstream_tag }},
              this build is {{ build.manifest.build.tag }}): upload and reload the build with the installer.
            </div>
            <div v-else-if="build.bitstream_matches === true">The FPGA reports this build's tag ({{ build.bitstream_tag }}).</div>
          </q-tooltip>
        </div>

        <q-btn
          flat
          round
          dense
          icon="table_rows"
          :color="drawerOpen ? 'primary' : 'white'"
          @click="drawerOpen = !drawerOpen"
        >
          <q-tooltip>Raw registers</q-tooltip>
        </q-btn>
      </div>
    </q-header>

    <q-drawer v-model="drawerOpen" side="right" :width="560" bordered>
      <raw-register-table :module-name="currentModuleName" />
    </q-drawer>

    <q-page-container>
      <q-page>
        <div v-if="!ready" class="q-pa-lg text-grey">
          <template v-if="buildError">
            Could not read the build from the board service: {{ buildError.message }}
            <q-btn flat no-caps dense label="Retry" class="q-ml-sm" @click="retryBuild" />
          </template>
          <template v-else>Loading…</template>
        </div>
        <q-tab-panels v-else v-model="activeTab" animated keep-alive>
          <q-tab-panel v-for="tab in visibleTabs" :key="tab.name" :name="tab.name">
            <!-- "Level 4" - hand-written control panel, only if this tab declared one (tabs.js) -->
            <component :is="tabComponents[tab.name]" v-if="tabComponents[tab.name]" />
            <!-- Marks the handoff from the hand-written panel above to the auto-generated
                 level 3 content below - only shown when there's a level 4 panel to separate
                 from in the first place. -->
            <template v-if="tabComponents[tab.name]">
              <div class="text-caption text-grey q-mt-lg q-mb-xs">Auto-generated</div>
              <q-separator class="q-mb-md" />
            </template>
            <!-- "Level 3" - always generated, render nothing themselves if the module has no
                 @gui_property/@gui_action-tagged endpoints yet (no modules/*.py, or one with
                 neither) -->
            <PropertiesTable :module-name="tab.moduleName" />
            <ActionsPanel :module-name="tab.moduleName" />
          </q-tab-panel>
        </q-tab-panels>
      </q-page>
    </q-page-container>
  </q-layout>
</template>

<script setup>
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { api } from "./api";
import { MODULE_TABS } from "./tabs";
import { useBuild } from "./composables/useBuild";
import { useRegmap } from "./composables/useRegmap";
import RawRegisterTable from "./components/RawRegisterTable.vue";
import PropertiesTable from "./components/PropertiesTable.vue";
import ActionsPanel from "./components/ActionsPanel.vue";

const activeTab = ref(MODULE_TABS[0].name);
const drawerOpen = ref(false);

// The board's note (Housekeeping tab, kept on the board) goes into the browser tab title, so several Red Pitayas
// used from one PC can be told apart. Polled, since it is edited in another tab or from another browser.
const boardNote = ref("");
async function refreshBoardNote() {
  try {
    boardNote.value = (await api.get("/api/housekeeping/note")).note ?? "";
  } catch {
    // a board service without a note: keep the plain title
  }
}
watch(boardNote, (note) => { document.title = note ? `${note} – rptile2 board` : "rptile2 board"; }, { immediate: true });
let noteTimer = null;
onMounted(() => {
  refreshBoardNote();
  noteTimer = setInterval(refreshBoardNote, 10_000);
});
onBeforeUnmount(() => clearInterval(noteTimer));

// The build decides which tabs exist: a tab is shown iff its module is part of the build the board runs
// (/api/modules lists exactly those), with the build's own caption for it where the manifest has one.
const { build, error: buildError, moduleEntry, retry: retryBuild } = useBuild();
const regmap = useRegmap();
const ready = computed(() => Boolean(build.value) && Boolean(regmap.modules.value));
const visibleTabs = computed(() =>
  MODULE_TABS.filter((tab) => tab.moduleName === null || (regmap.modules.value && tab.moduleName in regmap.modules.value))
    .map((tab) => {
      const entry = tab.moduleName ? moduleEntry(tab.moduleName) : null;
      return { ...tab, label: entry?.label ?? tab.label, sublabel: entry?.sublabel ?? tab.sublabel };
    }),
);

const currentModuleName = computed(
  () => MODULE_TABS.find((tab) => tab.name === activeTab.value)?.moduleName ?? null,
);

// Async-loaded so the initial bundle doesn't pull in every tab's code
// (including ones for modules that don't exist on the currently-loaded
// bitstream yet, e.g. slot personalities). Tabs with no "level 4" panel
// (tabs.js omits `component` for them) simply have no entry here at all -
// this doubles as the "does a level 4 component exist" check the template
// above uses.
const tabComponents = Object.fromEntries(
  MODULE_TABS.filter((tab) => tab.component).map((tab) => [tab.name, defineAsyncComponent(tab.component)]),
);
</script>

<style scoped>
.tabs-large :deep(.q-tab) {
  min-height: 68px;
  padding: 4px 18px;
}
.build-chip {
  text-align: right;
  line-height: 1.25;
  white-space: nowrap;
}
.build-title {
  font-weight: 500;
}
.build-sub {
  font-size: 0.8em;
  opacity: 0.7;
}
.build-chip-bad .build-title {
  color: #ff8a80;
}
.build-chip-dev .build-sub {
  color: #ffb74d;
  opacity: 1;
}
.tab-main {
  font-size: 1.15em;
  font-weight: 500;
  line-height: 1.3;
}
.tab-sub {
  font-size: 0.8em;
  opacity: 0.7;
  line-height: 1.3;
}
</style>
