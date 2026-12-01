"""The shared 16-bit trigger bus (Plan.md decision #43): which producer drives which bit.
Consumers (ASG channels, scope channels) select producers with a per-channel bit mask.
Bits 10 (large tile) and 11 (small tile) are the trig_o of the tile modules, bits 12-15 are spare;
none of them is offered by the GUI yet."""

# (name, bit, label for the GUI)
SOURCES = (
    ("ch0", 0, "Scope channel 0 trigger"),
    ("ch1", 1, "Scope channel 1 trigger"),
    ("ch2", 2, "Scope channel 2 trigger"),
    ("ch3", 3, "Scope channel 3 trigger"),
    ("asg_a", 4, "ASG channel A finished a burst"),
    ("asg_b", 5, "ASG channel B finished a burst"),
    ("sw_asg", 6, "Software trigger (ASG)"),
    ("sw_scope", 7, "Software trigger (scope)"),
    ("ext_dio0_p", 8, "External pin DIO0_P"),
    ("ext_dio0_n", 9, "External pin DIO0_N"),
)

BIT_BY_NAME = {name: bit for name, bit, _ in SOURCES}
