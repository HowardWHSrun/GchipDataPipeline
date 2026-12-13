"""Acquisition settings that a SpikeGadgets .rec header gets wrong, per animal.

Used by the NWB converter (rec2nwb_interp), direct sorting (direct_recording) and
the bad-channel screen, so all three read the same samples at the same rate and
in the same µV.
"""

# Actual acquisition rates in Hz when the header is incorrect.
# B4-NR3: the .rec header says 20000; 61,856,704 samples of the 20261120 passive
# recording (started 12:21:45) end at 12:54:44 at 31250 Hz, matching the grating
# log (12:54:45) and the file's last write (12:55:04). 30000 would end at 12:56:07.
ANIMAL_SAMPLING_FREQUENCIES = {"GC-v2-2": 31250.0, "B4-NR3": 31250.0}

# µV per raw step when the header is incorrect. The G-chip header (device
# "echip1") says rawScalingToUv = 0.4166; with the current G-chip setting the
# true value is half that.
ANIMAL_UV_PER_BIT = {"B4-NR3": 0.4166 / 2}

# What the converter has always used for every other .rec (Intan headstages).
DEFAULT_UV_PER_BIT = 0.195
