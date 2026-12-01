"""Descriptor-protocol register access - the "level 2" layer (see Plan.md):
one register or one field of a composite register, exposed as a plain class
attribute (`regs.amp_a = 0.8` instead of a manual read-offset/insert/write-
offset sequence). Not a class hierarchy per type (bool/select/number) - the
decode/encode logic already lives in regmap.py's Register/BitField, so this
is just a thin __get__/__set__ binding to state.register_access, used by the
generated board-service/generated/*.py per-module classes.

Hardware-error translation (uio_access.UioDeviceNotFoundError -> HTTP 503)
happens inside __get__/__set__ via state.run_hardware_op, so level-3 code in
modules/*.py never has to think about it - a plain attribute read/write is
enough.
"""
import state


def _field_by_name(reg, field_name):
    for f in reg.fields:
        if f.name == field_name:
            return f
    raise KeyError(f"no field '{field_name}' on register '{reg.name}'")


def encode_field_into(reg, field_name, raw_value, value):
    """Pure (no I/O): returns raw_value with field_name's bits replaced by
    the typed encoding of `value`. Shared by RegisterAttr.__set__ below and
    main.py's multi-field named-register PUT endpoint, so a batch write of
    several fields in one request still does exactly one read + one write
    while reusing the same per-field encode logic."""
    bit_field = _field_by_name(reg, field_name)
    return bit_field.insert(raw_value, bit_field.from_python(value))


def decode_field(reg, field_name, raw_value):
    """Pure (no I/O): decodes one field's typed value out of the register's
    already-read raw_value."""
    bit_field = _field_by_name(reg, field_name)
    return bit_field.to_python(bit_field.extract(raw_value))


class RegisterAttr:
    """Descriptor for one whole register (field_name=None) or one field of a
    composite register. `owner.attr` reads+decodes; `owner.attr = value`
    encodes+writes (read-modify-write when field_name is set, since other
    fields in the same register must be preserved)."""

    def __init__(self, module_name, register_name, field_name=None, doc=None):
        self.module_name = module_name
        self.register_name = register_name
        self.field_name = field_name
        self.__doc__ = doc

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        _, reg = state.regmap_index.register_by_name(self.module_name, self.register_name)
        raw_value = state.run_hardware_op(
            lambda: state.register_access.read_offset(self.module_name, reg.offset)
        )
        if self.field_name is None:
            return reg.to_python(raw_value)
        return decode_field(reg, self.field_name, raw_value)

    def __set__(self, obj, value):
        _, reg = state.regmap_index.register_by_name(self.module_name, self.register_name)
        if self.field_name is None:
            raw_value = reg.from_python(value)
            state.run_hardware_op(
                lambda: state.register_access.write_offset(self.module_name, reg.offset, raw_value)
            )
            return

        def read_modify_write():
            current = state.register_access.read_offset(self.module_name, reg.offset)
            updated = encode_field_into(reg, self.field_name, current, value)
            state.register_access.write_offset(self.module_name, reg.offset, updated)

        state.run_hardware_op(read_modify_write)
