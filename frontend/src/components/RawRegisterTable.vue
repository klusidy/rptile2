<!--
  Raw-register drawer content ("level 1"/"level 2" access, see Plan.md) -
  used by every module tab regardless of whether that module has any
  hand-written convenience API, purely a consumer of the already-generic
  GET /api/modules (schema, carrying type/format/enum per register/field)
  and GET/PUT /api/reg/{module}...?raw= endpoints. Lives inside App.vue's
  global QDrawer.

  Raw (level 1) / Typed (level 2) toggle:
  - Raw is always hexadecimal - the bare bit pattern, "0x" prefix in front
    of both the displayed value and the write input. A register with
    fields is shown as a single row (its fields are just bits within that
    one hex value) - this is the original/default view.
  - Typed decodes through each register's/field's own type: a fieldless
    register gets one typed control (checkbox/select/number, via
    RegisterValueInput.vue); a register WITH fields has no single typed
    value of its own, so its own row shows no value/control and each
    field gets its own sub-row + control instead - splitting one physical
    register into its several logical values is exactly what "fields"
    means once each has semantics of its own.

  The "level 3" Actions panel now lives in the main tab content
  (ActionsPanel.vue, see App.vue), not in this drawer.
-->
<template>
  <div class="q-pa-sm">
    <div class="row items-center justify-between q-mb-sm">
      <div class="text-subtitle2">Raw registers</div>
      <div class="row items-center q-gutter-sm">
        <div v-if="baseAddress !== null" class="text-caption text-grey text-mono">base 0x{{ baseAddress }}</div>
        <q-btn-toggle
          v-model="mode"
          dense
          no-caps
          toggle-color="primary"
          :options="[{ label: 'Raw', value: 'raw' }, { label: 'Typed', value: 'typed' }]"
        />
        <q-btn dense flat round icon="refresh" size="sm" :loading="valuesLoading" @click="refresh" />
      </div>
    </div>

    <div v-if="!moduleName" class="text-caption text-grey">No registers for this tab.</div>

    <div v-else-if="regmap.error.value" class="text-negative text-caption">
      Failed to load register schema: {{ regmap.error.value.message }}
    </div>

    <div v-else-if="!regmap.loading.value && !moduleExists" class="text-caption text-grey">
      No '{{ moduleName }}' module in the currently-loaded bitstream yet.
    </div>

    <template v-else>
      <q-banner v-if="valuesError" dense class="bg-warning text-black q-mb-sm">
        {{ valuesError.message }}
      </q-banner>

      <div class="reg-grid">
        <template v-for="(reg, idx) in registers" :key="reg.name">
          <div class="reg-row" :class="rowClass(idx)">
            <div class="reg-offset text-mono text-grey">0x{{ hex(reg.offset) }}</div>
            <div class="reg-name">
              <q-badge outline :color="reg.access === 'RO' ? 'grey-6' : 'amber'" dense class="q-mr-xs">{{ reg.access }}</q-badge>
              <strong>{{ reg.name }}</strong>
            </div>
            <div class="reg-value text-mono">{{ displayRegisterValue(reg) }}</div>
            <div class="reg-write">
              <template v-if="reg.access !== 'RO' && (mode === 'raw' || reg.fields.length === 0)">
                <q-input
                  v-if="mode === 'raw'"
                  v-model="inputs[reg.name]"
                  dense
                  outlined
                  prefix="0x"
                  class="reg-input"
                  :placeholder="hexPlaceholder(reg.reset, reg.width)"
                />
                <RegisterValueInput
                  v-else
                  v-model="inputs[reg.name]"
                  :type="reg.type"
                  :enum-options="reg.enum ? enumOptions(reg.enum) : null"
                />
                <q-btn
                  dense
                  icon="save"
                  size="md"
                  style="background-color: #d4af37; color: #000"
                  :loading="writing[reg.name]"
                  @click="writeRegister(reg)"
                />
              </template>
            </div>
            <div class="reg-desc register-description">{{ reg.description }}</div>
          </div>

          <template v-if="mode === 'typed'">
            <div
              v-for="field in reg.fields"
              :key="reg.name + '.' + field.name"
              class="reg-row reg-field-row"
              :class="rowClass(idx)"
            >
              <div class="reg-offset"></div>
              <div class="reg-name reg-field-name">↳ <strong>{{ field.name }}</strong></div>
              <div class="reg-value text-mono">{{ displayFieldValue(reg, field) }}</div>
              <div class="reg-write">
                <template v-if="reg.access !== 'RO'">
                  <RegisterValueInput
                    v-model="fieldInputs[reg.name + '.' + field.name]"
                    :type="field.type"
                    :enum-options="field.enum ? enumOptions(field.enum) : null"
                  />
                  <q-btn
                    dense
                    icon="save"
                    size="sm"
                    style="background-color: #d4af37; color: #000"
                    :loading="fieldWriting[reg.name + '.' + field.name]"
                    @click="writeField(reg, field)"
                  />
                </template>
              </div>
              <div class="reg-desc register-description">{{ field.description }}</div>
            </div>
          </template>
        </template>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, reactive, ref, watch } from "vue";
import { useRegmap } from "../composables/useRegmap";
import { useRegisterSync } from "../composables/useRegisterSync";
import { api } from "../api";
import RegisterValueInput from "./RegisterValueInput.vue";

const props = defineProps({
  moduleName: { type: String, default: null },
});

const regmap = useRegmap();
const moduleExists = computed(() => Boolean(props.moduleName && regmap.modules.value?.[props.moduleName]));
const registers = computed(() => (props.moduleName && regmap.modules.value?.[props.moduleName]?.registers) ?? []);
const baseAddress = computed(() => {
  const addr = props.moduleName && regmap.modules.value?.[props.moduleName]?.base_address;
  return addr ? addr.toString(16).padStart(8, "0") : null;
});

