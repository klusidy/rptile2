"""Per-module higher-level API routers. Each file here exposes a `router`
(APIRouter) and is included explicitly by main.py - see main.py's own
module list. Adding a new module (a new packaged FPGA IP) means adding one file here and listing
it, with `api`, in the manifest of the builds that contain it; it does not
require touching the generic regmap-driven endpoints, which stay in
main.py since they work uniformly off regmap JSON for every module,
including ones with no file in this package at all (see main.py's module
list comment)."""
