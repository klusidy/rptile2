"""Persists RW register writes across power cycles (Plan.md). A register
only survives a reboot if its own regmap entry sets `persist = true`
(opt-in, not every RW register) - some RW registers are self-clearing/
pulse bits (e.g. housekeeping.ctrl's soft_reset, asg.ctrl's rst_a/rst_b)
where replaying the last-written value on boot would be actively harmful,
not just redundant, so the safe default for an unannotated register is to
never persist it.

Wiring (see state.py/main.py, not here - this module knows nothing about
FastAPI or uio_access):
  - state.py sets uio_access.RegisterAccess.on_write to call record_write
    after every successful hardware write.
  - main.py calls flush() once per HTTP request (a middleware) - not per
    write, so e.g. ASG's waveform-table upload (thousands of individual
    write_offset calls in one request) still only costs one disk write.
  - main.py calls apply_all() once at startup, replaying the persisted
    state back onto hardware.
"""
import json
import os
import threading

import regmap
import uio_access

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "persisted_registers.json")

_lock = threading.Lock()
_state = {}  # module_name -> {str(offset): value}   (build-scoped modules: "module@build_id")
_dirty = False
_loaded = False
_build_id = None
_build_scoped = ()


def configure(build_id, build_scoped=()):
    """Called once by state.py before anything is read or written. Modules in `build_scoped` are stored
    under "<module>@<build id>" instead of their plain name, so a build never replays another build's
    values (their offsets mean the same, their names behind them do not)."""
    global _build_id, _build_scoped
    _build_id = build_id
    _build_scoped = tuple(build_scoped)


def _key(module_name):
    return f"{module_name}@{_build_id}" if module_name in _build_scoped and _build_id else module_name


def _load():
    global _state, _loaded
    _loaded = True
    if not os.path.isfile(STATE_FILE):
        return
    try:
        with open(STATE_FILE) as f:
            _state = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"persistence: failed to load {STATE_FILE}, starting empty: {e}")
        _state = {}
    # a file from before builds existed: the plain entry of a build-scoped module belongs to this build
    for module_name in _build_scoped:
        if module_name in _state and _key(module_name) not in _state:
            _state[_key(module_name)] = _state.pop(module_name)
            print(f"persistence: '{module_name}' settings adopted by build '{_build_id}'")


def record_write(regmap_index, module_name, offset, value):
    """Called from RegisterAccess.write_offset (see state.py) after every
    successful hardware write. Silently ignores offsets with no regmap
    entry at all (e.g. ASG's raw waveform-table memory window isn't a
    register) and registers that don't opt into persist=true."""
    global _dirty
    try:
        _, reg = regmap_index.register_by_offset(module_name, offset)
    except regmap.RegisterNotFoundError:
        return
    if not reg.persist:
        return
    with _lock:
        _state.setdefault(_key(module_name), {})[str(offset)] = value
        _dirty = True


def persisted_offsets(module_name):
    """Offsets (ints) of the module's registers that have a persisted value, i.e.
    that were written at least once (used to seed defaults only where the user
    never chose anything)."""
    with _lock:
        if not _loaded:
            _load()
        return {int(o) for o in _state.get(_key(module_name), {})}


def _write_atomic(path, data, **dump_args):
    tmp_path = path + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f, **dump_args)
    os.replace(tmp_path, path)


def flush():
    """Writes the in-memory state (registers and blobs) to disk if anything
    changed since the last flush. Atomic (temp file + os.replace) so a crash
    mid-write can't corrupt the real file."""
    global _dirty, _blobs_dirty
    with _lock:
        if _dirty:
            _write_atomic(STATE_FILE, _state, indent=2)
            _dirty = False
        if _blobs_dirty:
            _write_atomic(BLOB_FILE, _blobs)
            _blobs_dirty = False


########################################################################
# Blobs and restorers - for state that is NOT a register: the ASG's waveform
# tables and the linearizer's correction table live in memory windows
# (written word by word, no regmap entry), so record_write never sees them
# and, unlike registers, they are lost when the FPGA is reprogrammed at boot.
# A module stores a small description of what it loaded (a table's raw words,
# or which built-in shape / library entry went into the ASG table) with
# set_blob, and registers a restorer that writes it back to the hardware
# after the registers have been replayed. Blobs live in their own file so
# apply_all's "module -> register" state is not mixed with free-form data.
########################################################################