function enumOptions(enumName) {
  const options = props.moduleName && regmap.modules.value?.[props.moduleName]?.enums?.[enumName]?.options;
  return options ? Object.keys(options) : [];
}

// "raw" | "typed" - drives both the ?raw= query flag and which control
// each row renders.
const mode = ref("raw");

const values = ref({}); // register name -> {offset, value, fields}
const valuesLoading = ref(false);
const valuesError = ref(null);
const inputs = reactive({}); // register name -> pending input value (hex string in raw mode, typed value in typed mode)
const writing = reactive({});
const fieldInputs = reactive({}); // "reg.field" -> pending typed input value
const fieldWriting = reactive({});

function hexDigits(width) {
  return Math.max(1, Math.ceil(width / 4));
}

function hex(n) {
  return n.toString(16).padStart(4, "0");
}

function hexPlaceholder(reset, width) {
  return (reset ?? 0).toString(16).padStart(hexDigits(width), "0");
}

// Register-level raw values come back sign-decoded (Register.to_signed,
// see main.py) - convert back to the unsigned bit pattern before
// formatting as hex, since "raw hex" should always be the plain bit
// pattern, never a negative decimal-looking thing with a minus sign.
function toUnsigned(value, width) {
  return value < 0 ? value + Math.pow(2, width) : value;
}

function rowClass(idx) {
  return idx % 2 === 1 ? "reg-row-alt" : "";
}

function displayRegisterValue(reg) {
  const entry = values.value[reg.name];
  if (!entry || entry.value === null || entry.value === undefined) {
    // composite register in typed mode has no value of its own - see each field row instead
    return mode.value === "typed" && reg.fields.length > 0 ? "—" : (entry ? String(entry.value) : "—");
  }
  if (mode.value === "raw") {
    return "0x" + toUnsigned(entry.value, reg.width).toString(16).padStart(hexDigits(reg.width), "0");
  }
  return String(entry.value);
}

function displayFieldValue(reg, field) {
  const entry = values.value[reg.name];
  const value = entry?.fields?.[field.name];
  if (value === null || value === undefined) return "—";
  return String(value);
}

async function refresh() {
  if (!props.moduleName || !moduleExists.value) return;
  valuesLoading.value = true;
  valuesError.value = null;
  try {
    const raw = mode.value === "raw";
    const data = await api.get(`/api/reg/${props.moduleName}?raw=${raw}`);
    values.value = data.registers;
  } catch (err) {
    valuesError.value = err;
  } finally {
    valuesLoading.value = false;
  }
}

async function writeRegister(reg) {
  const raw = mode.value === "raw";
  let value = inputs[reg.name];
  if (raw) {
    if (value === undefined || value === null || value === "") return;
    value = parseInt(value, 16);
    if (Number.isNaN(value)) return;
  } else if (value === undefined || value === null || value === "") {
    return;
  }
  writing[reg.name] = true;
  try {
    await api.put(`/api/reg/${props.moduleName}/name/${reg.name}?raw=${raw}`, { value });
    await refresh();
  } catch (err) {
    valuesError.value = err;
  } finally {
    writing[reg.name] = false;
  }
}

async function writeField(reg, field) {
  const key = reg.name + "." + field.name;
  const value = fieldInputs[key];
  if (value === undefined || value === null || value === "") return;
  fieldWriting[key] = true;
  try {
    // Field writes are only reachable in typed mode (raw mode collapses
    // fields into the single register row) - always ?raw=false here.
    await api.put(`/api/reg/${props.moduleName}/name/${reg.name}?raw=false`, { fields: { [field.name]: value } });
    await refresh();
  } catch (err) {
    valuesError.value = err;
  } finally {
    fieldWriting[key] = false;
  }
}

// Re-fetch whenever the selected module or raw/typed mode changes, or once
// the schema itself has arrived for the first time.
watch(() => [props.moduleName, regmap.modules.value, mode.value], () => refresh(), { immediate: true });

// ...and whenever anyone else changes this module's registers (another
// client, a level-4 tab's own write, a future 3rd-party API caller) -
// this is what removes the need to manually hit the refresh button above
// just to see a change made elsewhere. See useRegisterSync.js/
// ws_broadcast.py for the full design.
useRegisterSync(() => props.moduleName, refresh);
</script>

<style scoped>
.reg-grid {
  display: grid;
  grid-template-columns: auto 1fr auto auto;
  row-gap: 0;
  font-size: 1em;
}
/* .reg-row needs to be a *real* box (not display:contents - that renders
   no box at all, so a background-color on it would be a no-op) while
   still lining its own cells up with .reg-grid's outer column tracks -
   `subgrid` does exactly that: .reg-row becomes one row-spanning item in
   the outer grid, and reuses its 4 column tracks internally instead of
   redeclaring them, so reg-offset/name/value/write still align across
   every row exactly as if they were direct siblings in one flat grid. */
.reg-row {
  display: grid;
  grid-column: 1 / -1;
  grid-template-columns: subgrid;
  align-items: center;
}
.reg-row-alt {
  background-color: rgba(255, 255, 255, 0.05);
}
.reg-field-row {
  font-size: 0.92em;
}
.reg-field-name {
  color: inherit;
}
.reg-offset,
.reg-name,
.reg-value,
.reg-write {
  padding: 6px 8px;
  white-space: nowrap;
}
.reg-write {
  display: flex;
  align-items: center;
  gap: 4px;
}
.reg-input {
  width: 110px;
}
.reg-desc {
  grid-column: 1 / -1;
  padding: 0 8px 8px 8px;
  white-space: normal;
}
</style>
