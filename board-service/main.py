"""rptile2 board service - FastAPI app running on the RedPitaya board itself.

Assembles the generic regmap-driven register endpoints (below - these work
uniformly off regmap JSON for every module and must stay generic, not move
into a per-module file) with each module's own higher-level API router
(board-service/modules/*.py). Adding a new module means adding one file to
modules/ and list it (with `api`) in the build's manifest - see build_manifest.py and
modules/__init__.py.

Serves the built frontend SPA (frontend/, built via
frontend/build_and_stage.ps1 into board-service/static/) as a static
site, if present - absent in a plain dev checkout, e.g. under TestClient,
which is fine, only /api/... is needed for backend-only testing.
"""
import os

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import calib
import persistence
import state
import ws_broadcast
import build_manifest

app = FastAPI(title="rptile2 board service")


@app.middleware("http")
async def flush_persisted_state(request, call_next):
    """Persisted register writes (persistence.py) and the register-change
    WS broadcast (ws_broadcast.py) are both batched per request, not per
    register write - one register-write endpoint call can mean thousands
    of individual write_offset calls (e.g. ASG's waveform-table upload),
    which would otherwise mean thousands of disk writes/WS messages."""
    response = await call_next(request)
    persistence.flush()
    await ws_broadcast.flush()
    return response


@app.get("/api/ping")
def ping():
    return {"status": "ok", "service": "rptile2-board-service"}


class UiSetting(BaseModel):
    value: object = None


@app.get("/api/ui-settings/{key}")
def get_ui_setting(key: str):
    """GUI settings that are not hardware registers (the scope's sampling frequency, ...), kept on the
    board with the other persisted state so they survive a reload of the page, another browser and a
    reboot. `value` is null when nothing was saved."""
    return {"key": key, "value": persistence.get_blob(f"ui.{key}")}


@app.put("/api/ui-settings/{key}")
def put_ui_setting(key: str, body: UiSetting):
    persistence.set_blob(f"ui.{key}", body.value)
    return {"key": key, "value": body.value}