BLOB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "persisted_blobs.json")

_blobs = {}
_blobs_dirty = False
_blobs_loaded = False
_restorers = []


def _load_blobs():
    global _blobs, _blobs_loaded
    _blobs_loaded = True
    if not os.path.isfile(BLOB_FILE):
        return
    try:
        with open(BLOB_FILE) as f:
            _blobs = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"persistence: failed to load {BLOB_FILE}, starting empty: {e}")
        _blobs = {}


def get_blob(key, default=None):
    with _lock:
        if not _blobs_loaded:
            _load_blobs()
        return _blobs.get(key, default)


def set_blob(key, value):
    """JSON-serialisable value; None removes the entry. Written to disk by the
    next flush() (once per HTTP request, see main.py)."""
    global _blobs_dirty
    with _lock:
        if not _blobs_loaded:
            _load_blobs()
        if value is None:
            if key not in _blobs:
                return
            del _blobs[key]
        else:
            _blobs[key] = value
        _blobs_dirty = True


def register_restorer(fn):
    """fn(log) is called once at startup by restore_all, after apply_all. It
    should write the module's blobs back to the hardware and skip the work
    when the hardware already holds them (a service restart without a reboot
    leaves the FPGA as it was; rewriting a running ASG table would glitch
    its output)."""
    _restorers.append(fn)


def restore_all(log=print):
    for fn in _restorers:
        try:
            fn(log)
        except uio_access.UioDeviceNotFoundError:
            return  # no hardware at all (local dev) - nothing to restore onto
        except Exception as e:
            log(f"persistence: restorer {getattr(fn, '__module__', '?')}.{fn.__name__} failed: {e}")


def apply_all(regmap_index, register_access, log=print):
    """Called once at startup. Re-validates every saved entry against the
    CURRENT regmap (offset still exists, persist flag still true) before
    replaying it - an entry left over from a since-changed schema is
    skipped, never blindly trusted, and actively pruned from _state (see
    below) rather than left to be silently skipped again forever. Restores
    modules in a fixed order (router last, since it's what starts feeding
    live signals through whatever else is already configured - a minor
    correctness nicety, not a hard requirement, since these all land
    within milliseconds of each other at startup anyway). Stops entirely
    on the first UioDeviceNotFoundError (no hardware at all, e.g. local
    dev) rather than logging the same failure once per register."""
    if not _loaded:
        _load()
    if not _state:
        return

    global _dirty
    # another build's entries ("router@other") are left alone, neither replayed nor pruned
    entries = [k for k in _state if "@" not in k or k.endswith(f"@{_build_id}")]
    module_order = sorted(entries, key=lambda k: (k.split("@")[0] == "router", k))
    for entry_key in module_order:
        module_name = entry_key.split("@")[0]
        stale_offsets = []
        for offset_str, value in _state[entry_key].items():
            offset = int(offset_str)
            try:
                _, reg = regmap_index.register_by_offset(module_name, offset)
            except (regmap.RegisterNotFoundError, regmap.ModuleNotFoundError):
                # A whole module can disappear from the current regmap the
                # same way one register can (e.g. a module rename) -
                # register_by_offset raises ModuleNotFoundError for that
                # case specifically, RegisterNotFoundError only covers a
                # register vanishing within a module that still exists.
                # Both mean the same thing here: a leftover entry from a
                # since-changed schema. Pruned below (not just skipped) so
                # a stale module's entries don't sit in this file forever -
                # relying solely on a since-removed regmap file to make
                # them inert was exactly what let old asg/iq persisted
                # values silently replay onto the unrelated asg2/iqd
                # hardware that later reused their same `window` slot.
                stale_offsets.append(offset_str)
                continue
            if not reg.persist:
                continue
            try:
                register_access.write_offset(module_name, offset, value)
            except uio_access.UioDeviceNotFoundError:
                return
            except Exception as e:
                log(f"persistence: failed to restore {module_name}+0x{offset:x}: {e}")

        if stale_offsets:
            with _lock:
                for offset_str in stale_offsets:
                    _state[entry_key].pop(offset_str, None)
                if not _state[entry_key]:
                    del _state[entry_key]
                _dirty = True
            log(f"persistence: pruned {len(stale_offsets)} stale entr{'y' if len(stale_offsets) == 1 else 'ies'} "
                f"for module '{module_name}' (no longer in the current regmap)")

    flush()
