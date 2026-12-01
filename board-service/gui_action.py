"""Marks a "level 3" composite endpoint (modules/*.py) as one the GUI should
render as a button/form - the lightweight alternative to a full Device/
api_command dispatch layer (see Plan.md): tags the function object only, no
wrapping, so it doesn't disturb FastAPI's own signature introspection.
state.py walks app.routes after every module router is included and collects
the routes whose endpoint carries this metadata into a manifest exposed via
GET /api/modules.
"""


def gui_action(label=None, *, doc=None):
    def decorator(fn):
        fn._gui_action = {
            "label": label or fn.__name__.replace("_", " ").title(),
            "doc": doc or (fn.__doc__ or "").strip(),
        }
        return fn

    return decorator


def gui_property(fields):
    """Marks a composite setter (modules/*.py, e.g. set_asg_config) as the
    write side of one or more "level 3" properties for the GUI's properties
    table - individually editable name/current-value rows, as opposed to
    gui_action's one-shot button+form. `fields` maps each of the setter's
    body-model field names to either a short human doc string, or a
    {"doc": ..., "unit": ...} dict when the field also has a physical unit
    the GUI should show as an input suffix (e.g. "Hz", "counts") - a bare
    string is shorthand for {"doc": that string} (no unit). Unlike
    gui_action's single `doc`, this is one entry per field - the properties
    table shows it per row, not per group.

    Only the setter needs tagging: state.py's manifest builder finds the
    sibling GET route at the exact same path (module + path both match,
    method doesn't) to know where to read current values from - reusing the
    existing get_asg_config-style readback endpoint rather than requiring a
    second declaration. Field types (and, for a Literal/Enum-typed field, its
    closed set of choices - the properties table renders those as a select
    instead of free text) come from the setter's own Pydantic body model,
    the same introspection gui_action's `args` already uses.

    A route can carry both @gui_action and @gui_property at once, but
    usually shouldn't - once a setter's fields are exposed as individually-
    editable property rows, a redundant "apply all of these at once" action
    card just duplicates the same controls. See asg.py/io.py's config
    setters, which dropped @gui_action when they gained @gui_property."""

    def decorator(fn):
        fn._gui_property = {
            "fields": {name: (v if isinstance(v, dict) else {"doc": v}) for name, v in fields.items()}
        }
        return fn

    return decorator
