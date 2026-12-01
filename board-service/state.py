"""Shared infrastructure every module router needs - the single
RegmapIndex/RegisterAccess instances, plus the common 404/503-translation
helpers - promoted out of main.py (which used to build these itself) so
board-service/modules/*.py can import them without importing main.py and
risking a circular import (main.py is the one that imports each module's
router)."""
import enum
import os
import typing
from typing import Literal

from fastapi import HTTPException

import build_manifest
import persistence
import regmap
import uio_access
import ws_broadcast

# The build the board is running (build_manifest.py): its modules and register windows. A build that is
# missing or broken stops the service here with a message that says what to do.
MANIFEST = build_manifest.load()
BUILD_ID = MANIFEST["build"]["id"]
REGMAP_DIR = build_manifest.regmap_dir()

regmap_index = regmap.RegmapIndex(REGMAP_DIR)
# only the modules of this build (a regmap folder may hold more); their windows were written into the JSON
# by the packaging tool
for _name in [n for n in regmap_index.modules if n not in build_manifest.module_names(MANIFEST)]:
    del regmap_index.modules[_name]

# the router's selections mean something different in every build (the names behind its ports differ), so
# they are stored per build; every other module's registers are shared by all builds that contain it
persistence.configure(BUILD_ID, build_scoped=("router",))

# RPTILE2_MOCK_HW=1 swaps in an in-memory fake with no /dev/uioN at all -
# see mock_uio_access.py's own docstring for why this is opt-in-only, not
# auto-detected. Everything downstream (main.py, modules/*.py,
# registers.py) only ever goes through state.register_access, so no other
# file needs to know or care which one is in use.
if os.environ.get("RPTILE2_MOCK_HW") == "1":
    import mock_uio_access
    register_access = mock_uio_access.MockRegisterAccess(regmap_index)
else:
    register_access = uio_access.RegisterAccess(regmap_index)


def _on_write(module_name, offset, value):
    persistence.record_write(regmap_index, module_name, offset, value)
    ws_broadcast.record_write(module_name, offset, value)


register_access.on_write = _on_write

# Populated once by main.py (build_gui_manifests below) after
# MODULE_ROUTERS is built - empty until then, e.g. in a test that imports
# state.py directly without ever importing main.py.
ACTIONS_MANIFEST = {}
PROPERTIES_MANIFEST = {}


def module_or_404(module_name):
    try:
        return regmap_index.module(module_name)
    except regmap.ModuleNotFoundError:
        raise HTTPException(status_code=404, detail=f"unknown module '{module_name}'")


def register_or_404(module_name, register_name):
    try:
        return regmap_index.register_by_name(module_name, register_name)
    except regmap.ModuleNotFoundError:
        raise HTTPException(status_code=404, detail=f"unknown module '{module_name}'")
    except regmap.RegisterNotFoundError:
        raise HTTPException(status_code=404,
                             detail=f"unknown register '{register_name}' on module '{module_name}'")


def run_hardware_op(op):
    """uio_access talks to real /dev/uioN devices - anything that can go
    wrong there (missing overlay, permissions, no such board) should come
    back as a clean 503, not a stack trace."""
    try:
        return op()
    except uio_access.UioDeviceNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


def field_dict(reg, raw_value, raw=True):
    """`raw` - see main.py's read_named_register: raw=true returns each
    field's bare extracted int (today's exact original behavior); raw=false
    decodes each field through its own type (bool/select/number)."""
    if raw:
        return {f.name: f.extract(raw_value) for f in reg.fields}
    return {f.name: f.to_python(f.extract(raw_value)) for f in reg.fields}


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


# Shared channel type for every module's endpoint signatures (asg.py,
# io.py, ...) - beyond documentation, this is what lets the GUI render a
# select instead of free text for `channel` params (see state.py's
# _arg_choices, which Literal-typed args are introspected through) and lets
# FastAPI itself reject a bad channel with a normal 422 before the request
# body even reaches channel_or_400 below.
Channel = Literal["a", "b"]


def channel_or_400(channel: str):
    if channel not in ("a", "b"):
        raise HTTPException(status_code=400, detail="channel must be 'a' or 'b'")
    return channel


def _arg_type_hint(annotation):
    """Collapses a Pydantic field annotation (e.g. `float | None`,
    `list[int]`) down to one of a handful of simple categories the GUI can
    pick an input widget from - it doesn't need the exact Python type, just
    enough to choose a number/checkbox/text/array control."""
    origin = typing.get_origin(annotation)
    if origin in (list, tuple, set):
        return "array"
    args = typing.get_args(annotation)
    candidates = [a for a in args if a is not type(None)] if args else [annotation]
    base = candidates[0] if candidates else annotation
    if base is bool:
        return "boolean"
    if base in (int, float):
        return "number"
    return "string"


