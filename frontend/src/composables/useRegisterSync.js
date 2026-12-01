/**
 * One shared WebSocket connection to board-service's /ws/registers -
 * broadcasts {module: name} whenever any client (this SPA's own writes,
 * the raw register drawer, or a future 3rd-party client hitting the same
 * REST API) changes a register in that module. See ws_broadcast.py for
 * the full design: this is an invalidation signal, not a data channel -
 * `onModuleChanged` below just tells a component *when* to re-run its own
 * existing fetch logic, it doesn't carry the new value itself.
 *
 * Singleton connection (module scope, like useRegmap.js/
 * useWaveformLibrary.js) - every component sharing one socket instead of
 * one each. Auto-reconnects with backoff if the connection drops (e.g.
 * board-service restarting mid-session).
 */
import { onBeforeUnmount, reactive, toValue, watch } from "vue";

const changeTick = reactive({});  // module name -> incrementing counter
let ws = null;
let reconnectDelayMs = 1000;
let reconnectTimer = null;

function connect() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws/registers`);
  ws.onmessage = (event) => {
    let msg;
    try {
      msg = JSON.parse(event.data);
    } catch {
      return;
    }
    if (msg.module) changeTick[msg.module] = (changeTick[msg.module] ?? 0) + 1;
  };
  ws.onopen = () => {
    reconnectDelayMs = 1000;
  };
  ws.onclose = () => {
    reconnectTimer = setTimeout(connect, reconnectDelayMs);
    reconnectDelayMs = Math.min(reconnectDelayMs * 2, 15000);
  };
}
connect();

/**
 * Calls `onChange` whenever `moduleName`'s registers change anywhere -
 * typically the same refetch function the component already runs on
 * mount. `moduleName` may be a plain string, a ref, or a getter (App.vue's
 * raw-register drawer is one shared component instance whose module-name
 * prop changes reactively as the user switches tabs, unlike everything
 * else here which has a fixed module for its whole lifetime) - `toValue`
 * normalizes all three, and using it *inside* the watched getter is what
 * lets switching modules re-target the watch rather than staying stuck on
 * whichever module was current when useRegisterSync was first called.
 * Unsubscribes automatically on unmount.
 */
export function useRegisterSync(moduleName, onChange) {
  const stop = watch(
    () => changeTick[toValue(moduleName)],
    (val, oldVal) => {
      if (val !== undefined && val !== oldVal) onChange();
    },
  );
  onBeforeUnmount(stop);
}
