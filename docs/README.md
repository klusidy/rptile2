# Documentation

| Page | What |
|---|---|
| [../README.md](../README.md) | the introduction: what rptile2 is, how to try it, how to put it on a board |
| [../AGENTS.md](../AGENTS.md) | the dense technical map: how the repositories, the FPGA design, the board service, the GUI and the installer fit together |
| [tile-contract.md](tile-contract.md) | the contract of the two tiles: ports, resources, rules for a module that goes into one |
| [iqd-lock-in.md](iqd-lock-in.md) | the IQ-demodulation (lock-in) module: data flow, reference, filters, gain and clipping flags, NA mode, PFD |
| [pid.md](pid.md) | the PID controller: signal flow, settings in physical units, the frequency response with delay, relay tuning |

Comments in the code sometimes cite `Plan.md`, `Scope module.md` and similar: those are the author's private
design notes, which are not published; the comment itself says what matters.

In the FPGA repository ([klusidy/RedPitaya-FPGA](https://github.com/klusidy/RedPitaya-FPGA), branch `cold-damping`,
folder `prj/rptile2`):

| Page | What |
|---|---|
| `builds/README.md` | building a bitstream: the VS Code tasks, the build steps, what calls what, pitfalls |
| `regmap/README.md` | the register-map format and generator |
| `regmap/<module>.toml` | every register of a module, with descriptions (the source of the GUI's tables) |
