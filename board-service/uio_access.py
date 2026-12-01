"""Maps a regmap.Module onto its /dev/uioN device and exposes 32-bit
register read/write through an mmap of that device's one exposed region.

Discovery matches by *physical address* (/sys/class/uio/uioN/maps/map0/addr
against the module's own regmap.Module.base_address), not by the uio
device's "name" attribute - what a generic-uio node's name attribute
actually contains depends on the kernel's uio_pdrv_genirq binding and isn't
something to assume without a live board to check; the physical address is
unambiguous and is exactly what prj/rptile2/dts/pl_patch.dtsi's reg property
already declares per module.

Only usable on the board itself (reads real sysfs paths and /dev/uioN) -
regmap.py has no such dependency, so its loading/lookup logic can be
exercised anywhere.
"""
import glob
import mmap
import os
import struct

UIO_CLASS_DIR = "/sys/class/uio"


class UioDeviceNotFoundError(RuntimeError):
    pass


def find_uio_device_number(physical_address):
    """Returns the N in /dev/uioN whose first mapped region starts at
    physical_address, or raises UioDeviceNotFoundError."""
    for name_path in sorted(glob.glob(os.path.join(UIO_CLASS_DIR, "uio*", "maps", "map0", "addr"))):
        with open(name_path) as fh:
            addr = int(fh.read().strip(), 16)
        if addr == physical_address:
            # .../uio7/maps/map0/addr -> 7 (4 segments from the end: addr(-1),
            # map0(-2), maps(-3), uio7(-4) - miscounted as [-3] originally,
            # which silently grabbed "maps" instead and only broke on real
            # hardware, since local testing never finds a glob match at all
            # without a real /sys/class/uio to search)
            uio_dir = name_path.split(os.sep)[-4]
            return int(uio_dir[len("uio"):])
    raise UioDeviceNotFoundError(
        f"no /dev/uioN maps region at 0x{physical_address:08x} - "
        "is the matching device-tree overlay actually loaded (fpgautil -o ...)?")


def _map_size(uio_num):
    with open(os.path.join(UIO_CLASS_DIR, f"uio{uio_num}", "maps", "map0", "size")) as fh:
        return int(fh.read().strip(), 16)


class UioRegisterFile:
    """One instance per module - opens its /dev/uioN once, keeps the mmap
    alive for the process lifetime (matches how every other UIO consumer,
    including the official rp-api, uses this interface)."""

    def __init__(self, module):
        self.module = module
        self.uio_num = find_uio_device_number(module.base_address)
        self.size = _map_size(self.uio_num)
        self.fd = os.open(f"/dev/uio{self.uio_num}", os.O_RDWR | os.O_SYNC)
        self.mem = mmap.mmap(self.fd, self.size, mmap.MAP_SHARED,
                              mmap.PROT_READ | mmap.PROT_WRITE, offset=0)

    def close(self):
        self.mem.close()
        os.close(self.fd)

    def read32(self, offset):
        return struct.unpack_from("<I", self.mem, offset)[0]

    def write32(self, offset, value):
        struct.pack_into("<I", self.mem, offset, value & 0xFFFFFFFF)


class RegisterAccess:
    """Ties a regmap.RegmapIndex to real hardware - one UioRegisterFile per
    module, opened lazily on first access so importing/constructing this
    doesn't require every module's overlay region to already be mapped."""

    def __init__(self, regmap_index):
        self.regmap_index = regmap_index
        self._files = {}
        # Optional (module_name, offset, value) callback fired after every
        # successful write - set by state.py to wire up persistence.py.
        # None by default so this file stays hardware-only, with zero
        # knowledge of what persistence even is.
        self.on_write = None

    def _file_for(self, module_name):
        if module_name not in self._files:
            module = self.regmap_index.module(module_name)
            self._files[module_name] = UioRegisterFile(module)
        return self._files[module_name]

    def read_offset(self, module_name, offset):
        return self._file_for(module_name).read32(offset)

    def write_offset(self, module_name, offset, value):
        self._file_for(module_name).write32(offset, value)
        if self.on_write:
            self.on_write(module_name, offset, value)

    def read_register(self, module_name, register_name):
        _, reg = self.regmap_index.register_by_name(module_name, register_name)
        raw = self.read_offset(module_name, reg.offset)
        return reg.to_signed(raw)

    def write_register(self, module_name, register_name, value):
        _, reg = self.regmap_index.register_by_name(module_name, register_name)
        self.write_offset(module_name, reg.offset, reg.from_signed(value))
