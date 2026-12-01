<!--
  "Level 3" functions panel - one compact card per @gui_action-tagged
  endpoint (board-service/gui_action.py) for the given module, auto-built
  from /api/modules's `actions` list (name/doc/args, no per-module frontend
  code needed). Always rendered - see App.vue, which puts this directly
  below PropertiesTable.vue and a module's "level 4" hand-written tab
  component (AsgTab.vue etc.) when one exists (renders nothing itself if
  there are no actions - the raw-register drawer is still there either
  way).

  Cards are fixed-width (not sized off doc-text length - the doc wraps
  instead) so a row of cards lines up visually instead of scaling per-card;
  height is left to the browser's own flexbox row-stretch (all cards in the
  same wrapped row share the row's tallest card's height automatically,
  different rows are free to differ).
-->
<template>
  <div v-if="actions.length" class="q-mt-md">
    <div class="text-subtitle2 q-mb-sm">Functions</div>
    <div class="row q-gutter-sm items-stretch">
      <q-card v-for="action in actions" :key="actionKey(action)" flat bordered class="action-card">
        <q-card-section class="action-card__header">
          <div class="row items-start no-wrap q-gutter-x-sm">
            <div class="col">
              <div class="text-subtitle2">{{ action.label }}</div>
              <div v-if="action.doc" class="text-caption text-grey action-card__doc">{{ action.doc }}</div>
            </div>
            <q-btn
              dense
              unelevated
              color="secondary"
              label=" ▶ Run "
              :loading="actionRunning[actionKey(action)]"
              @click="runAction(action)"
            />
          </div>
        </q-card-section>

        <q-card-section v-if="action.args.length" class="action-card__body">
          <q-input
            v-for="arg in action.args"
            :key="arg.name"
            v-model="actionInputs[actionKey(action)][arg.name]"
            dense
            outlined
            class="q-mb-xs action-card__input"
            :type="arg.type === 'number' ? 'number' : 'text'"
            :label="arg.name + (arg.required ? ' *' : '')"
            :placeholder="arg.default !== null && arg.default !== undefined ? String(arg.default) : ''"
          />
        </q-card-section>

        <q-card-section v-if="actionErrors[actionKey(action)]" class="action-card__body q-pt-none">
          <q-banner dense class="bg-warning text-black">
            {{ actionErrors[actionKey(action)].message }}
          </q-banner>
        </q-card-section>
      </q-card>
    </div>
  </div>
</template>

<script setup>
import { computed, reactive, watch } from "vue";
import { useRegmap } from "../composables/useRegmap";
import { api } from "../api";

const props = defineProps({
  moduleName: { type: String, default: null },
});

const regmap = useRegmap();
const actions = computed(() => (props.moduleName && regmap.modules.value?.[props.moduleName]?.actions) ?? []);

function actionKey(action) {
  return action.method + " " + action.path;
}

const actionInputs = reactive({}); // "method path" -> {argName: value}
const actionRunning = reactive({});
const actionErrors = reactive({});

function pathParams(action) {
  return [...action.path.matchAll(/\{([^}]+)\}/g)].map((m) => m[1]);
}

async function runAction(action) {
  const key = actionKey(action);
  actionRunning[key] = true;
  actionErrors[key] = null;
  try {
    const inParams = new Set(pathParams(action));
    let path = action.path;
    const body = {};
    for (const arg of action.args) {
      const raw = (actionInputs[key] || {})[arg.name];
      const value = arg.type === "number" && raw !== undefined && raw !== "" ? Number(raw) : raw;
      if (inParams.has(arg.name)) {
        path = path.replace(`{${arg.name}}`, encodeURIComponent(value ?? ""));
      } else if (value !== undefined && value !== "") {
        body[arg.name] = value;
      }
    }
    if (action.method === "GET") {
      await api.get(path);
    } else {
      await api.post(path, body);
    }
  } catch (err) {
    actionErrors[key] = err;
  } finally {
    actionRunning[key] = false;
  }
}

watch(actions, (list) => {
  for (const action of list) {
    const key = actionKey(action);
    if (!actionInputs[key]) actionInputs[key] = {};
  }
}, { immediate: true });
</script>

<style scoped>
.action-card {
  width: 430px;
}

.action-card__header {
  padding-bottom: 8px;
}

.action-card__doc {
  white-space: normal;
  line-height: 1.25;
  margin-top: 2px;
}

.action-card__body {
  padding-top: 0;
}

.action-card__input :deep(.q-field__control) {
  height: 36px;
}

.action-card__input :deep(.q-field__label) {
  font-size: 0.85em;
}
</style>
