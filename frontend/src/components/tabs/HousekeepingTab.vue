<template>
  <div>
    <q-banner v-if="error" dense class="bg-warning text-black q-mb-md">
      {{ error.message }}
    </q-banner>

    <q-list v-else bordered separator class="q-mb-md" style="max-width: 500px">
      <q-item>
        <q-item-section><q-item-label caption>Version</q-item-label>
          <q-item-label>{{ info ? `${info.version.major}.${info.version.minor}.${info.version.patch}` : "—" }}</q-item-label>
        </q-item-section>
      </q-item>
      <q-item>
        <q-item-section><q-item-label caption>Git hash</q-item-label>
          <q-item-label class="text-mono">{{ info?.git_hash ?? "—" }}</q-item-label>
        </q-item-section>
      </q-item>
      <q-item>
        <q-item-section><q-item-label caption>Device DNA</q-item-label>
          <q-item-label class="text-mono">
            {{ info ? (info.dna_done ? info.dna : "reading…") : "—" }}
          </q-item-label>
        </q-item-section>
      </q-item>
      <q-item>
        <q-item-section><q-item-label caption>eFUSE</q-item-label>
          <q-item-label class="text-mono">{{ info ? "0x" + info.efuse.toString(16) : "—" }}</q-item-label>
        </q-item-section>
      </q-item>
    </q-list>

    <q-btn dense flat icon="refresh" label="Refresh" @click="load" />
  </div>
</template>

<script setup>
import { onActivated, onMounted, ref } from "vue";
import { api } from "../../api";
import { useRegisterSync } from "../../composables/useRegisterSync";

const info = ref(null);
const error = ref(null);

async function load() {
  error.value = null;
  try {
    info.value = await api.get("/api/housekeeping/info");
  } catch (err) {
    error.value = err;
  }
}

onMounted(load);
// keep-alive tab panels (App.vue) only mount once - without this, switching
// back to Housekeeping after leaving it never re-syncs with hardware.
onActivated(load);
// ...and immediately on any change from elsewhere (raw register drawer, the
// "Refresh Info" action itself, a future 3rd-party client) - see
// useRegisterSync.js/ws_broadcast.py.
useRegisterSync("housekeeping", load);
</script>
