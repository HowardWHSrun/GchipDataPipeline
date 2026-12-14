# Preprocessing

Converting, screening and sorting G-chip recordings. Copied on 2026-12-13 from the lab's
SpikeSorting repository (working-tree state, including its uncommitted changes), keeping only the
SpikeGadgets `.rec` path, the G-chip probe map and the files needed to run them. Left in
SpikeSorting: the tests, the map generator and source map (`make_gcv2_channel_id_map.py`,
`NET-EBL-4-512_GCv2.json`), the GPU backend (`ms5_gpu.py`; `"ms5_backend": "gpu"` will not work
here) and the bad-channel classifier (`auto_bad_ch.py`).

```text
preprocessing/
  local_config.py        reads machine paths from ../config.local.json (never committed)
  rec2nwb/
    rec2nwb_interp.py    .rec -> per-shank NWB (the conversion script)
    utils/               everything it uses: read_rec (spikegadgets), lazy direct recordings
                         with no NWB (direct_recording), DIO/gap export (trodes_dio_gui),
                         per-animal rate and gain (acquisition), probe loading (probes)
      mapping/           NET-EBL-4-512_GCv2 probe map; see mapping/README.md before trusting depth
      device_types.json  animal -> probe map
      params.json        default sampling rate for .rec files
  bad_ch_screen/         screen_bad_ch.py (interactive bad-channel screen, with suggestions)
  sorting/
    recording/           MountainSort 5 per shank (MsSorting.py) with lazy artifact repair
    stimulation/         empty for now
```

## Running

Use an environment with spikeinterface, mountainsort5, pynwb and probeinterface (the lab uses the
`ms10` conda env). Every script puts `preprocessing/` on `sys.path` itself, so run them by path:

```bash
python preprocessing/rec2nwb/rec2nwb_interp.py
python preprocessing/bad_ch_screen/screen_bad_ch.py
python preprocessing/sorting/recording/MsSorting.py      # reads MsSortingFiles.local.json
```

### What a conversion writes into each shank NWB

`rec2nwb_interp.py` starts with the upload interview's questions: who, animal, device, system,
stimulation, experiments, reference wiring, software and notes. The answers are saved as
`<recording folder>/<session>.session.json`, the same file `gchip.py` uploads with. If the file
already exists, it is shown and kept if you say so. A script calling `process_folder` uses
`config["session_file"]` or that file; with neither, and nobody at the terminal, it warns and
writes the NWB without session metadata.

Each `…sh<N>.nwb` then carries:

- **Identity:** identifier `<pipeline name>.sh<N>` (the name the upload will give the recording),
  `session_id`, the people, device, reference, experiments and their meanings, and keywords.
- **Provenance:** `source_script` with the converter's git commit, plus `notes` (JSON) with the
  µV/count and rate and where each came from, the interpolation method, the bad channels left
  out, and the session answers.
- **Filled samples:** `conversion_list.txt` lists every PCHIP-filled gap in NWB sample numbers.
  The same list, read back from that file, is the NWB's `invalid_times` table (tag `interpolated`;
  columns `start_sample`, `n_samples`, `source_file`, `trodes_timestamp_before`).
- **Trodes time:** `processing/trodes_time/source_files` gives each recording's first NWB sample
  and the Trodes timestamp of that sample. Gaps are filled, so one NWB sample is one timestamp
  tick: `timestamp = first_trodes_timestamp + (sample - nwb_start_sample)`. DIO times map to NWB
  samples the same way, so the per-packet timestamps are not stored.

For sorting, copy `sorting/recording/MsSortingFiles.example.json` to `MsSortingFiles.local.json`
next to it and fill in the paths. `sortout` can be left empty there and set once in
`config.local.json`.

## Bad-channel screen

`screen_bad_ch.py` shows a shank in columns of 32 channels (4 columns for a 128-channel G-chip
shank), surface first. y = 0 is the probe tip, so the labels show µm above the tip. Each column has
its own checkboxes; Select All covers the whole shank.

## Bad-channel suggestions

`screen_bad_ch.py` colours channels that SpikeInterface's neighbour comparison
(`detect_bad_channels`, `coherence+psd`) flags on the first 60 s of each shank: blue = dead, red =
noise, orange = outside the brain. The label is added after the channel name too. Suggestions are never
ticked; you still decide. They are saved as `bad_ch_candidates.json` in the screening output
folder, never next to the recording. The settings are in `rec2nwb/utils/preproc_func.py`
(`find_bad_ch_candidates`). On B4-NR3 20261120 it flagged 7-19 of 128 channels per shank. These
were quiet (about 4 µV against 11 µV) and nearly copied one other channel (r about 0.85), which
fits shorted or disconnected contacts.

## Not yet G-chip-ready

- **Lab Tools files** (`.dat`, `.pkt`, `.bin`, `.spikes`) have no reader yet. Only Trodes `.rec`
  works.
- **G-chip names** from `tools/gchip.py` are not parsed. `session_id.py` and the `.rec` sort order
  still expect `<animal>_<YYYYMMDD>_<HHMMSS>`.
- **Writes next to the recording**: `params.json`, `bad_channels.txt` and the `trodesexport` DIO
  folders are written into the session folder. Run on a working copy, never on `raw/` on the
  server.
- **Output layout** is still `sortout/<animal>/<animal>_<session>/shank<N>/sorting_results_<time>/`,
  not `derived/<YYYY>/<session>/<stem>/sort_<commit>/`.
- **Sampling rate and gain**: G-chip `.rec` headers get both wrong. `rec2nwb/utils/acquisition.py` holds
  the true values per animal (B4-NR3: 31,250 Hz, 0.4166 / 2 = 0.2083 µV per step; GC-v2-2:
  31,250 Hz). The converter, direct sorting and the screen all use it. Add each new G-chip animal
  there. B4-NR3 NWBs converted before 2026-12-13 are labelled 30 kHz and 0.195 µV per step, so
  re-convert them before using their timing or amplitudes.
