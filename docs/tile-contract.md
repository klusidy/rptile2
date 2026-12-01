# The tile region - the contract of the two tiles

Every build of rptile2 has the same common part (housekeeping, oscilloscope, ASG2, router, IO, filter bank) and a **tile region**: two fixed tiles, **small** and **large**, each holding one module. Which modules is the build's choice (`prj/rptile2/builds/<build>/manifest.toml`, the module entries with `region = "small"` / `"large"`). The common part only ever sees the port list below, so any module that keeps to it fits its tile (resources permitting). Nothing is reconfigured at run time: a different module means a different build.

## The tiles

| | small | large |
|---|---|---|
| register window | 8 (0x40800000) | 9 (0x40900000) |
| stream inputs from the router | 2: `sel_small_in0/1` | 4: `sel_large_in0..3` |
| stream outputs to the router | 2: `small_out0/1` | 2: `large_out0/1` |
| trigger bus bit (the module's `trig_o`) | 11 | 10 |
| LEDs (module id, `tile_id_o`) | `led_o[7:4]` | `led_o[3:0]` |
| placement region (pblock) | lower half of clock region X1Y0: 550 slices, 10 DSP48, 5 RAMB36 | clock region X1Y1: 1100 slices, 20 DSP48, 10 RAMB36 |
| block design cell | `tile_small` | `tile_large` |

Together the two regions are 3/8 of the XC7Z010.

## Ports of a tile module

| Port | Direction | Notes |
|---|---|---|
| `s_axi_reg_*` | slave | AXI4 register window, 125 MHz. `s_axi_reg_aclk` is also the module's data clock; `s_axi_reg_aresetn` is its only reset. |
| `s_axis_in0` ... | slave | 16-bit signed tdata + tvalid + tready, from the router: two of them for the small tile, four for the large tile. A module that needs fewer accepts the others (`tready = 1`) and ignores them. |
| `m_axis_out0`, `m_axis_out1` | master | 16-bit signed tdata + tvalid + tready, to the router. An unused output drives tdata 0, tvalid 0. |
| `trig_bus_i[15:0]` | in | The shared trigger bus. May be ignored. |
| `trig_o` | out | The module's own bit on the trigger bus (bit 10 large tile, bit 11 small tile). Tie 0 if unused. |
| `tile_id_o[3:0]` | out | Fixed module id, unique across all modules (0 = none, 1 = PID, 2 = IQD, 3 = linearizer, 4 = damper). Shown on the tile's 4 LEDs and readable in housekeeping `tile_status`. |

The module never claims a register window of its own: the window belongs to the tile (the manifest assigns it). What it means depends on the module in the tile; every module has its id and version at 0x000 / 0x004.

## Rules for module RTL

- No clocking primitives (MMCM, BUFG...) inside the module; the clock comes from the static side.
- Register the boundary; do not count on combinational paths crossing the tile edge.
- Every flip-flop that matters needs a functional reset. Do not rely on `initial` values or power-up state: the tile can be held in reset and released at any time (housekeeping `tile_ctrl`, `hold_large` / `hold_small`; the tile's register window does not answer while it is held).
- Stay inside the tile's resources (table above): the pblock is a hard wall in both directions (`EXCLUDE_PLACEMENT`), no other cell may be placed in it.

## The pblocks and how to drop them

The constraints are in `prj/rptile2/sdc/tile_region.xdc`; the driver script adds that file unless the manifest has `[floorplan] use_tiles = false`. The pblocks exist because the placer solves the whole design again after any change, so narrowing or removing one module used to worsen the timing of an unrelated one; with a fixed region the tile cannot disturb the common modules and the common modules cannot disturb the tile. The price: a module cannot use the area around its tile, and the common modules cannot use the area of an empty tile, so routing may be harder than without. If a build does not fit or does not close timing, try `use_tiles = false` first.

## Router ports

The router is the same in every build (12 sources x 18 destinations); the tile ports are named after the tile: `small_out0/1` and `large_out0/1` are sources (enum values 7-10), `sel_small_in0/1` and `sel_large_in0..3` are destination registers. The manifest gives them the names the GUI shows (for the cold-damping build x / y of the linearizer and vx, vy, px, py of the damper).

## What a build needs from a module

In the manifest: the module's regmap name, the packaged IP (`ip`, e.g. `rp_lin`), the board-service API module (`api`), its `window` (8 for the small tile, 9 for the large one) and `region`. The module's regmap (`regmap/<module>.toml`) and packaged IP (`rtl/rtl/rp_<module>/`) are shared by all builds that contain it.
