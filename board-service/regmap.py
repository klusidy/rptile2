"""Loads and indexes the generated register-map JSON files (tools/regmap_gen.py
output, one per module - see prj/rptile2/regmap/README.md) so the rest of the
board service never hardcodes a module's address/register layout.

This is the single source of truth every register-access endpoint sits on:
generic {module, offset} access, named {module, register_name} access, and
the higher-level convenience wrappers (asg config, io calib, ...) all read
addresses/widths/reset values/field layouts from here rather than duplicating
them in Python.
"""
import json
import os
import re
from dataclasses import dataclass, field

WINDOW_BASE = 0x40000000
WINDOW_SIZE = 0x00100000

REGMAP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build", "regmap")

_FORMAT_RE = re.compile(r"^(U?)Q(\d+)\.(\d+)$")


@dataclass
class QFormat:
    """One parsed 'UQ<int>.<frac>'/'Q<int>.<frac>' number format (see
    tools/regmap_gen.py's own docstring for the notation) - the single place
    Q-format sign-extension/scaling math lives, shared by every 'number'
    typed register/field instead of being hand-rolled per module."""

    signed: bool
    int_bits: int
    frac_bits: int

    @classmethod
    def parse(cls, format_str):
        m = _FORMAT_RE.match(format_str)
        if not m:
            raise ValueError(f"invalid number format '{format_str}'")
        unsigned_prefix, int_bits, frac_bits = m.group(1), int(m.group(2)), int(m.group(3))
        return cls(signed=(unsigned_prefix == ""), int_bits=int_bits, frac_bits=frac_bits)

    @property
    def width(self):
        return self.int_bits + self.frac_bits

    @property
    def scale(self):
        return 1 << self.frac_bits

    def to_python(self, raw):
        if self.signed:
            # Mask to this format's own width first (2026-09-02 bugfix,
            # same root cause as Register.to_signed's identical fix - see
            # its own comment) - raw may be a full-32-bit already
            # sign-extended hardware word, not just this field's own width.
            raw &= (1 << self.width) - 1
            sign_bit = 1 << (self.width - 1)
            raw = (raw ^ sign_bit) - sign_bit if raw & sign_bit else raw
        return raw if self.frac_bits == 0 else raw / self.scale

    def from_python(self, value):
        """Saturates out-of-range values rather than silently wrapping
        (matches every hand-written register write in this codebase before
        this layer existed, e.g. asg.py's own state.clamp(...) calls on
        amplitude/offset/step) - a value too big to represent should clip
        to the representable extreme, not wrap around to something
        unrelated and possibly dangerous on real hardware."""
        scaled = round(value * self.scale)
        if self.signed:
            max_val, min_val = (1 << (self.width - 1)) - 1, -(1 << (self.width - 1))
        else:
            max_val, min_val = (1 << self.width) - 1, 0
        scaled = max(min_val, min(max_val, scaled))
        if self.signed and scaled < 0:
            scaled += 1 << self.width
        return scaled & ((1 << self.width) - 1)


class UnknownSelectOptionError(ValueError):
    pass


def _decode_typed(type_, format_str, enum_name, module, raw_value):
    """Shared by Register.to_python (fieldless registers) and
    BitField.to_python (one field's already-extracted raw value) - the type/
    format/enum dispatch only needs to exist once."""
    if type_ == "bool":
        return bool(raw_value)
    if type_ == "number":
        return QFormat.parse(format_str).to_python(raw_value)
    if type_ == "select":
        options = module.enums[enum_name]["options"]
        for name, val in options.items():
            if val == raw_value:
                return name
        # Not every raw value is necessarily named (e.g. router.toml's
        # documented "out-of-range = treated like none, not an error") -
        # surface the raw int rather than raising, so a read never crashes.
        return raw_value
    # "raw" - sign interpretation (if any) is handled by the caller before
    # this is reached, see Register.to_python/BitField.to_python.
    return raw_value