@app.websocket("/ws/registers")
async def register_changes_ws(websocket: WebSocket):
    """Broadcasts {"module": name} once per HTTP request that touched that
    module's registers - see ws_broadcast.py for the full design rationale
    (an invalidation signal, not a data channel: consumers refetch via
    their own existing GET endpoints, they don't trust a value carried on
    this socket). The client doesn't need to send anything; the receive
    loop below exists only to detect disconnect."""
    await websocket.accept()
    ws_broadcast.register(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        ws_broadcast.unregister(websocket)


def _bitstream_tag():
    """housekeeping.build_tag as an int, None when it cannot be read (older bitstream, mock backend)."""
    try:
        from generated.housekeeping import regs as housekeeping_regs
        return int(housekeeping_regs.build_tag)
    except Exception:
        return None


@app.get("/api/build")
def get_build():
    """What this board is running: the build (id, title, version, ...) and its manifest - modules with their
    regions and windows, and the router blocks of the tile modules. The GUI builds its tabs and the
    router picture from this."""
    tag = _bitstream_tag()
    manifest_tag = state.MANIFEST["build"].get("tag")
    return {
        **build_manifest.summary(state.MANIFEST),
        # the tag the FPGA reports (housekeeping build_tag) against the one of the loaded manifest: False means the
        # bitstream in the FPGA is not the one this build folder belongs to; None = cannot tell (a bitstream or
        # manifest without a tag, no hardware)
        "bitstream_tag": None if tag is None else f"0x{tag:08X}",
        "bitstream_matches": None if (not tag or not manifest_tag) else tag == int(manifest_tag, 16),
        "manifest": state.MANIFEST,
    }


@app.get("/api/modules")
def list_modules():
    """Static discovery from the regmap JSON, not live device-tree
    introspection - see BoardService_Architecture.md's "Register-map-driven
    endpoints" section for why that's an acceptable simplification today.
    This is also the GUI's schema source for the raw-register-table
    component - offset/name/access/width/signed/reset/description/fields
    (each carrying its own type/format/enum now, so the GUI can render a
    typed control instead of only ever showing hex - see main.py's `raw=`
    query param below), plus this module's enum option tables and its
    @gui_action-tagged "level 3" actions (state.ACTIONS_MANIFEST) and
    @gui_property-tagged properties (state.PROPERTIES_MANIFEST) for the
    Functions panel and Properties table - straight from the TOML-generated
    JSON and the FastAPI routers themselves, no separate GUI-side schema
    needed."""
    return {
        name: {
            "window": module.window,
            "base_address": module.base_address,
            "description": module.description,
            "enums": module.enums,
            "actions": state.ACTIONS_MANIFEST.get(name, []),
            "properties": state.PROPERTIES_MANIFEST.get(name, []),
            "registers": [
                {
                    "name": reg.name,
                    "offset": reg.offset,
                    "access": reg.access,
                    "width": reg.width,
                    "signed": reg.signed,
                    "reset": reg.reset,
                    "description": reg.description,
                    "type": reg.type,
                    "format": reg.format,
                    "enum": reg.enum,
                    "fields": [
                        {
                            "name": f.name,
                            "bits": [f.bits_hi, f.bits_lo],
                            "description": f.description,
                            "type": f.type,
                            "format": f.format,
                            "enum": f.enum,
                        }
                        for f in reg.fields
                    ],
                }
                for reg in module.registers.values()
            ],
        }
        for name, module in state.regmap_index.modules.items()
    }


def _read_all_registers(module_name, raw=True):
    module = state.module_or_404(module_name)
    result = {}
    for reg in module.registers.values():
        raw_value = state.run_hardware_op(lambda reg=reg: state.register_access.read_offset(module_name, reg.offset))
        result[reg.name] = {
            "offset": reg.offset,
            "value": reg.to_signed(raw_value) if raw else (None if reg.fields else reg.to_python(raw_value)),
            "fields": state.field_dict(reg, raw_value, raw=raw) if reg.fields else None,
        }
    return result


@app.get("/api/reg/{module_name}")
def read_all_registers(module_name: str, raw: bool = True):
    """Bulk read - every register in one module in a single round trip, for
    rendering a whole module's tab in the web UI without N separate
    requests. Same {value, fields} shape as the single-register endpoints
    below, keyed by register name. `raw` - see read_named_register."""
    return {"module": module_name, "registers": _read_all_registers(module_name, raw=raw)}


class RegisterWrite(BaseModel):
    value: int


@app.get("/api/reg/{module_name}/offset/{offset}")
def read_offset(module_name: str, offset: int):
    """Generic raw access by numeric byte offset - works for every module
    and every register (named or not) from day one."""
    state.module_or_404(module_name)
    value = state.run_hardware_op(lambda: state.register_access.read_offset(module_name, offset))
    return {"module": module_name, "offset": offset, "value": value}


@app.put("/api/reg/{module_name}/offset/{offset}")
def write_offset(module_name: str, offset: int, body: RegisterWrite):
    state.module_or_404(module_name)
    state.run_hardware_op(lambda: state.register_access.write_offset(module_name, offset, body.value))
    return {"module": module_name, "offset": offset, "value": body.value}


class FieldWrite(BaseModel):
    # int | float | bool | str so this same body shape works for both
    # raw=true (bare int) and raw=false (this register's/field's own typed
    # representation - a float for "number", a bool for "bool", an enum
    # option name for "select").
    value: int | float | bool | str | None = None
    fields: dict[str, int | float | bool | str] | None = None


@app.get("/api/reg/{module_name}/name/{register_name}")
def read_named_register(module_name: str, register_name: str, raw: bool = True):
    """Same access, addressed by the register's own name from the regmap
    JSON - decodes bitfields (if any) alongside the raw value.

    `raw` (default True, today's exact behavior) selects which
    representation `value`/`fields` are in: raw=true is the sign-decoded-
    only int (Register.to_signed, unchanged from before this existed);
    raw=false runs it through the register's/each field's own type (bool/
    select/number) via Register.to_python/BitField.to_python - the
    "level 1 vs level 2" toggle the GUI's raw-register table uses."""
    module, reg = state.register_or_404(module_name, register_name)
    raw_value = state.run_hardware_op(lambda: state.register_access.read_offset(module_name, reg.offset))
    return {
        "module": module_name,
        "register": register_name,
        "offset": reg.offset,
        "value": reg.to_signed(raw_value) if raw else (None if reg.fields else reg.to_python(raw_value)),
        "fields": state.field_dict(reg, raw_value, raw=raw) if reg.fields else None,
    }


@app.put("/api/reg/{module_name}/name/{register_name}")
def write_named_register(module_name: str, register_name: str, body: FieldWrite, raw: bool = True):
    """Body is either {"value": N} (whole-register write) or
    {"fields": {"field_name": N, ...}} (read-modify-write of just those
    bitfields, leaving the rest of the register untouched) - not both.
    `raw` (default True) selects whether `value`/each field value in the
    body is a bare int or this register's/field's typed representation
    (float/bool/enum-name-string) - see read_named_register above."""
    module, reg = state.register_or_404(module_name, register_name)
    if body.value is not None and body.fields is not None:
        raise HTTPException(status_code=400, detail="specify either 'value' or 'fields', not both")
    if body.value is None and body.fields is None:
        raise HTTPException(status_code=400, detail="specify 'value' or 'fields'")

    if body.value is not None:
        raw_value = reg.from_signed(body.value) if raw else reg.from_python(body.value)
    else:
        raw_value = state.run_hardware_op(lambda: state.register_access.read_offset(module_name, reg.offset))
        field_by_name = {f.name: f for f in reg.fields}
        for name, field_value in body.fields.items():
            if name not in field_by_name:
                raise HTTPException(status_code=400,
                                     detail=f"unknown field '{name}' on register '{register_name}'")
            bit_field = field_by_name[name]
            raw_value = bit_field.insert(raw_value, field_value if raw else bit_field.from_python(field_value))

    state.run_hardware_op(lambda: state.register_access.write_offset(module_name, reg.offset, raw_value))
    return {
        "module": module_name,
        "register": register_name,
        "offset": reg.offset,
        "value": raw_value if raw else (None if reg.fields else reg.to_python(raw_value)),
        "fields": state.field_dict(reg, raw_value, raw=raw) if reg.fields else None,
    }


########################################################################
# Per-module higher-level API routers (board-service/modules/*.py).
# A module without a file here has no convenience logic to extract yet
# (bitstream-switching stays installer-owned). Its GUI tab works purely off the
# generic endpoints above - a module can start as "just the raw register
# table" and grow a dedicated file here later with no restructuring.
#
# mixer/iq (the old modulator/lock-in modules) were removed from the FPGA
# design entirely. PID and iqd were replaced by the linearizer (lin) and the
# damper in the cold-damping build (Plan.md decisions #46-#51); their module
# files, regmaps and generated classes are gone from this directory.
########################################################################

# The modules with an API of their own are the ones the build's manifest lists (build_manifest.py): a
# module that is not in this build has no endpoints at all.
MODULE_ROUTERS = build_manifest.api_modules(state.MANIFEST)
for _module in MODULE_ROUTERS:
    app.include_router(_module.router)

# Built once at startup (not per-request) from the routers' own .routes -
# see state.build_gui_manifests's docstring for why this reads the
# original APIRouter objects rather than app.routes after include_router.
state.ACTIONS_MANIFEST, state.PROPERTIES_MANIFEST = state.build_gui_manifests(
    [m.router for m in MODULE_ROUTERS]
)

# Factory calibration (calib.py) first, establishing the real per-board
# gain_a/offset_a/gain_b/offset_b baseline in place of the power-on
# defaults - then persistence.apply_all (below) replays whatever was
# explicitly persisted, which should win over a calibration default if the
# two ever disagree (e.g. a deliberately-saved custom offset). A no-op
# off-hardware (e.g. local dev, no EEPROM/UIO present) - see
# apply_calibration's own docstring.
calib.apply_calibration()

# Replays whatever register values were persisted (persistence.py) from
# before the last power-down back onto hardware - a no-op off-hardware
# (e.g. local dev), see apply_all's own docstring.
persistence.apply_all(state.regmap_index, state.register_access)

# Then what is not a register: the ASG waveform tables (and the "always on"
# start) and the linearizer's correction table, see persistence.register_restorer.
persistence.restore_all()


########################################################################
# Static frontend (frontend/, built via frontend/build_and_stage.ps1 into
# static/ below) - mounted last, after every /api/... route above, so it
# can never shadow one. Guarded on the directory actually existing so a
# plain dev checkout (no frontend built) still runs fine, e.g. under
# TestClient for backend-only testing.
########################################################################

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="spa")
