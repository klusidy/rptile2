# rptile2

A modular, routable FPGA platform for the [Red Pitaya](https://redpitaya.com) STEM-125-14 (the Zynq 7010 version),
with a web GUI and an installer that puts everything on the board for you.

It started as the instrument for a cold-damping experiment (a levitated particle, a quadrant detector, a feedback
force on electrodes), and it is built so that the next experiment can reuse most of it: a signal generator, an
oscilloscope with a big DMA buffer, filters, a router that connects all of them, and two **tiles** where the
experiment-specific modules sit. Different experiment, different tile modules, same everything else.

> **Status: first alpha.** It works on the author's board, with the two builds below. Expect rough edges, little
> documentation outside this repo, and no promises about stability. See "What is tested" at the end.

## The idea in one picture

```
 ADC A/B ──►  IO (calibration, EQ filter) ─┐
 ASG2 (2-channel signal generator) ────────┤
 Filter bank (2 biquads, 2 averagers) ─────┼──►  ROUTER  ──► DAC A/B (via a mixer)
 Tile "small"  ◄── 2 inputs, 2 outputs ───►┤     (a mux per       ──► Oscilloscope (4 channels, DMA to DDR)
 Tile "large"  ◄── 4 inputs, 2 outputs ───►┘      destination)      ──► filter bank, tile inputs
```

Every module is a block with 16-bit streams in and out. You decide in the GUI what is connected to what; the
router is the same in every build. The only thing that changes between builds is **what sits in the two tiles**:

| Build | small tile | large tile | for |
|---|---|---|---|
| `cold_damping` | linearizer (corrects the quadrant detector) | damper (the feedback force) | the cold-damping experiment |
| `iqd_pid` | PID controller | IQ demodulation (lock-in) | lock-in measurements, loops |

A build is one complete bitstream plus a manifest that tells the software what is in it. The GUI builds its tabs
from the manifest, so each build shows only the tabs of the modules it has.

## What is in this repository

| Folder | What | Language |
|---|---|---|
| `board-service/` | The service that runs **on the board**: register access, a small API per module, persistence, the scope capture. | Python (FastAPI) |
| `frontend/` | The web GUI the service serves (tabs per module, the router picture, the scope with a spectrum view). | Vue 3 + Quasar |
| `installer/` | A small desktop app (Windows, tkinter) that installs the board service, loads a bitstream and switches the board between "standard Red Pitaya" and "rptile2" mode. | Python |
| `capture-daemon/` | The little program that does the time-critical part of a scope capture. Built on the board. | C++ |
| `docs/` | Documentation pages (the tile contract, the lock-in module, ...). | Markdown |
| `.vscode/tasks.json` | The tasks you actually run: builds, tests, dev servers. | |
| `RedPitaya-FPGA/` | **A second repository** (not in here): the FPGA design. See below. | SystemVerilog, Tcl |

`AGENTS.md` is the dense technical map of how all of it fits together (written for coding agents, readable by
people who like details).

### The FPGA repository

All the RTL, the register maps, the build scripts and the testbenches live in a fork of Red Pitaya's FPGA
repository, in `prj/rptile2`:

```
git clone https://github.com/klusidy/RedPitaya-FPGA   # branch cold-damping, next to this folder
```

`RedPitaya-FPGA/prj/rptile2/builds/README.md` explains the build in detail (Vivado 2025.1 and Vitis 2025.1 are
needed). You do **not** need it to try the GUI or to install a ready-made build.

## Try it without a board

The board service has a mock mode with an in-memory register file, so you can click through the whole GUI on a
laptop. You need Python 3.11+ and Node.js.

```powershell
# terminal 1: the service, pretending to be hardware
cd board-service
pip install -r requirements.txt numpy
$env:RPTILE2_MOCK_HW = "1"
python -m uvicorn main:app --reload

# terminal 2: the GUI (talks to localhost:8000)
cd frontend
npm install
npm run dev
```

Open the address `npm run dev` prints. `board-service/build/` holds a development build (the `cold_damping`
manifest and register maps), which is what the service loads. In VS Code the same two things are the tasks
"Board Service: Dev server (mock hardware, no board needed)" and "Frontend: Dev server (npm run dev)".

## Put it on a board

You need a Red Pitaya STEM-125-14 on the Ubuntu-based board image, reachable over the network, and a build
package: a folder like `cold_damping_1126_1903/` (`fpga.bin`, `fpga.dtbo`, `manifest.json`, `regmap/`) in
`installer/bitstreams/`. Release downloads contain them; or build your own (below).

```powershell
cd installer
pip install -r requirements.txt
python installer.py
```

Enter the board's address (the stock login is `root` / `root`), connect, pick a build, switch to **rptile2 mode**.
The installer uploads the service and the GUI, builds the capture daemon on the board with its own compiler, loads the
bitstream and starts everything. The GUI is then at `http://<board-address>:8000`. Switching back to **standard
operation** undoes it all and starts Red Pitaya's own web interface again.

The board does not need internet access (the installer downloads the Python wheels on your PC and installs them
offline on the board), but the PC running the installer does.

## Build the FPGA yourself

Needs Vivado + Vitis 2025.1 under `C:\Xilinx\2025.1` and Python 3.11+. Everything goes through one script,
run from VS Code as the task **FPGA: Build (pick build and step)**: pick the build, then the step (`bd` is a
2-minute check of the block design, `all` takes about 20 minutes and ends with a package in
`installer/bitstreams/`). Start Vivado from the task, not from a script of your own: a long run can disconnect a
remote session, and two Vivados on one project break each other.

Tests (xsim, a few minutes): the task **Tests: Run xsim testbenches**.

## Adding your own module

A module is a TOML register list, a few lines of SystemVerilog around a generated address package, and a Python
file if you want a nicer API than raw registers. The register list generates the address constants and the JSON the
service and the GUI read, so there is one source of truth. The steps are in `AGENTS.md` ("How to ...") and in
`RedPitaya-FPGA/prj/rptile2/regmap/README.md`; the contract a tile module has to follow is in [`docs/tile-contract.md`](docs/tile-contract.md).

## Things worth knowing

- **No authentication.** The board service listens on port 8000 without any login: use it on a lab network only.
- **The damper output is off after every restart**, on purpose, and has to be switched on in its tab.
- A build is only trustworthy if it met timing; the build script says so loudly if not, and the package records the
  numbers.
- The GUI header shows the loaded build and warns if the bitstream in the FPGA and the service's build do not belong
  together.

## What is tested

Honest list, as of the first alpha:

- Simulation: testbenches for every module (`Tests: Run xsim testbenches`, 17 pass, 1 skipped), the capture
  daemon against a software model of the DMA, the spectrum code of the GUI.
- On the board: the scope, signal generator, router, filters, installer and service have been run on one board with
  earlier versions of the `cold_damping` build (the damper with real signals, persistence after a reboot and the
  rebuilt `cold_damping` package still have to be checked).
- **Not yet on the board**: the `iqd_pid` build (it builds, meets timing and is tested in simulation and on the
  mock service); the PID has register access only, no panel yet.

## Credits and licence

MIT licence, see [`LICENSE`](LICENSE). The FPGA repository keeps the BSD licence of the Red Pitaya project it is forked from.

Built on [Red Pitaya](https://github.com/RedPitaya)'s open FPGA design (BSD licence). The lock-in module was inspired
by the one in [pyrpl](https://github.com/pyrpl-fpga/pyrpl) (GPL-3.0), whose code it does not contain: its filter and phase
detector are written from scratch and checked against their own models.
