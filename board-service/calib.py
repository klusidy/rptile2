"""Reads the factory calibration EEPROM (RedPitaya STEM-125-14 carrier,
`rp_calib_params_v1_t` format) and programs io.py's gain_a/offset_a/gain_b/
offset_b at startup - replacing the power-on defaults (gain=1.0, offset=0)
with the real per-board values written by the official RedPitaya calibration
tool. Plan.md's IO/Calibration backlog item ("mechanism resolved, not yet
implemented") - this is that implementation.

Vendor reference (`RedPitaya/rp-api/api-hw-calib/`, traced end-to-end on
2026-09-04, not guessed):
- `calib_structs.h`: `rp_calib_params_v1_t` layout, 124 bytes, no padding -
  every field after the 8-byte header is a plain 4-byte int/uint, so a
  direct `struct.unpack` is safe.
- `calib_common.cpp` (`convertV1toCommon`/`recalculateGain`): raw EEPROM
  field -> double gain formula (see _gain_from_raw below).
- `rp-api/api/src/oscilloscope.cpp` (`osc_SetCalibGainInFPGA`/
  `osc_SetCalibOffsetInFPGA`): double gain -> Q1.15 register value
  (truncating `gain*32768`), offset -> raw int16 truncation (no scaling at
  all - the EEPROM's offset field is already in raw ADC-count units,
  matching this project's own `offset_a` register directly).
- `osc_calib.v` (both vendor's and this project's own copy): applies
  calibration as `(raw_adc_sample - offset) * gain` - subtract-then-
  multiply, matching `regmap/io.toml`'s own `offset_a`/`gain_a`
  description already.

Boots into the LV ("lo") gain path on both channels by default - see
rptile2 project notes on the LV/HV front-end jumper: unlike some other
RedPitaya models, the STEM-125-14's attenuation jumper is a bare mechanical
switch with no software-readable sense line at all (confirmed via
`rp_AcqSetGain`'s own vendor doc: "the gain should be set to the same value
as it is set on the Red Pitaya hardware... it may not be set to the same
value") - so switching to HV calibration is a software-only declaration
that must be told, never sensed, matching the physical jumper the user
actually flips. `set_gain_mode` (below) re-derives gain_a/offset_a (or _b)
from the EEPROM's hi/lo fields on demand - see modules/io.py's
/api/io/{channel}/gain-mode endpoint, which is what the IO tab's LV/HV
toggle calls.
"""
import struct

import state
from generated.io import regs

EEPROM_PATH = "/sys/bus/i2c/devices/0-0050/eeprom"
EEPROM_USER_OFFSET = 0x0000
EEPROM_FACTORY_OFFSET = 0x1C00

RP_HW_PACK_ID_V1 = 1  # rp_calib_params_v1_t - the STEM-125-14 (non-4-channel) format

# '<' little-endian, no padding (confirmed - every field is a plain 4-byte
# int/uint after the 8-byte header). 'reserved' (6 bytes) + 16 filter-
# coefficient uint32s are parsed (so a struct-layout mistake would show up
# as a garbage magic/gain rather than silently misaligning later fields)
# but not used - this project has no equalization-filter EEPROM consumer
# yet and DAC calibration (be_ch*) has no register to write it to.
#
# (name, struct typecode) pairs, in on-the-wire order - format string and
# field-name list are both derived from this single list so they can never
# drift out of sync with each other (a hand-counted format string is an
# easy place to silently miscount by one field).
_STRUCT_LAYOUT = (
    ("data_structure_id", "B"), ("wp_check", "B"), ("reserved", "6s"),
    ("fe_ch1_fs_g_hi", "I"), ("fe_ch2_fs_g_hi", "I"),
    ("fe_ch1_fs_g_lo", "I"), ("fe_ch2_fs_g_lo", "I"),
    ("fe_ch1_lo_offs", "i"), ("fe_ch2_lo_offs", "i"),
    ("be_ch1_fs", "I"), ("be_ch2_fs", "I"),
    ("be_ch1_dc_offs", "i"), ("be_ch2_dc_offs", "i"),
    ("magic", "I"),
    ("fe_ch1_hi_offs", "i"), ("fe_ch2_hi_offs", "i"),
) + tuple((f"filter_{i}", "I") for i in range(16))

_STRUCT_FORMAT = "<" + "".join(typecode for _, typecode in _STRUCT_LAYOUT)
_FIELD_NAMES = tuple(name for name, _ in _STRUCT_LAYOUT)

assert struct.calcsize(_STRUCT_FORMAT) == 124, \
    f"rp_calib_params_v1_t must be exactly 124 bytes, got {struct.calcsize(_STRUCT_FORMAT)}"

# calibBaseScaleFromVoltage(voltageScale, uni_is_calib=False) = (uint32_t)(voltageScale/100.0 * 2**32)
# - a compile-time constant per LV/HV path in the vendor code (baseScale is
# fixed per path, 20.0 for the 1:1/LV path, 1.0 for the 1:20/HV path), so
# these are the same 2 literal denominators the vendor's own recalculateGain
# reduces to.
_BASE_VALUE_LV = int(20.0 / 100.0 * (1 << 32))  # 858993459
_BASE_VALUE_HV = int(1.0 / 100.0 * (1 << 32))   # 42949672

# CHECK_VALID_GAIN_LIMIT's own sanity window - a computed gain outside this
# range means the EEPROM data is bad/blank, matching the vendor's own
# "whole load fails, fall back to defaults" behavior rather than writing a
# nonsensical gain into hardware.
_GAIN_VALID_MIN, _GAIN_VALID_MAX = 0.1, 1.9


