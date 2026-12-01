"""In-memory stand-in for uio_access.RegisterAccess - no /dev/uioN, no real
hardware at all, for local GUI/API development away from the board (e.g.
tinkering with the router tab's Vue Flow graph, which otherwise just shows
"no module in the currently-loaded bitstream" off-hardware).

Enabled by setting RPTILE2_MOCK_HW=1 before starting board-service (see
state.py) - deliberately opt-in via an explicit env var rather than
auto-detected, so there's no chance of silently running mock-backed
"hardware" on the real board because of some transient filesystem hiccup.

Every register starts at its regmap-declared reset value. Writes just
land in an in-memory dict - reads see exactly what was last written, same
as real memory-mapped registers would. persistence.py's on_write hook
still fires normally, so persistence itself is exercisable in mock mode
too, not just the GUI layer.
"""
import uio_access


class MockRegisterAccess(uio_access.RegisterAccess):
    def __init__(self, regmap_index):
        self.regmap_index = regmap_index
        self.on_write = None
        self._mem = {
            module.name: {reg.offset: reg.reset for reg in module.registers.values()}
            for module in regmap_index.modules.values()
        }
        # Deliberately does NOT call super().__init__() - no _files/
        # _file_for, no /dev/uioN anywhere in this class.

    def read_offset(self, module_name, offset):
        return self._mem.setdefault(module_name, {}).get(offset, 0)

    def write_offset(self, module_name, offset, value):
        self._mem.setdefault(module_name, {})[offset] = value & 0xFFFFFFFF
        if self.on_write:
            self.on_write(module_name, offset, value)

    # read_register/write_register are inherited from RegisterAccess
    # unchanged - both only ever call self.read_offset/write_offset,
    # never touch real hardware directly.