def _encode_typed(type_, format_str, enum_name, module, value):
    if type_ == "bool":
        return 1 if value else 0
    if type_ == "number":
        return QFormat.parse(format_str).from_python(value)
    if type_ == "select":
        if isinstance(value, str):
            options = module.enums[enum_name]["options"]
            if value not in options:
                raise UnknownSelectOptionError(
                    f"'{value}' is not a valid option for enum '{enum_name}' "
                    f"(valid: {sorted(options)})"
                )
            return options[value]
        return int(value)  # writing a raw int through a select is allowed
    # "raw"
    return int(value)


@dataclass
class BitField:
    name: str
    bits_hi: int
    bits_lo: int
    description: str = ""
    type: str = "raw"
    format: str | None = None
    enum: str | None = None
    signed: bool = False

    @property
    def width(self):
        return self.bits_hi - self.bits_lo + 1

    @property
    def mask(self):
        return ((1 << self.width) - 1) << self.bits_lo

    def extract(self, raw_value):
        return (raw_value & self.mask) >> self.bits_lo

    def insert(self, raw_value, field_value):
        field_value &= (1 << self.width) - 1
        return (raw_value & ~self.mask) | (field_value << self.bits_lo)

    def to_python(self, raw_value):
        """raw_value is this field's own already-extracted value (see
        extract() above), not the whole register."""
        if self.type == "raw" and self.signed:
            sign_bit = 1 << (self.width - 1)
            return (raw_value ^ sign_bit) - sign_bit if raw_value & sign_bit else raw_value
        return _decode_typed(self.type, self.format, self.enum, self._module, raw_value)

    def from_python(self, value):
        if self.type == "raw" and self.signed:
            if value < 0:
                value += 1 << self.width
            return value & ((1 << self.width) - 1)
        return _encode_typed(self.type, self.format, self.enum, self._module, value)


@dataclass
class Register:
    name: str
    offset: int
    access: str
    width: int
    reset: int
    signed: bool
    description: str = ""
    fields: list = field(default_factory=list)
    type: str | None = None      # None for a composite (fielded) register - see fields instead
    format: str | None = None
    enum: str | None = None
    persist: bool = False        # opt-in - see persistence.py

    def to_signed(self, raw_value):
        """Legacy sign-only decode, still used for composite registers
        (which have no single type of their own) and kept for any caller
        that genuinely only wants sign interpretation, not full typing.

        Masks to this register's own declared width first (2026-09-02
        bugfix) - the caller (uio_access.py's read_register) hands this the
        raw, full-32-bit hardware word as-is, unmasked. That's fine for a
        register whose RTL leaves the unused upper bits as zero, but several
        modules' read-decode instead properly *sign-extends* a narrower
        signed field across the full 32 bits (e.g. -32768 read back as
        0xFFFF8000, not 0x00008000) - correct, honest hardware behavior, but
        it broke this function's own two's-complement trick, which silently
        assumed raw_value was already confined to exactly `width` bits.
        Found via real hardware testing (PID's gate_low register, the first
        negative-valued narrow signed register this project happened to
        read back for real - every earlier test of this path ran against
        mock hardware, which stores back exactly what from_signed wrote and
        so never exercised a genuinely sign-extended raw value at all).
        Masking first makes this correct for both calling conventions."""
        if not self.signed:
            return raw_value
        raw_value &= (1 << self.width) - 1
        sign_bit = 1 << (self.width - 1)
        return (raw_value ^ sign_bit) - sign_bit if raw_value & sign_bit else raw_value

    def from_signed(self, value):
        if value < 0:
            value += 1 << self.width
        return value & ((1 << self.width) - 1)

    def to_python(self, raw_value):
        """Only meaningful for a fieldless (type != None) register - decode
        per-field values via BitField.to_python instead for a composite one."""
        if self.type == "raw" and self.signed:
            return self.to_signed(raw_value)
        return _decode_typed(self.type, self.format, self.enum, self._module, raw_value)

    def from_python(self, value):
        if self.type == "raw" and self.signed:
            return self.from_signed(value)
        return _encode_typed(self.type, self.format, self.enum, self._module, value)