def _arg_choices(annotation):
    """Returns the closed set of allowed values if `annotation` is a
    `Literal[...]` (optionally wrapped in `X | None`, e.g. state.Channel's
    own `Literal["a", "b"]`) or an `enum.Enum` subclass, else None - lets
    the GUI render a select instead of a free-text input for exactly the
    params that already have a fixed set of valid values server-side
    (state.Channel, asg.py's WaveType), rather than duplicating that set a
    second time in frontend code."""
    if typing.get_origin(annotation) is Literal:
        return list(typing.get_args(annotation))
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return [e.value for e in annotation]
    for arg in typing.get_args(annotation):
        if arg is type(None):
            continue
        choices = _arg_choices(arg)
        if choices is not None:
            return choices
    return None


def _route_path_param_args(route):
    # Path params (e.g. every asg action's `channel`) first, so they appear
    # before body args and ActionsPanel.vue's own path-vs-body split (it
    # re-derives which `args` entries are path params by matching {name} in
    # the path string itself) has something to find - omitting these left
    # every path-parameterized action silently unusable through the GUI
    # (the {channel} placeholder was sent to the server literally,
    # un-substituted).
    return [
        {
            "name": p.name,
            "type": _arg_type_hint(p.field_info.annotation),
            "choices": _arg_choices(p.field_info.annotation),
            "required": p.field_info.is_required(),
            "default": None if p.field_info.is_required() else p.field_info.default,
        }
        for p in route.dependant.path_params
    ]


def _route_body_field_args(route, field_meta=None):
    field_meta = field_meta or {}
    args = []
    for body_param in route.dependant.body_params:
        model = body_param.field_info.annotation
        for field_name, model_field in model.model_fields.items():
            entry = {
                "name": field_name,
                "type": _arg_type_hint(model_field.annotation),
                "choices": _arg_choices(model_field.annotation),
                "required": model_field.is_required(),
                "default": None if model_field.is_required() else model_field.default,
            }
            if field_name in field_meta:
                entry["doc"] = field_meta[field_name].get("doc", "")
                entry["unit"] = field_meta[field_name].get("unit")
            args.append(entry)
    return args


def build_gui_manifests(routers):
    """Collects every @gui_action- and @gui_property-tagged endpoint
    (gui_action.py) across the given APIRouter objects into the two
    manifests GET /api/modules extends its response with:

      actions:    {module_name: [ {method, path, label, doc, args}, ... ]}
      properties: {module_name: [ {get_path, set_path, set_method,
                                    path_params, fields}, ... ]}

    for the GUI's Functions panel and Properties table respectively.

    Walks each router's OWN .routes directly rather than the app's routes
    post-include_router - the FastAPI version here wraps included routers in
    an internal structure (_IncludedRouter/effective_candidates) meant for
    request matching, not introspection, so this reads the stable, original
    APIRoute objects instead. Called once by main.py after building
    MODULE_ROUTERS, not per-request."""
    actions = {}
    properties = {}
    for module_router in routers:
        module_name = module_router.tags[0] if module_router.tags else None
        for route in module_router.routes:
            # Websocket routes (APIWebSocketRoute) carry neither tag and
            # have no .methods at all - skip before touching it.
            if not hasattr(route, "methods"):
                continue

            action_meta = getattr(route.endpoint, "_gui_action", None)
            if action_meta is not None:
                args = _route_path_param_args(route) + _route_body_field_args(route)
                actions.setdefault(module_name, []).append({
                    "method": next(m for m in route.methods if m != "HEAD"),
                    "path": route.path,
                    "label": action_meta["label"],
                    "doc": action_meta["doc"],
                    "args": args,
                })

            property_meta = getattr(route.endpoint, "_gui_property", None)
            if property_meta is not None:
                # The setter (this route) is the one tagged; the readback
                # endpoint is its sibling GET at the exact same path - see
                # gui_property's docstring for why that's enough to find it
                # without a second explicit declaration.
                get_route = next(
                    r for r in module_router.routes if r.path == route.path and "GET" in r.methods
                )
                properties.setdefault(module_name, []).append({
                    "get_path": get_route.path,
                    "set_path": route.path,
                    "set_method": next(m for m in route.methods if m != "HEAD"),
                    "path_params": _route_path_param_args(route),
                    "fields": _route_body_field_args(route, property_meta["fields"]),
                })
    return actions, properties
