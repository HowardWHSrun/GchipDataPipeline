# Bad-channel screen and sorting

Screening and sorting G-chip recordings. Copied on 2026-12-13 from the lab's SpikeSorting
repository; since 20 Dec 2026 the conversion is `tools/nwb.py` (one NWB per recording, see
[PIPELINE.md](../PIPELINE.md)) and the old per-shank converter `rec2nwb/` and direct sorting from raw
files are gone. Left in SpikeSorting: the tests, the map generator and source map
(`make_gcv2_channel_id_map.py`, `NET-EBL-4-512_GCv2.json`), the GPU backend (`ms5_gpu.py`;
`"ms5_backend": "gpu"` will not work here) and the bad-channel classifier (`auto_bad_ch.py`).

```text
sorting/
  recording/             MountainSort 5 per shank (MsSorting.py) with lazy artifact repair
  stimulation/           empty for now
tools/
  screen_bad_ch.py       interactive bad-channel screen, with suggestions
  gchip_io.py            reads a recording as one SpikeInterface recording per shank: an NWB from
                         tools/nwb.py, an older folder of shank NWBs, or a raw .rec/.dat (screening)
  local_config.py        reads machine paths from ../config.local.json (never committed)
```

The GCv2 probe map is in [`tools/probe_maps/`](../tools/probe_maps/README.md).

## Running

Use an environment with spikeinterface, mountainsort5, pynwb, probeinterface and scipy (the lab
uses the `ms10` conda env). Every script puts the folders it needs on `sys.path` itself, so run them by
path:

```bash
python tools/nwb.py convert REC [REC.part2 ...] OUT.nwb --session <session>.session.json
python tools/screen_bad_ch.py
python sorting/recording/MsSorting.py      # reads MsSortingFiles.local.json
```

## Reading a recording

`gchip_io.shank_recordings(path)` gives `{shank: recording}`:

- **NWB from `tools/nwb.py`** (one file per recording): all 512 channels stored shank by shank, so a
  shank reads like a file of its own; dropped packets filled. Channel ids are the recording
  channels (hwChan); the probe (positions, shanks, contact shapes) comes from the file.
- **Older shank NWBs** (`…sh<N>.nwb` in one folder, from the removed `rec2nwb_interp.py`): one per
  shank, bad channels already left out.
- **Raw `.rec` or `.dat`**, for screening: read packet by packet with `tools/nwb.py`'s layout (no
  Neo), the same channel ids, the GCv2 probe for chips whose ID starts with `v2`, 31,250 Hz and
  µV per count = 0.4166 / the session's gain when a `*.session.json` is next to the file (else the
  header's 0.4166). Dropped packets are not filled: after one, samples are early. Sort the NWB.

## Digital inputs (DIO)

NWBs that `tools/nwb.py` made from a Trodes `.rec` hold the Din lines, so no Trodes export is needed:

```python
import sys; sys.path.insert(0, "tools")
from nwb import load_dio

sample, seconds, state = load_dio("recording.nwb", 3)   # Din3; first entry = state at the start
on_times = seconds[1:][state[1:] == 1]
```

- `sample` is the NWB sample, so it lines up with spike times, filled gaps included. A change inside a
  gap is at the first recorded packet after it; a pulse that starts and ends inside one gap is lost.
- Checked on B4-NR3 20261120 (33 min, no lost packets): read this way from the `.rec`, all 3,200 changes
  on each of Din3, Din5 and Din6 had the same timestamp and state as the Trodes export.
- Older shank NWBs and Lab Tools `.dat` recordings have no Din lines.

## Sorting

Copy `recording/MsSortingFiles.example.json` to `MsSortingFiles.local.json` next to it.
Each recording's `path` is its NWB (or an old shank-NWB folder); `shanks` is optional (default
all). `sortout` can be left empty there and set once in `config.local.json`. Results go to
`<sortout>/<animal>/<recording name>/shank<N>/sorting_results_<time>_scheme<S>/`, with the artifact
cache in `shank<N>/_artifact_cache/`. Channels in `bad_channels.txt` next to the NWB are left out.

## Bad-channel screen

`screen_bad_ch.py` takes a raw `.rec`/`.dat`, an NWB or a shank-NWB folder, and shows a shank in
columns of 32 channels (4 columns for a 128-channel G-chip shank), surface first. y = 0 is the probe
tip, so the labels show µm above the tip. Each column has its own checkboxes; Select All covers the
whole shank. Channels already in `bad_channels.txt` start ticked. The list is written to
`bad_channels.txt` next to the file; raw files and NWBs use the same channel ids, so one list serves
both (copy it next to the NWB before sorting).

## Bad-channel suggestions

`screen_bad_ch.py` colours channels that SpikeInterface's neighbour comparison
(`detect_bad_channels`, `coherence+psd`) flags on the first 60 s of each shank: blue = dead, red =
noise, orange = outside the brain. The label is added after the channel name too. Suggestions are
never ticked; you still decide. They are saved as `bad_ch_candidates.json` in the screening output
folder, never next to the recording. The settings are in `screen_bad_ch.py`
(`find_bad_ch_candidates`). On B4-NR3 20261120 it flagged 7-19 of 128 channels per shank. These
were quiet (about 4 µV against 11 µV) and nearly copied one other channel (r about 0.85), which
fits shorted or disconnected contacts.

## Not yet G-chip-ready

- **Lab Tools stream files** (`.pkt`, `.bin`, `.spikes`) have no reader. Trodes `.rec` and Lab
  Tools `.dat` work.
- **Writes next to the recording**: the screen writes `bad_channels.txt` next to the file it
  reads. Work on a copy, never on `raw/` on the server.
- **Output layout** is `sortout/<animal>/<recording name>/shank<N>/sorting_results_<time>/`, not
  `derived/<YYYY>/<session>/<stem>/sort_<commit>/`.
- **Gain of older sessions**: sessions written before 20 Dec 2026 have no gain, so their NWBs use
  the header's 0.4166 µV per count; B4-NR3's true value was 0.4166 / 2. Amplitudes in µV of such
  files may be off by the gain; detection is on whitened data and does not depend on it.
