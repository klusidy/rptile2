<!--
  One register/field's "level 2" (typed) write control, picked by `type`:
  "number" is a plain numeric input (int or float - no client-side min/max
  enforcement, board-service saturates out-of-range values itself), "bool"
  is a checkbox, "select" is a dropdown over `enumOptions` (the option
  *names* from this module's regmap enum table - see RawRegisterTable's
  enumOptions helper). "Level 1" (raw/hex) is a separate plain q-input
  directly in RawRegisterTable.vue, not routed through here - hex isn't a
  type in the bool/select/number sense. Kept separate from
  RawRegisterTable.vue since the same picker is used for both
  whole-register and per-field rows.
-->
<template>
  <q-checkbox
    v-if="type === 'bool'"
    :model-value="Boolean(modelValue)"
    dense
    @update:model-value="(val) => emit('update:modelValue', val)"
  />
  <q-select
    v-else-if="type === 'select' && enumOptions && enumOptions.length"
    :model-value="modelValue"
    dense
    outlined
    class="reg-input"
    :options="enumOptions"
    @update:model-value="(val) => emit('update:modelValue', val)"
  />
  <q-input
    v-else
    :model-value="modelValue"
    dense
    outlined
    type="number"
    class="reg-input"
    @update:model-value="(val) => emit('update:modelValue', val === '' ? null : Number(val))"
  />
</template>

<script setup>
defineProps({
  modelValue: { type: [Number, String, Boolean], default: null },
  type: { type: String, default: "number" },
  enumOptions: { type: Array, default: null },
});
const emit = defineEmits(["update:modelValue"]);
</script>

<style scoped>
.reg-input {
  width: 110px;
}
</style>
