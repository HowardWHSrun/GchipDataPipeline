# G-chip probe maps

`NET-EBL-4-512_GCv2` (GChip, B4-NR3) uses the same channel numbers as
`configs/channel_map.csv` in gcv2-stimulation-analysis: its
`device_channel_indices` are the Trodes `hwChan` numbers, which the GChip `.rec`
header lists as 0–511 in file order. `tools/nwb.py` checks that order and stops
on a file that lists them otherwise.

`tools/nwb.py` reads this map for every chip whose ID starts with `v2` and writes,
for each channel, its recording channel (`hw_channel`), position, shank, contact ID,
shape and JSON shape parameters into the NWB's electrode table.
`tools/gchip_io.py` (`read_nwb_recording`) rebuilds the ProbeInterface probe
from those columns. NWBs made before 20 Dec 2026 hold positions only and load
without contact shapes.

**Neo names `.rec` channels differently.** Neo ≥ 0.14 sees `chanPerChip="0"` in the
GChip header, assumes 32-channel Intan chips and gives file position `p` the id
`(p % 16) * 32 + p // 16` (checked on the B4-NR3 20261120 `.rec`: same samples,
other names). The pipeline no longer opens `.rec` files with Neo; `tools/nwb.py`
reads the packets itself.

**Channel names in older B4-NR3 NWBs differ.** Shank NWBs converted before
2026-12-11 put contacts from all four shanks into every shank NWB, at wrong
positions; reconvert them. Those converted from 2026-12-11 to 2026-12-13 have the
right contacts and positions, but their channel names are Neo's ids, not `hwChan`:
Neo id `c` is `hwChan` `(c % 32) * 16 + c // 32`.

New maps: `.probeinterface.json` with 2D positions in `um`, integer shank IDs and
explicit device channel indices (each recording channel once).

Regression checks, from the repository root:

```console
python -m unittest discover -s tests -p "test_nwb.py" -v
```