@dataclass
class Module:
    name: str
    window: int
    description: str
    registers: dict  # name -> Register
    registers_by_offset: dict  # offset -> Register
    enums: dict = field(default_factory=dict)  # name -> {"options": {name: int}}

    @property
    def base_address(self):
        return WINDOW_BASE + self.window * WINDOW_SIZE


def _parse_register(reg_json):
    fields = [
        BitField(
            name=f["name"],
            bits_hi=f["bits"][0],
            bits_lo=f["bits"][1],
            description=f.get("description", ""),
            type=f.get("type", "raw"),
            format=f.get("format"),
            enum=f.get("enum"),
            signed=f.get("signed", False),
        )
        for f in reg_json.get("fields", [])
    ]
    return Register(
        name=reg_json["name"],
        offset=reg_json["offset"],
        access=reg_json["access"],
        width=reg_json["width"],
        reset=reg_json["reset"],
        signed=reg_json.get("signed", False),
        description=reg_json.get("description", ""),
        fields=fields,
        type=reg_json.get("type"),
        format=reg_json.get("format"),
        enum=reg_json.get("enum"),
        persist=reg_json.get("persist", False),
    )


def _parse_module(module_json):
    registers = {}
    registers_by_offset = {}
    enums = module_json.get("enums", {})
    for reg_json in module_json["registers"]:
        reg = _parse_register(reg_json)
        registers[reg.name] = reg
        registers_by_offset[reg.offset] = reg
    module = Module(
        name=module_json["module"],
        window=module_json["window"],
        description=module_json.get("description", ""),
        registers=registers,
        registers_by_offset=registers_by_offset,
        enums=enums,
    )
    # BitField/Register.to_python needs to resolve enum names against this
    # module's own enums dict - a plain post-construction back-reference
    # (not a dataclass field, so it stays out of repr/equality) is simplest
    # since every register/field belongs to exactly one module for its
    # whole lifetime.
    for reg in registers.values():
        reg._module = module
        for bf in reg.fields:
            bf._module = module
    return module


def load_modules(regmap_dir=REGMAP_DIR):
    """Loads every regmap/*.json file in regmap_dir into {module_name: Module}."""
    modules = {}
    for fname in sorted(os.listdir(regmap_dir)):
        if not fname.endswith(".json"):
            continue
        with open(os.path.join(regmap_dir, fname)) as fh:
            module_json = json.load(fh)
        module = _parse_module(module_json)
        modules[module.name] = module
    return modules


class RegisterNotFoundError(KeyError):
    pass


class ModuleNotFoundError(KeyError):
    pass


class RegmapIndex:
    """Convenience lookup wrapper around load_modules() - module/register
    resolution by name or offset, with the physical address arithmetic
    (window base + register offset) done in exactly one place."""

    def __init__(self, regmap_dir=REGMAP_DIR):
        self.modules = load_modules(regmap_dir)

    def module(self, module_name):
        try:
            return self.modules[module_name]
        except KeyError:
            raise ModuleNotFoundError(module_name) from None

    def register_by_name(self, module_name, register_name):
        module = self.module(module_name)
        try:
            return module, module.registers[register_name]
        except KeyError:
            raise RegisterNotFoundError(f"{module_name}.{register_name}") from None

    def register_by_offset(self, module_name, offset):
        module = self.module(module_name)
        try:
            return module, module.registers_by_offset[offset]
        except KeyError:
            raise RegisterNotFoundError(f"{module_name}+0x{offset:x}") from None

    def address_of(self, module_name, register_name):
        module, reg = self.register_by_name(module_name, register_name)
        return module.base_address + reg.offset
