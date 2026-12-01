"""Pushes a lightweight "module X changed" notification over WebSocket to
every connected client whenever a register write happens - the server side
of the register-synchronization gap found this session: level-4 GUI panels
(e.g. AsgChannelPanel.vue) only ever refetch on mount/tab-reactivation, so
a write from anywhere else (the raw register drawer, or a future 3rd-party
client hitting this same API) left them silently stale with no way to
notice short of navigating away and back.

Deliberately an *invalidation signal*, not a data channel: the broadcast
message only names which module changed, not the new value(s) - every
consumer already has its own authoritative GET-based fetch logic, so
re-deriving/duplicating decode logic on the wire would just be a second,
easier-to-drift source of truth. "Refetch when told to" over "trust what
arrived on the wire" - simpler, and correct regardless of who wrote it.

Wiring (see state.py/main.py, not here - same shape as persistence.py's
own wiring, which this deliberately mirrors):
  - state.py adds record_write to RegisterAccess.on_write, alongside
    persistence.record_write - unlike persistence, this fires for EVERY
    write regardless of the register's persist flag, since even a non-
    persisted register (event_ctrl, dma_ctrl) genuinely changing hardware
    state is exactly the kind of thing a GUI showing it should refresh
    for.
  - main.py's existing per-request middleware (same slot as
    persistence.flush()) calls flush() once per HTTP request - batched
    the same way persistence already batches thousands-of-writes-in-one-
    request down to one disk write, here down to one notification per
    touched module instead of one per individual write.
  - main.py's /ws/registers endpoint calls register()/unregister() around
    each connected client's lifetime.

Single-process, in-memory only (a plain Python set) - board-service has
exactly one process, so there's no need for a real pub/sub backend here.
"""
import threading

_lock = threading.Lock()
_dirty_modules = set()
_connections = set()


def record_write(module_name, offset, value):
    with _lock:
        _dirty_modules.add(module_name)


async def flush():
    """Called from an async context already (main.py's middleware runs on
    the event loop even though the sync endpoint it wraps may have run in
    a worker thread) - no thread-hop needed to reach the WS sends, unlike
    record_write above which can be called from either context."""
    with _lock:
        modules = list(_dirty_modules)
        _dirty_modules.clear()
    if not modules:
        return
    dead = []
    for ws in _connections:
        try:
            for module_name in modules:
                await ws.send_json({"module": module_name})
        except Exception:
            dead.append(ws)
    for ws in dead:
        _connections.discard(ws)


def register(websocket):
    _connections.add(websocket)


def unregister(websocket):
    _connections.discard(websocket)
