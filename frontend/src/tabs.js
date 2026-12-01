/**
 * Central frontend extension point - the registry of every tab the GUI knows. Which of them are shown is
 * decided by the build the board runs (App.vue: a tab appears iff its module is in the build's manifest;
 * the manifest may override its label/sublabel). Adding a module tab means one new .vue file under
 * components/tabs/ + one entry here, plus listing the module in the builds that contain it.
 *
 * `moduleName` is the regmap module key the global raw-register drawer
 * (see App.vue) and the auto-generated Actions panel (ActionsPanel.vue)
 * use for this tab - `null` for a tab with no hardware registers at all
 * (always shown, no raw-register drawer).
 *
 * `component` is this tab's "level 4" hand-written control panel - OMIT it
 * (don't even set it to null/undefined explicitly, just leave the key out)
 * for a module with no real custom UI yet. This is the "does a level 4
 * component exist" check App.vue uses: `!!tab.component`. Those modules'
 * tabs still get "level 3" (ActionsPanel, auto-generated from
 * @gui_action-tagged endpoints - empty/renders nothing until the module
 * has a modules/*.py of its own) and the raw-register drawer either way,
 * so nothing is actually inaccessible, just not curated yet.
 */
export const MODULE_TABS = [
  { name: "hk", label: "Housekeeping", sublabel: "Board Info", moduleName: "housekeeping",
    component: () => import("./components/tabs/HousekeepingTab.vue") },
  { name: "router", label: "Router", sublabel: "Signal Routing", moduleName: "router",
    component: () => import("./components/tabs/RouterTab.vue") },
  { name: "asg", label: "ASG", sublabel: "Signal Generator", moduleName: "asg2",
    component: () => import("./components/tabs/AsgTab.vue") },
  { name: "scope", label: "Scope", sublabel: "Data Capture", moduleName: "oscilloscope",
    component: () => import("./components/tabs/ScopeTab.vue") },
  { name: "io", label: "I/O", sublabel: "ADC/DAC", moduleName: "io" },
  { name: "filter", label: "Filter", sublabel: "Conditioning", moduleName: "filter",
    component: () => import("./components/tabs/FilterTab.vue") },
  // Tile modules (they sit in the small / large tile of a build, see the build's manifest). The
  // linearizer has a level-4 health-check view (x-y scatter of its own in/out capture ring); the damper tab
  // draws the force signal chain as cards with their parameters beside them. Both are backed by
  // board-service/modules/lin.py and damper.py (@gui_property / @gui_action), plus the raw-register drawer.
  { name: "lin", label: "Linearizer", sublabel: "QPD Correction", moduleName: "lin",
    component: () => import("./components/tabs/LinearizerTab.vue") },
  { name: "damper", label: "Damper", sublabel: "Cold Damping", moduleName: "damper",
    component: () => import("./components/tabs/DamperTab.vue") },
  // PID and IQ demodulation (the iqd_pid build). Both have a level-4 view backed by board-service/modules/iqd.py and pid.py:
  // IQD the signal chain, PID the signal chain plus the frequency response and the relay tuning.
  { name: "pid", label: "PID", sublabel: "Controller", moduleName: "pid",
    component: () => import("./components/tabs/PidTab.vue") },
  { name: "iqd", label: "IQ Demod", sublabel: "Lock-in", moduleName: "iqd",
    component: () => import("./components/tabs/IqdTab.vue") },
];
