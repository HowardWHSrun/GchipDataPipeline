# G-chip probe maps

`NET-EBL-4-512_GCv2` (GChip, B4-NR3) uses the same channel numbers as
`configs/channel_map.csv` in gcv2-stimulation-analysis: its
`device_channel_indices` are the Trodes `hwChan` numbers, which the GChip `.rec`
header lists as 0–511 in file order.

Neo 0.13.1 (the version gcv2-stimulation-analysis pins) names channels by those
numbers. Neo ≥ 0.14 does not: the GChip header has `chanPerChip="0"`, so it
assumes 32-channel Intan chips and gives file position `p` the id
`(p % 16) * 32 + p // 16`. Checked on the B4-NR3 20261120 `.rec`: the samples are
the same, only the names differ. Every `.rec` in this package is therefore opened with
`rec2nwb.utils.spikegadgets.read_rec`, which renames the channels of a
`chanPerChip="0"` file back to the header's `hwChan`. The map needs no
conversion. Always open `.rec` files with `read_rec`, never
`se.read_spikegadgets` directly.

**Channel names in older B4-NR3 NWBs differ.** NWBs converted before 2026-12-11
put contacts from all four shanks into every shank NWB, at wrong positions;
reconvert them. NWBs converted from 2026-12-11 to 2026-12-13 have the right
contacts and positions, but their channel names are Neo's ids, not `hwChan`.
Neo id `c` is `hwChan` `(c % 32) * 16 + c // 32`.

Within-shank geometry is still in doubt for shanks 0, 2 and 3. Same-column
neighbours correlate, but the middle column does not line up with the outer
columns at any small depth offset (it does on shank 1). Check the source map's
column assignment with the probe documentation before trusting depth on those
shanks.

New ProbeInterface maps can use `.probeinterface.json` or `.json`, with 2D positions
in `um`, integer shank IDs, and explicit device channel indices (`-1` denotes an
unconnected contact). Device channel indices must be unique across the group.
Use globally unique shank and contact IDs when supplying multiple probes.

NWB conversion saves contact ID, shape, JSON shape parameters, shank ID, and
original acquisition index as electrode columns. Pipeline NWB readers restore
the ProbeInterface geometry using `rec2nwb.utils.nwb_recording.read_nwb_recording`.
Older NWBs continue to load with their existing locations; they do not gain
contact geometry retroactively.

Run regression checks from the repository root:

```console
python -m unittest discover -s tests -p "test_rec_channels.py" -v
```
