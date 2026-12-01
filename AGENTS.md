# AGENTS.md - how rptile2 is built and how the parts fit

Dense technical map for coding agents (and for people who want the details). `README.md` is the friendly
introduction. Read this before changing anything; it says where each fact lives so that you can check it.
Facts below were true on 2026-11-30 (main repo `master`, FPGA repo branch `cold-damping` at `8333507`).

Notation: `FPGA/` = `RedPitaya-FPGA/prj/rptile2/` (the FPGA repo's project folder). "board" = a Red Pitaya
STEM-125-14 with the Zynq 7010 (XC7Z010-1CLG400), Ubuntu-based board image, stock login root/root.

## 0. Rules for working here

- **Host is Windows.** Shells: PowerShell and Git Bash. Files have **mixed LF/CRLF**: edit through tools that keep
  the existing line ending of the file; in Python read/write with `newline=""` and `encoding="utf-8"` (the default
  code page here is cp1250 and breaks on non-ASCII text).
- **Never start Vivado or Vitis yourself.** A long run disconnects remote sessions and two Vivados break each other.
  The human runs the VS Code tasks (section 9); you may read logs and reports, run xsim tests
  (`FPGA/tools/run_tests.ps1`), the Python tools, `npm`, and the mock service.
- **Commit and push only when asked.** Do not commit `.vscode/settings.json` (local path) or the AMD PDFs in
  the git-ignored `rptile2/` vault folder. Never edit generated files (section 6.2); regenerate them.
- **Quote `key=value` arguments** when you start `vivado.bat`/`xsct.bat` (a batch file splits an unquoted
  `variant=x` at the `=`). `vivado_task.ps1` does this and refuses a run whose log does not say `Build: <build>`.
- PowerShell here-strings into `git commit -m` split on spaces: commit from Git Bash with `git commit -F -`.
- Tcl: a `# comment` after the closing brace of an `if` on the same line becomes words of the `if` (a real bug
  once); put comments on their own line. `-File` mode passes `a,b` as one string: scripts split on commas.
- A build that did not meet timing still writes a bitstream and a package. Check `wns_ns` before trusting one.
- Known and harmless in every build, not worth a mention: `WARNING [BD 41-2670]` (PS7 `M_AXI_GP1` enabled but unused), `CRITICAL WARNING
  [BD 41-1732]` (oscilloscope bus interfaces associated with multiple clock pins), `[#UNDEF]` EMIO SPI_0 SSIN. Mention only new ones.

## 1. Repositories and folders

Two git repositories side by side; the main one ignores the other (`.gitignore`).

```
rptile2/                      main repo (github klusidy/rptile2)
  board-service/              FastAPI service that runs on the board (section 7)
  frontend/                   Vue 3 + Quasar SPA, served by the service (section 8)
  installer/                  tkinter app: deploys everything to the board over SSH (section 9)
  capture-daemon/             C++ DMA-buffer program for the scope, compiled on the board (section 7.6)
  docs/                       documentation pages (tile contract, lock-in module); the author's private Obsidian vault `rptile2/` is git-ignored
  .vscode/tasks.json          the entry points: builds, tests, dev servers (section 10)
  RedPitaya-FPGA/             SECOND REPO, git-ignored here (fork of Red Pitaya's FPGA repo, branch cold-damping)
  RedPitaya/                  the vendor's full repo (reference only), git-ignored
RedPitaya-FPGA/prj/rptile2/   = FPGA/
  rtl/red_pitaya_top.sv, red_pitaya_ps.sv    the top level: pins, PLL, ADC/DAC encoding; everything else is in the BD
  rtl/rtl/rp_<module>/        one folder per module: packaged Vivado IP (component.xml) + sources
  rtl/rtl/pkg_common/         shared interfaces (sys_bus_pkg_if, axi4_pkg_if, axi4_pkg_slave) and DSP helpers
  rtl/rtl/rp_trig_bus/, rp_tile_rst/   plain Verilog modules instantiated by system.tcl (not packaged IP)
  regmap/<module>.toml        the register map source; .json beside it is generated
  ip/system.tcl               builds the block design at every build
  sdc/red_pitaya.xdc, tile_region.xdc   constraints (tile_region.xdc = the two pblocks)
  builds/<build>/manifest.toml          what a build contains; builds/README.md = the build guide
  tools/                      vivado_task.ps1 (the one build entry point), package_build.py, regmap_gen.py, package_ip.tcl,
                              report_timing.tcl, ooc_synth.tcl, run_tests.ps1, run_xsim.ps1
  tbn/                        testbenches; tests.json is the table run_tests.ps1 reads
  model/                      Python reference models of the damper and the linearizer (+ generated vectors, ignored)
  dts/                        device-tree sources used by the overlay step
  build/ out/ sdk/            generated, ignored: Vivado projects, reports + .bit/.bin, .xsa
Outside prj/rptile2 (shared with the vendor's other projects, used by rptile2): red_pitaya_vivado_Z10.tcl
(the build driver script), red_pitaya_hsi_dts.tcl (device-tree overlay script), and the rest of the fork.
```

Do not edit `FPGA/rtl/rtl/rp_*/src/`: Vivado's packaging leaves stale copies there; the files in the module folder
itself are the ones that count (the build uses the IP's `component.xml` file list).

## 2. The system in one page

```
              ┌────────────────── Zynq PS (ARM, Ubuntu) ──────────────────┐
 browser ──HTTP/WS:8000──► board-service (FastAPI, uvicorn) ──mmap /dev/uioN──► AXI GP0
              │       │ capture-daemon (per capture)          DMA buffers in DDR ◄── AXI HP0-3
              └───────┴───────────────────────────────────────────────────┘
                                      │ AXI4-Lite, window per module (0x40000000 + window*0x100000)
 ┌────────────────────────────── PL (FPGA) ─────────────────────────────────────────┐
 │ housekeeping(0) oscilloscope(1) asg2(2) router(3) io(6) filter(7) tile_small(8) tile_large(9)│
 │ ADC ─► io ─► router ─► {io DAC mixer, filter bank, 4 scope channels, tile inputs} ◄─ ASG2, tiles │
 │ 125 MHz logic clock (MMCM from the ADC clock) ; FCLK0 (PS clock) only for AXI GP0, housekeeping │
 └───────────────────────────────────────────────────────────────────────────────────┘
```

- The board runs **one build**: a bitstream (`fpga.bin`, loaded with its device-tree overlay `fpga.dtbo`) plus
  the matching `manifest.json` and `regmap/*.json` in `/opt/rptile2/board-service/build/` (swapped in when the bitstream is reloaded). The service starts from
  that folder; the GUI builds itself from `GET /api/build`.
- Identity of a bitstream = its **build tag**: `sha256("<build id>:<YYYYMMDD_HHMMSS of the bitstream run>")[:4]`
  as a 31-bit number, baked into housekeeping's `build_tag` register, recorded in `out/<build>/build_info.json` and
  in the package `manifest.json` (`build.tag`). The service compares both (`bitstream_matches`); the GUI header chip warns.
- Data format: all streams are 16-bit signed (Q1.15, full scale = 1.0 = about 1 V at the DAC), `tvalid` only, no
  back-pressure (`tready` is tied 1). ADC/DAC are 14-bit at 125 MS/s.

## 3. FPGA design

### 3.1 Block design (`FPGA/ip/system.tcl`)

Created from scratch at every build (it is not stored as a `.bd`). Cells: PS7 (`processing_system7`), `axi_reg`
(PS GP0 interconnect), `modules_cc` (AXI clock converter FCLK0 -> 125 MHz) + `modules_xbar` (distributes the windows),
`clk_gen` (MMCM, 125 MHz logic clock from the raw ADC clock), reset generators, the packaged IPs `rp_housekeeping`,
`rp_oscilloscope`, `rp_asg2`, `rp_io`, `rp_router`, `rp_filter`, the two tile cells `tile_small` / `tile_large`
(IP chosen by the build: `::tile_small_ip`, `::tile_large_ip` set by the driver script from the manifest),
`rp_trig_bus` and two `rp_tile_rst` (plain Verilog module references added with `add_files` + `create_bd_cell -type module`).
The scope's four AXI masters go straight to PS HP0-3 (AXI3).

### 3.2 Modules (regmap window, source: `FPGA/regmap/<m>.toml` descriptions)

| module | window | what |
|---|---|---|
| housekeeping | 0 | device DNA, eFUSE, FPGA git hash, `build_tag`, `tile_ctrl` (hold bits), `tile_status` (tile ids) |
| oscilloscope | 1 | 4-channel recorder: shared trigger, decimation, per-channel DMA ping-pong into DDR (ch0/1 with a divider-based averaging decimator, ch2/3 without); register decode predates the regmap convention (`auto_id_block = false`) |
| asg2 | 2 | 2-channel DDS, 16384x16-bit table per channel, burst/repeat counters, arm/auto-rearm; `out_sel_b` makes channel B carry channel A's 16-bit phase accumulator (used as iqd's phase reference) |
| router | 3 | one mux per destination, **12 sources x 18 destinations** (section 3.3) |
| io | 6 | ADC calibration + equalizer filter (before the router), DAC mixer add/sub/multiply with an aux operand (after it), saturation |
| filter | 7 | filter bank: 2 IIR biquad channels + 2 fixed moving averages; each is a router source and destination |
| tile small | 8 | `rp_lin` (cold_damping) or `rp_pid` (iqd_pid) |
| tile large | 9 | `rp_damper` (cold_damping) or `rp_iqd` (iqd_pid) |

Register file convention (every module): `0x000` module id, `0x004` version `{major[31:16], minor[15:8], patch[7:0]}`,
control block from `0x100`. Behaviour of a register is hand-written in `<m>_regs.sv`; the generator only produces
address constants and JSON (`FPGA/regmap/README.md`).

Tile module notes (read the `*_core.sv` header comments for the maths):
- **lin** (small, 2 in/2 out): quadrant-detector linearizer: centring offsets, rho^2, table lookup of the radial correction.
- **damper** (large, 4 in/2 out): `F = R(theta) (g_eff v + kappa (py, -px))`, per-axis limiter, optional radial gain
  (`g_eff = gain + alpha' (rho2_f - rho2_set)`); output enable resets false and is never persisted. Python model:
  `FPGA/model/damper_model.py`.
- **pid** (small, 2 in/2 out): SISO PID on a cascade of three DSP48E1, setpoint const or stream, anti-windup, relay tuning, debug-selectable second output.
- **iqd** (large, 4 in/2 out): lock-in. Inputs: signal, phase (ASG2 phase counter), external reference I, external reference Q.
  `ctrl.ref_sel`: internal (sin/cos table from phase + `phase_shift`, optional 2f) or external (in2/in3 as they are, -32768 clamped
  to -32767). Mixer (2 DSP) -> 2 cascaded first-order filters per channel (`iqd_lpf_stage`: `y += (x-y)*2^(shift-24)`, shift 0..23,
  one config word for both channels, a registered local copy per filter instance) -> gain (Q3.15) -> round/clamp with **sticky
  clipping flags** (`status.sat_i/sat_q`, `clear_flags`) -> `out0` (I or NA I) / `out1` (Q, NA Q or PFD integral). NA = triggered
  sleep + accumulate of the unrounded I/Q (48-bit sums); PFD = edge-count difference of the signal sign vs the reference sign
  (phase MSB internal, sign of in2 external). iqd and pid are the pair from the September design, adapted to the tile contract.

### 3.3 Router

`regmap/router.toml`: sources (enum `router_source`, numbers never change): 0 none, 1 asg_a, 2 asg_b, 3 io_adc_a, 4 io_adc_b,
5 filt_out0, 6 filt_out1, 7 small_out0, 8 small_out1, 9 large_out0, 10 large_out1, 11 filt_out2, 12 filt_out3.
Destinations (`sel_*`, 8-bit, 0 or out-of-range = constant zero): `sel_io_dac_a/b`, `sel_io_dac_a_aux/b_aux`, `sel_filt_in0..3`,
`sel_scope_ch0..3`, `sel_small_in0/1`, `sel_large_in0..3`. The router is identical in all builds; what the tile ports mean
is given per build by `[[router.blocks]]` in the manifest (labels and captions shown in the GUI).

### 3.4 Tile contract (`docs/tile-contract.md`)

Ports of a tile module: `s_axi_reg_*` (125 MHz, `aclk` = data clock, `aresetn` its only reset), `s_axis_in0..` (2 for the
small tile, 4 for the large; a module with fewer inputs must still declare `in2/in3` with `tready = 1` if the tile has them),
`m_axis_out0/1` (unused: tdata 0, tvalid 0), `trig_bus_i[15:0]`, `trig_o` (bit 11 small, bit 10 large), `tile_id_o[3:0]`
(1 PID, 2 IQD, 3 lin, 4 damper; on the LEDs and in `tile_status`). No clocking primitives inside a module; register the
boundary; every flop that matters needs a functional reset (the tile can be held in reset and released at any time).
Placement: pblocks in `sdc/tile_region.xdc` (small: lower half of clock region X1Y0, 550 slices / 10 DSP / 5 RAMB36;
large: X1Y1, 1100 slices / 20 DSP / 10 RAMB36; `EXCLUDE_PLACEMENT`, `CONTAIN_ROUTING`), switchable per build (`use_tiles`).

### 3.5 Trigger bus and resets

- `rp_trig_bus` assembles a 16-bit bus: 0-3 scope channels, 4-5 ASG bursts done, 6 sw (ASG), 7 sw (scope), 8-9 external
  DIO0_P/N, 10 large tile `trig_o`, 11 small tile `trig_o`, 12-15 spare. Consumers pick sources with a mask register.
  The GUI offers bits 0-9 (`board-service/trigger_bus.py`).
- **Tile reset** (`rp_tile_rst`): the system reset AND the housekeeping hold gate (a flop of the processor clock). The gate goes
  through a two-flop synchronizer and the result is a registered reset in the tile's 125 MHz domain; the first synchronizer
  flop is a false-path endpoint (`sdc/red_pitaya.xdc`). History: the earlier combinational AND timed ~1600 reset pins from the other
  clock domain and failed timing by 1.9 ns in the iqd_pid build.
- Clocks: the logic clock `clk_125_system_clk_gen_0` (MMCM fed by the ADC clock) for everything except housekeeping and the AXI
  GP0 side, which use `clk_fpga_0` (PS FCLK0, 125 MHz); the AXI clock converter crosses between them. DAC output timing uses a
  separate PLL in `red_pitaya_top.sv`.

### 3.6 Timing and resources, what is known

Both builds fit the XC7Z010 comfortably by LUT count but have a congestion character (logic depth and routing, not raw LUT %,
cause failures). Results of the packages built on 2026-11-26 from `8333507`: cold_damping LUT 48 %, DSP 75 %, BRAM 51 %, WNS +0.292 ns;
iqd_pid LUT 55 %, DSP 65 %, BRAM 43 %, WNS +0.348 ns. Typical failure causes seen: high-fanout config registers feeding deep
shift/add paths (fix: a registered local copy), unrelated-clock paths timed as normal paths (fix: synchronize), variable shifts
(iqd filters; option if it gets tight again: restrict the shift range to 6..21 and `y` to 42 bits). `vivado_task.ps1 -Mode report`
writes `out/<build>/timing_paths.rpt` (clock interaction, worst crossing path, failing paths one per line).

## 4. Builds, manifests, packages

`FPGA/builds/<build>/manifest.toml` (validated by `package_build.py`): `[build]` id/title/version/description; `[floorplan]`
`use_tiles`; `[[modules]]` `name` (= regmap module name), `api` (board-service module in `board-service/modules/`, optional),
`ip` (packaged IP, tile modules only), `window`, `region` (`common|small|large`), `label`/`sublabel`; `[[router.blocks]]`
`id`, `title`, `module`, `region`, `inputs[{port,label}]` (router `sel_*` registers), `outputs[{port,label,caption}]` (router sources).
Exactly one module per tile; windows unique; router ports must exist. Today: `cold_damping` 0.2.0 (lin + damper), `iqd_pid` 0.1.0 (pid + iqd).

A **package** (`installer/bitstreams/<build>_<MMdd_HHmm>/`, never overwritten, never cleaned): `fpga.bin`, `fpga.dtbo`,
`manifest.json` (manifest + module versions from the regmaps + `build.tag/stamp` + a `package` block with FPGA git hash,
dirty flag, resource use and worst slack), `regmap/<module>.json` (only the build's modules, with the manifest's window written in).
The installer lists packages by folder name; the service reads `manifest.json` + `regmap/`.

## 5. Build flow (`FPGA/tools/vivado_task.ps1 -Mode ... -Build <b>`)

`bd` (block design only, ~2 min) | `synth` | `impl` | `bitstream` (synth + impl + `.bit/.bin/.xsa`, ~20 min) | `dtbo` (xsct + dtc, from
the last `.xsa`) | `package` | `finish` (= dtbo + package) | `all` (= bitstream + dtbo + package) | `ip -Ip rp_x` (re-package one IP) |
`report` (timing paths from the routed checkpoint) | `status`. Every Vivado step starts from a fresh project (nothing is resumed).

Chain: `vivado_task.ps1` (guard: no other Vivado; retries only the intermittent xgui IP-GUI flake, up to `-MaxAttempts` 6;
success = exit 0 + no `ERROR:` + the marker `RPTILE2_STEP_DONE`/`..._REPORT_DONE` + `Build: <b>` in the log) ->
`vivado -mode batch -source red_pitaya_vivado_Z10.tcl -tclargs rptile2 "" [DEV_MODE] ["STOP_AFTER=synth|impl"] "variant=<b>"` ->
`tools/regmap_gen.py --all` (TOMLs -> `<m>_regs_pkg.sv` + `regmap/<m>.json`), `tools/package_build.py --tcl-vars [--stamp]`
(validates the manifest, prints the Tcl `set` lines, writes the tag on bitstream runs), `source ip/system.tcl`, synth_1, impl_1,
write_bitstream, write_cfgmem (.bin), write_hw_platform (.xsa). Logs: `FPGA/build/logs/<step>_<stamp>_try<n>.log`.
Outputs: `FPGA/build/<b>/` (project), `FPGA/out/<b>/` (reports, `.bit/.bin`, `build_info.json`, `fpga.dtbo`), `FPGA/sdk/<b>/`.
`FPGA/builds/README.md` is the detailed guide (pitfalls, what to run when). Packaged IPs (`component.xml`) are committed: after a
change of an IP's ports or source list run `-Mode ip -Ip rp_x` and commit the result; the tools that read them are not rerun otherwise.
Known flakiness: the xgui flake (retried), automatic hierarchy update can swap the top module of a project opened in the GUI,
a re-packaged IP can report success while the project still uses old RTL (check cell names in the routed netlist).

## 6. Register maps

### 6.1 Source and conventions

`FPGA/regmap/<m>.toml`: `module`, `window`, `description`, `[id]` (`module_id`, `[id.version]` major/minor/patch), `[[enums]]`,
`[[registers]]` (`name`, `offset`, `access` RO/RW/WO, `width`, `reset`, `type` bool/number/select/raw, `format` e.g. `Q3.15`,
`enum`, `persist`, `description`, `[[registers.fields]]` with `bits=[hi,lo]`). Raise the version of a module when its registers change.
`persist = true` opts a register into persistence across reboots (never for pulse/self-clearing bits). Register files are
SystemVerilog `<m>_regs.sv` using `sys_bus_pkg_if`; `rp_<m>.sv` is the packaged wrapper (plain AXI4-Lite wires bridged by `axi4_pkg_slave`).
The modport names `master/slave` of the local interface clones are required by Vivado's Package IP flow.

### 6.2 Generated files (never edit by hand)

`FPGA/rtl/rtl/rp_<m>/<m>_regs_pkg.sv` and `FPGA/regmap/<m>.json` (by `regmap_gen.py`, also every build), and
`board-service/generated/<m>.py` (by `board-service/tools/gen_registers.py`, reads `board-service/build/regmap/*.json`; the task
"Board Service: Dev pipeline" runs all three steps for a chosen build and also syncs `board-service/build/`).

## 7. Board service (`board-service/`)

### 7.1 Layers

1. **Generic**: `GET/PUT /api/reg/{module}/offset/{o}` and `.../name/{register}` (decoded by type; multi-field writes do one read-modify-write),
   `GET /api/reg/{module}`, `GET /api/modules` (modules + the GUI's property/action manifests), `GET /api/build` (manifest, tags),
   `/api/ping`, `/api/ui-settings/{key}`, `WS /ws/registers`. Built on `regmap.py` (loads the JSON) and `state.py` (shared instances, 404/503 helpers).
2. **Typed attributes**: `registers.py` descriptors; `generated/<m>.py` exposes `regs.<name>` (a register or one field of one):
   `regs.gain = 0.5` encodes by the regmap type/format; errors from missing hardware become HTTP 503.
3. **Module routers** `modules/<api>.py` (`asg2, damper, filter, housekeeping, io, iqd, lin, pid, scope`): human-unit endpoints built on level 2.
   Loaded only for the modules the build's manifest lists with an `api` (`build_manifest.api_modules`). Decorators `gui_action(label, doc=)` and
   `gui_property({field: doc|{doc,unit}})` (`gui_action.py`) tag endpoints; `state.build_gui_manifests` collects them for the GUI's auto-generated
   "properties" tables and action buttons. A module without an `api` is reachable through levels 1-2 only. `build_manifest.IMPLIED_API` names modules whose api exists but that older packages do not list (pid).
4. **Level-4 GUI panels** are in the frontend (section 8).

### 7.2 Hardware access

`uio_access.py`: each module's window is a `generic-uio` device found by **physical address** (`/sys/class/uio/uioN/maps/map0/addr`
vs the manifest's window), mmap'd 32-bit read/write. `mock_uio_access.py` (`RPTILE2_MOCK_HW=1`): in-memory registers starting at
their reset values; persistence and WebSocket notifications still work. Mock hardware does not simulate arming, sums or status changes.

### 7.3 Persistence (`persistence.py`)

Writes to registers marked `persist` are recorded after every successful hardware write and flushed once per HTTP request (middleware) to
`persisted_registers.json` (`{module: {offset: value}}`; the router is stored as `router@<build id>` because its selections mean different
things per build). `apply_all()` replays at startup; modules can add restorers (`persistence.register_restorer`, e.g. damper defaults).
`persisted_blobs.json` holds non-register state (`ui.*` GUI settings, the housekeeping board note, the ASG waveform per channel and its always-on flag, the linearizer table). Both files and `asg_waveforms/` are git-ignored.
A stale regmap JSON on a reused window would replay values onto the wrong module (installer pushes JSONs from the build package for that reason).

### 7.4 Other files

`build_manifest.py` (reads `$RPTILE2_BUILD_DIR` or `board-service/build/`), `calib.py` (reads the factory-calibration EEPROM, programs `io` gain/offset at
startup), `trigger_bus.py`, `ws_broadcast.py` ("module X changed" invalidation, not data), `waveform_library.py` (named custom ASG waveforms).
`board-service/build/` in git = the development build of `cold_damping` (refresh with the Dev pipeline task).

### 7.5 Deployment on the board

`/opt/rptile2/board-service/` (code, `build/`, `static/`), `/opt/rptile2/venv/` (venv with `--system-site-packages` because numpy is not on PyPI for armv7l),
`/opt/rptile2/wheels/` (offline install), `/opt/rptile2/fpga.bin|dtbo`, systemd units `rptile2-boardservice.service` (port 8000) and
`rptile2-bitstream-autoload.service` (optional, ordered after the vendor's startup service; loads the bitstream through `overlay.sh`).
Restart with `systemctl restart rptile2-boardservice`, not by killing the process (systemd respawns it).

### 7.6 Scope and the capture daemon

The oscilloscope writes 4 channels by DMA ping-pong into a reserved DDR region (size set by the installer: `set_dma_reservation_mb`).
`modules/scope.py` configures everything non-time-critical, spawns `capture-daemon` once per capture (arm -> wait for interrupt -> ack/re-arm loop,
N chunks per channel; chunks <= 16 MB), then reads the buffers itself with a numpy mmap. Live preview = repeated single-buffer captures over
`/api/scope/preview` (WebSocket); the spectrum (PSD) is computed in the browser (`frontend/src/spectrum.js`). The daemon binary is built **on the board**; the
installer compares the sha256 of `main.cpp` with the recorded `capture_daemon.built_from`. Simulation test: `capture-daemon/test/daemon_sim_test.cpp`
(`g++ -std=c++17 ... && ./daemon_sim`, Linux/WSL).

### 7.7 Environment variables

`RPTILE2_MOCK_HW=1` (mock registers), `RPTILE2_BUILD_DIR` (another build folder), `BOARD_SERVICE_URL` (vite proxy target, default `http://localhost:8000`),
`VIVADO_EXE`/`XSCT_EXE` (override the tool launchers), `VIVADO_TASK_NO_GUARD=1` (testing the guard only).

## 8. Frontend (`frontend/`)

Vue 3 (script setup) + Quasar 2 (dark), Vite 5, Plotly (`plotly.js-dist-min`), Vue Flow (router picture). No router, no store library: tabs are a registry.
- `src/tabs.js`: `MODULE_TABS` = every tab the GUI knows (`name`, `label`, `sublabel`, `moduleName`, optional `component` = level-4 panel). `App.vue` shows a tab
  iff its module is in the loaded build's regmap; the manifest may override label/sublabel. Without `component` a tab shows the generated properties table, the
  generated actions and the raw register drawer.
- `src/composables/`: `useBuild` (`/api/build`), `useRegmap`, `useRegisterSync` (WebSocket invalidation), `useBoardSetting` (`ui-settings`), `useWaveformLibrary`.
- Level-4 panels (`src/components/tabs/*Tab.vue`): `DamperTab.vue`, `IqdTab.vue` and `PidTab.vue` are the diagram style: a fixed design space scaled to the window, one card per
  computation with its equations, arrows for the data flow (faded when a path is unused), parameter fields next to their blocks, switches that apply at once,
  numeric fields that apply on Enter/blur (a field being edited is never overwritten by the 1 s poll), sticky-flag chips. Selectors (the reference of iqd, its two outputs, the PID setpoint) are columns of outlined "pads", one per source with its own arrow, the lit pad in use and one arrow leaving the column. `PidTab.vue` also draws the controller's frequency response (`src/dsp/pidResponse.js`, with the pipeline latency and an extra delay entered by the user) and the relay auto-tuning. Keep that pattern for new panels.
- Router picture: `RouterTab.vue`, `RouterModuleBlock.vue`, `routerSourceLabels.js` (captions of the tile sources come from the manifest), `routerDefaultPresets.json` (the hand-arranged default presets, per build id; builds without an entry start from the templates in `RouterTab.vue`, each marked with the builds it belongs to and the ones it seeds).
- Production: `frontend/build_and_stage.ps1` builds and copies `dist/` to `board-service/static/` (git-ignored; the installer pushes it). Dev: `npm run dev` proxies `/api`
  and `/ws` to the service. Tests: `node frontend/test/spectrum.test.mjs`, `node frontend/test/pidResponse.test.mjs`.

## 9. Installer (`installer/installer.py`)

Tkinter, `paramiko` over SSH/SFTP, Windows-oriented. `BoardConnection` does everything: detect state, install/update the service (copies code, builds the venv,
downloads wheels **on the PC** for the board's architecture, installs them offline), upload a build package (`upload_build`: `fpga.bin`, `fpga.dtbo`, and the manifest + regmaps into a **staging** folder; the service keeps using the old ones),
reload the bitstream (`reload_bitstream`: `overlay.sh`, then the staged manifest + regmaps replace `build/` and the service restarts), startup mode, autoload unit, DMA reservation, capture-daemon upload + build on the board, clock sync (the board has no RTC),
`switch_to_rptile2_mode` / `switch_to_standard_mode` (the second is a faithful undo: stops our service, restarts the vendor's `redpitaya_nginx`), and
`wait_for_build_served` (polls `GET /api/build` until it reports the chosen build). Packages are listed from `installer/bitstreams/` (git-ignored; release assets).
The installer reads everything relative to its own folder (`../board-service`, `../capture-daemon`).

## 10. Tasks and tests

`.vscode/tasks.json` (PowerShell): "FPGA: Build (pick build and step)" (asks the build first, then the step), "FPGA: Status", "FPGA: Package IP",
"Tests: Run xsim testbenches (pick group)", "Board Service: Dev pipeline (pick build)", "Board Service: Dev server" (+ mock), "Frontend: Dev server",
"Frontend: Build & stage", "Installer: Launch". Adding a build means a folder under `builds/` plus its name in the `buildName` input.

Tests: `FPGA/tbn/tests.json` lists each testbench with its sources and a group (= module); `tools/run_tests.ps1 [-Group a,b|all] [-List]` runs them through
`tools/run_xsim.ps1` (xsim), exit code = number of failures, logs in `FPGA/build/xsim/`. 18 entries: 17 pass, `rp_dma_s2mm_ctrl_tb` is `skip` (needs the FIFO IP
simulation models). The damper/linearizer testbenches compare against the Python models in `FPGA/model/`. Tests are not a build input. Board-side
behaviour (persistence restore, scope captures, tag chip) is checked by hand on a board; there is no automated hardware test.

## 11. How to ...

**Add a register to a module.** Edit `regmap/<m>.toml` (and bump the module's version) -> run `regmap_gen.py --all` -> in `rtl/rtl/rp_<m>/<m>_regs.sv`: storage, reset
value, write case, read case, output port -> thread the port through `rp_<m>.sv` and the core -> extend the testbench -> `Board Service: Dev pipeline`
(updates `board-service/generated/<m>.py`, `board-service/build/`) -> use it in `modules/<m>.py` and the GUI -> if ports changed, `FPGA: Package IP` -> rebuild.

**Add a tile module.** Keep to the tile contract (3.4): packaged IP `rp_<m>` with the standard ports; `regmap/<m>.toml` with the window of the tile (the manifest overrides it);
a testbench in `tbn/` + an entry in `tests.json`; a manifest in `builds/<b>/` (module with `ip`, `region`, `api`; `router.blocks`); optional `board-service/modules/<m>.py`
+ `generated/<m>.py`; a `tabs.js` entry (+ panel); `FPGA: Package IP` for the IP; `bd` check, then `all`.

**Add a build.** `builds/<b>/manifest.toml` (copy `iqd_pid` for the common part), add `<b>` to `buildName` in `.vscode/tasks.json`, run `bd` then `all`; check `wns_ns` in the package.

**Change the router.** Registers in `router.toml` + `router.sv`, the enum in the toml, `routerSourceLabels.js`, the manifests' `router.blocks`, `system.tcl` wiring of the new port.

**Add a GUI panel.** `src/components/tabs/<M>Tab.vue` in the diagram style (copy `IqdTab.vue`), a `component` entry in `tabs.js`, endpoints with `gui_property` in
`modules/<m>.py` (they also fill the generated table), `GET /api/<m>/config` for one-call polling.

## 12. Where things stand (2026-11-30) and open items

- Builds (note: the FPGA working tree has since changed `iqd_filter.sv`, `iqd_lpf_stage.sv`, `iqd_pfd.sv`, uncommitted; `iqd_pid_1126_1810` predates it, `cold_damping` does not contain these files): `cold_damping_1126_1903` (tag `0x7992966E`) and `iqd_pid_1126_1810` (`0x1CC32D60`), both from FPGA `8333507`, clean tree, timing met.
- Tested on a board: the common part and `cold_damping` modules (scope, ASG, router, filters; the damper with real signals is still on the list). `iqd_pid` is simulated and mock-tested
  only. pid has an `api` module (`modules/pid.py`) and a panel (`PidTab.vue`), both mock-tested only. The September hardware-test list (persistence restore, ASG always-on, mixer latency, `chunks_per_channel=2` timeout, linearizer table persistence)
  is not closed.
- First alpha release in preparation (see `RELEASE_PREP.md`): MIT licence for this repo (the FPGA repo stays BSD); the three pyrpl-derived iqd files were rewritten from scratch on 2026-11-30 (needs a rebuild of `iqd_pid` and a board test before release); FPGA branch `cold-damping` not pushed.
- Ideas not done: iqd shift range reduction (only if timing gets tight), PS7 GP1 removal, a resume feature for Vivado steps (decided against), quench/scheduler for the damper, labhub integration.
- Docs: `docs/`. The author's private design notes (a decision log, per-module notes) live in a git-ignored Obsidian vault `rptile2/`; comments in the code that cite `Plan.md` or `Scope module.md` refer to it.