class CalibrationError(Exception):
    pass


def _read_struct(offset):
    with open(EEPROM_PATH, "rb") as f:
        f.seek(offset)
        raw = f.read(124)
    if len(raw) != 124:
        raise CalibrationError(f"short read at EEPROM offset 0x{offset:04x} ({len(raw)}/124 bytes)")
    return dict(zip(_FIELD_NAMES, struct.unpack(_STRUCT_FORMAT, raw)))


def _gain_from_raw(calib_value, base_value):
    """calibValue / calibBaseScaleFromVoltage(...) - see recalculateGain."""
    return calib_value / base_value


def _offset_reg_from_raw(raw_offset):
    """int16_t offsetCalc = offset - truncating int32->int16 cast (low 16
    bits, reinterpreted as signed), no scaling. Matches osc_calib.v's own
    Q16.0 offset."""
    return ((raw_offset + 0x8000) & 0xFFFF) - 0x8000


def read_calibration(use_factory_zone=False):
    """Reads + validates the EEPROM struct, returns the parsed fields dict.
    Raises CalibrationError if the EEPROM is unreadable or doesn't carry a
    v1-format struct (dataStructureId != 1) - the caller decides whether to
    fall back to defaults or propagate."""
    offset = EEPROM_FACTORY_OFFSET if use_factory_zone else EEPROM_USER_OFFSET
    fields = _read_struct(offset)
    if fields["data_structure_id"] != RP_HW_PACK_ID_V1:
        raise CalibrationError(
            f"unexpected dataStructureId={fields['data_structure_id']} at EEPROM offset "
            f"0x{offset:04x} (expected {RP_HW_PACK_ID_V1} = rp_calib_params_v1_t) - "
            "not this board's expected calibration format"
        )
    return fields


def _read_calibration_with_fallback(log):
    """User zone, falling back to the factory zone if that's unreadable/
    invalid. Returns None (logged, not raised) if both fail - a missing/
    corrupt EEPROM (e.g. local dev, or a board that was never factory-
    calibrated) is not fatal, matching the vendor's own fallback-to-
    defaults behavior."""
    try:
        return read_calibration(use_factory_zone=False)
    except (OSError, CalibrationError) as exc:
        log(f"calib: user-zone EEPROM read failed ({exc}), trying factory zone")
        try:
            return read_calibration(use_factory_zone=True)
        except (OSError, CalibrationError) as exc2:
            log(f"calib: factory-zone EEPROM read also failed ({exc2})")
            return None


# channel -> (EEPROM calibValue field, EEPROM offset field), one pair per
# gain mode - see calib_structs.h's own field layout (module docstring).
_CHANNEL_FIELDS = {
    "a": {"LV": ("fe_ch1_fs_g_lo", "fe_ch1_lo_offs"), "HV": ("fe_ch1_fs_g_hi", "fe_ch1_hi_offs")},
    "b": {"LV": ("fe_ch2_fs_g_lo", "fe_ch2_lo_offs"), "HV": ("fe_ch2_fs_g_hi", "fe_ch2_hi_offs")},
}
_BASE_VALUE_BY_MODE = {"LV": _BASE_VALUE_LV, "HV": _BASE_VALUE_HV}


def set_gain_mode(channel, mode, log=print):
    """Re-derives gain_{channel}/offset_{channel} from the EEPROM's LV
    ("lo", 1:1) or HV ("hi", 1:20) fields and writes them - the software-
    only mode declaration modules/io.py's /gain-mode endpoint exposes (the
    IO tab's LV/HV toggle), matching the vendor's own rp_AcqSetGain: a
    declaration of which way the user physically set the jumper, not
    something ever sensed. Returns {"gain":..., "offset":...} on success,
    or None (logged, register left untouched) if the EEPROM is unreadable
    or this channel's computed gain looks invalid."""
    if channel not in _CHANNEL_FIELDS:
        raise ValueError(f"channel must be 'a' or 'b', got {channel!r}")
    if mode not in _BASE_VALUE_BY_MODE:
        raise ValueError(f"mode must be 'LV' or 'HV', got {mode!r}")

    fields = _read_calibration_with_fallback(log)
    if fields is None:
        log(f"calib: leaving channel {channel}'s gain/offset unchanged (EEPROM unreadable)")
        return None

    calib_value_field, offset_field = _CHANNEL_FIELDS[channel][mode]
    gain = _gain_from_raw(fields[calib_value_field], _BASE_VALUE_BY_MODE[mode])
    if not (_GAIN_VALID_MIN <= gain <= _GAIN_VALID_MAX):
        log(f"calib: channel {channel} ({mode}) computed gain {gain:.4f} outside the valid "
            f"[{_GAIN_VALID_MIN}, {_GAIN_VALID_MAX}] window - EEPROM data looks bad, "
            f"leaving this channel's gain/offset unchanged")
        return None

    offset = _offset_reg_from_raw(fields[offset_field])
    setattr(regs, f"gain_{channel}", gain)
    setattr(regs, f"offset_{channel}", offset)
    log(f"calib: channel {channel} gain={gain:.4f} offset={offset} (from EEPROM, {mode} path)")
    return {"gain": gain, "offset": offset}


def apply_calibration(log=print):
    """Called once at board-service startup (main.py) - applies the LV
    path to both channels, matching the "LV by default" boot behavior.
    Never raises, see _read_calibration_with_fallback/set_gain_mode."""
    for channel in ("a", "b"):
        set_gain_mode(channel, "LV", log)
