<!--
  "Level 3" properties - one compact group per @gui_property setter's
  path-param combination (board-service/gui_action.py), e.g. asg's
  frequency_hz/amplitude/offset trio, once per channel. Companion to
  ActionsPanel.vue's Functions cards: properties are individually-editable
  composite values (e.g. frequency_hz, which spans two physical registers)
  rather than one-shot calls.

  Groups render side by side (channel A / channel B end up as two visual
  columns) - this is deliberately the same shape as asg.py's own "one
  @gui_property-tagged setter per channel" structure server-side, not a
  separate grouping invented here.

  Each field row shows the name, the last-known value straight from the
  server (read-only, kept fresh over the same WS register-sync everything
  else uses) side by side with an editable input - intentionally two
  separate pieces of state: the input is a draft the user is typing, the
  label is the actual current value, which can legitimately differ (a
  requested value may get rounded/clamped before it's stored).

  Always rendered - see App.vue, above ActionsPanel. Renders nothing itself
  if the module has no @gui_property-tagged endpoints.
-->
<template>
  <div v-if="groups.length" class="q-mb-md">
    <div class="text-subtitle2 q-mb-sm">Properties</div>
    <div class="row q-gutter-sm items-start">
      <div v-for="group in groups" :key="group.key" class="property-group">
        <div v-if="group.title" class="property-group__title">{{ group.title }}</div>
        <div
          v-for="row in group.rows"
          :key="row.key"
          class="prop-row"
          :class="{ 'prop-row--odd': row.i % 2 === 1 }"
        >
          <div class="prop-cell prop-cell--name">
            {{ row.fieldName }}
            <q-icon v-if="row.doc" name="info" size="14px" class="q-ml-xs text-grey">
              <q-tooltip>{{ row.doc }}</q-tooltip>
            </q-icon>
          </div>
          <div class="prop-cell prop-cell--current text-grey" :title="currentValueFullText(row)">
            {{ currentValueText(row) }}
          </div>
          <div class="prop-cell prop-cell--input">
            <q-checkbox
              v-if="row.type === 'boolean'"
              :model-value="!!drafts[row.key]"
              dense
              @update:model-value="onBooleanChange(row, $event)"
            />
            <q-select
              v-else-if="row.choices"
              :model-value="drafts[row.key]"
              :options="row.choices"
              dense
              outlined
              options-dense
              class="prop-input"
              :loading="rowSaving[row.key]"
              @update:model-value="onSelectChange(row, $event)"
            />
            <q-input
              v-else
              :model-value="drafts[row.key]"
              dense
              outlined
              :suffix="row.unit"
              :type="row.type === 'number' ? 'number' : 'text'"
              class="prop-input"
              :loading="rowSaving[row.key]"
              :error="!!rowErrors[row.key]"
              :error-message="rowErrors[row.key]?.message"
              @update:model-value="drafts[row.key] = $event"
              @focus="editingKeys.add(row.key)"
              @blur="commit(row)"
              @keyup.enter="commit(row)"
            />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { reactive, computed, watch } from "vue";
import { useRegmap } from "../composables/useRegmap";
import { useRegisterSync } from "../composables/useRegisterSync";
import { api } from "../api";

const props = defineProps({
  moduleName: { type: String, default: null },
});

const regmap = useRegmap();
const propertyGroups = computed(
  () => (props.moduleName && regmap.modules.value?.[props.moduleName]?.properties) ?? [],
);

function resolvePath(pathTemplate, channel) {
  return channel ? pathTemplate.replace("{channel}", channel) : pathTemplate;
}

// Per-module override for the generic "Channel A"/"Channel B" title - IO's
// a/b map to RedPitaya's own physical IN1/IN2 naming; modules not listed
// here keep the generic label.
const CHANNEL_LABELS = {
  io: { a: "IN1", b: "IN2" },
};

// The IO module's DAC mixer settings belong to the outputs, not the inputs (a/b = OUT1/OUT2).
const OUTPUT_LABELS = { a: "OUT1", b: "OUT2" };

function channelTitle(moduleName, channel, getPath = "") {
  if (moduleName === "io" && getPath.includes("/dac-mixer")) return OUTPUT_LABELS[channel];
  return CHANNEL_LABELS[moduleName]?.[channel] ?? `Channel ${channel.toUpperCase()}`;
}

// Flat list of every individual (group, channel, field) row - used for
// fetching/committing - plus the same rows re-grouped by (group, channel)
// for rendering as side-by-side compact columns.
const groups = computed(() => {
  const out = [];
  for (const group of propertyGroups.value) {
    const channelParam = group.path_params.find((p) => p.name === "channel");
    const channelList = channelParam?.choices ?? [null];
    for (const channel of channelList) {
      const getPath = resolvePath(group.get_path, channel);
      const setPath = resolvePath(group.set_path, channel);
      const rows = group.fields.map((field, i) => ({
        key: `${getPath}::${field.name}`,
        i,
        fieldName: field.name,
        type: field.type,
        choices: field.choices,
        unit: field.unit,
        doc: field.doc || "",
        channel,
        getPath,
        setPath,
        setMethod: group.set_method,
      }));
      out.push({
        key: getPath,
        title: channel ? channelTitle(props.moduleName, channel, getPath) : null,
        rows,
      });
    }
  }
  return out;
});

const allRows = computed(() => groups.value.flatMap((g) => g.rows));

const fetchedValues = reactive({}); // getPath -> last-fetched response object
const drafts = reactive({}); // row.key -> current input value
const editingKeys = reactive(new Set()); // row.keys with a focused input - not overwritten by refetch
const rowSaving = reactive({});
const rowErrors = reactive({});

function currentValueText(row) {
  const v = fetchedValues[row.getPath]?.[row.fieldName];
  if (v === undefined) return "…";
  if (v === null) return "-";
  if (row.type === "boolean") return v ? "on" : "off";
  if (row.type === "number" && typeof v === "number") {
    // 3 decimals is enough for a compact label - the input (and this
    // label's own title= tooltip) still carries the full-precision value.
    const rounded = Math.round(v * 1e3) / 1e3;
    return rounded.toString() + (row.unit ? " " + row.unit : "");
  }
  return String(v) + (row.unit ? " " + row.unit : "");
}

function currentValueFullText(row) {
  const v = fetchedValues[row.getPath]?.[row.fieldName];
  if (v === undefined || v === null) return "";
  if (row.type === "boolean") return v ? "on" : "off";
  return String(v) + (row.unit ? " " + row.unit : "");
}

function syncDrafts() {
  for (const row of allRows.value) {
    if (editingKeys.has(row.key)) continue;
    const v = fetchedValues[row.getPath]?.[row.fieldName];
    if (v === undefined || v === null) {
      drafts[row.key] = "";
    } else if (row.type === "number") {
      // Pre-fill with the same compact rounding the read-only current-value
      // label uses (that label is the source of truth for the exact value)
      // - the input's job is holding whatever the user is about to type
      // next, not re-displaying 17 significant digits of the old one.
      drafts[row.key] = Math.round(v * 1e3) / 1e3;
    } else {
      drafts[row.key] = v;
    }
  }
}

async function refetchAll() {
  const paths = new Set(allRows.value.map((r) => r.getPath));
  await Promise.all(
    [...paths].map(async (p) => {
      try {
        fetchedValues[p] = await api.get(p);
      } catch {
        // Leave the last-known value in place - a transient fetch failure
        // shouldn't blank out the table.
      }
    }),
  );
  syncDrafts();
}

watch(allRows, refetchAll, { immediate: true });
useRegisterSync(() => props.moduleName, refetchAll);

async function onBooleanChange(row, value) {
  drafts[row.key] = value;
  await commit(row);
}

async function onSelectChange(row, value) {
  drafts[row.key] = value;
  await commit(row);
}

async function commit(row) {
  editingKeys.delete(row.key);
  const raw = drafts[row.key];
  const current = fetchedValues[row.getPath]?.[row.fieldName];
  let value = raw;
  if (row.type === "number") {
    if (raw === "" || raw === null || raw === undefined) return;
    value = Number(raw);
    if (Number.isNaN(value)) {
      rowErrors[row.key] = { message: "not a number" };
      return;
    }
  }
  // Unchanged - skip the round trip. Compares against the same rounding
  // syncDrafts used to pre-fill the input, not the raw fetched value -
  // otherwise a plain focus+blur with no real edit would "change" a
  // 284830.7094609481-style value down to its rounded 284830.709 draft and
  // fire a write every time.
  const comparable = row.type === "number" && typeof current === "number" ? Math.round(current * 1e3) / 1e3 : current;
  if (value === comparable) return;

  rowSaving[row.key] = true;
  rowErrors[row.key] = null;
  try {
    const body = { [row.fieldName]: value };
    const resp = row.setMethod === "GET" ? await api.get(row.setPath) : await api.post(row.setPath, body);
    fetchedValues[row.getPath] = { ...(fetchedValues[row.getPath] || {}), ...resp };
    syncDrafts();
  } catch (err) {
    rowErrors[row.key] = err;
  } finally {
    rowSaving[row.key] = false;
  }
}
</script>

<style scoped>
.property-group {
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 4px;
  overflow: hidden;
  /* ~1/3 of a typical content-area width, so 3 groups line up side by
     side - a lone ungrouped group (no channel to split on) just ends up
     as one 430px-wide box instead of stretching full width. */
  width: 430px;
}

.property-group__title {
  font-size: 0.85em;
  font-weight: 600;
  padding: 4px 8px;
  background: rgba(255, 255, 255, 0.06);
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
}

.prop-row {
  /* Fixed column widths (not content-sized flex) so name/current-value/
     input line up across every row in every group, not just within one
     row - was the whole point of the columns and fell apart with flex. */
  display: grid;
  grid-template-columns: 120px 1fr 160px;
  align-items: center;
  column-gap: 8px;
  padding: 4px 10px;
}

.prop-row--odd {
  background: rgba(255, 255, 255, 0.045);
}

.prop-cell--name {
  font-size: 0.85em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.prop-cell--current {
  font-size: 0.78em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  text-align: right;
}


.prop-input {
  width: 100%;
  padding-bottom:0px;
}

.prop-input :deep(.q-field__control) {
  height: 30px;
  min-height: 30px;
}

.prop-input :deep(.q-field__marginal) {
  height: 30px;
}
</style>
