# Naming scheme

Every G-chip recording on the server has one name, made by `tools/gchip.py`. The name says when, which animal, which chip/probe, which stimulation, what else was going on, which recording system and which run. A program can split it back into those fields, and `gchip.py check` refuses anything that does not follow this page.

## Recording name

```text
<start>_<animal>_<device>_<stim>_<experiments>_<system>_r<run><ext>

20261210-140509_r101_gc5-1_stim-p3fa21c_none_labtools-fpga_r03.dat
```

| # | Field | Rule | Examples |
|---|---|---|---|
| 1 | `start` | Local lab time (America/Chicago) when recording started, `YYYYMMDD-HHMMSS`. Taken from the file itself: Lab Tools `.info.json`, then the time stamp in the original name. Never the upload time or the file's modified time. | `20261210-140509` |
| 2 | `animal` | An ID from [`registry/animals.csv`](registry/animals.csv). `none` for bench or simulated data. `unk` only for old recordings where the animal was never written down. | `r101`, `none` |
| 3 | `device` | The chip/probe assembly, an ID from [`registry/devices.csv`](registry/devices.csv). `unk` only for old recordings. | `gc5-1` |
| 4 | `stim` | `nostim`, or `stim-` plus the pattern ID. The pattern ID is `p` + the first 6 hex characters of the SHA-256 of the pattern CSV that was sent, so the same pattern always gets the same ID. The tool computes it and registers the pattern in [`registry/stim_patterns.csv`](registry/stim_patterns.csv). `stim-unk` only for old recordings where stimulation was never written down. | `nostim`, `stim-p3fa21c`, `stim-unk` |
| 5 | `experiments` | What else was going on, codes from [`registry/experiments.csv`](registry/experiments.csv), sorted, joined with `+`. `none` when nothing else was done; `unk` only for old recordings where it was never written down. | `none`, `saline`, `resistor-load+saline` |
| 6 | `system` | What recorded it, an ID from [`registry/systems.csv`](registry/systems.csv). | `trodes`, `labtools-fpga` |
| 7 | `run` | `r01`, `r02`, … in start-time order within the session folder. | `r03` |
| | `ext` | `.nwb` on the server (`tools/nwb.py`: one file per recording, dropped packets filled, channels stored shank by shank; the original rebuilds byte for byte), otherwise the original file type, lower case: `.rec` `.dat` `.pkt` `.bin` `.spikes`. | `.nwb` |

**No animal ID: the chip ID stands in, written once.** When a recording's animal has no ID of its own, the chip ID is used as the animal ID (Xiaorong, 14 Dec 2026) and appears once: `<start>_<chip>_<stim>_<experiments>_<system>_r<run><ext>`, in folder `<YYYYMMDD>_<chip>/`, with `animal` = `device` = the chip ID in `session.json`. Example: `20261016-152411_v2-b3-1_nostim_none_trodes_r01.nwb`. Every recording uploaded before 14 Dec 2026 is named this way, because none had an animal ID written down. New recordings use the full form with the animal's own ID.

**Animals are named by their chip name** (Xiaorong, 21 Dec 2026): the animal ID is the short chip name written on the cage card, lower case, for example `b3-1` (formerly `m1015`, carrying chip `v2-b3-1`) and `b2-2` (chip `v2-2`). The device field keeps the chip's ID from `devices.csv`, so a name carries both: `20261222-140000_b3-1_v2-b3-1_nostim_none_trodes_r01.nwb`. Each animal's row in [`registry/animals.csv`](registry/animals.csv) also holds `sex` (`m`, `f` or `unk`), `dob` and `surgery_date` (`YYYY-MM-DD` or `unk`); a blank means not filled in yet, and only the person fills them in. When the card gives only the age on delivery, `dob` is the delivery date minus that age, only if the person says so, and the notes say it is an estimate (Xiaorong, 21 Dec 2026: mice are 10 weeks old on delivery).

Characters: lower-case letters, digits, `-` inside a field, `_` only between fields, `+` only between experiment codes. No spaces, no capitals, no dates written any other way.

## Files that travel with a recording

They share the recording's name up to the extension:

| File | Written by | Holds |
|---|---|---|
| `<stem>.meta.json` | `gchip.py` | every field, original file name, size, SHA-256, who uploaded, when, tool version |
| `<stem>.info.json` | Lab Tools | system, gain, mains pickup as Lab Tools saw them |
| `<stem>.events.json` | Lab Tools FPGA stimulation | stimulation commands and times |
| `<stem>.stdout.txt` | Lab Tools FPGA stream | the stream's own log |
| `<stem>.sh<N>.nwb` | `rec2nwb_interp`, removed (shank NWB upload, before 20 Dec 2026; `--nwb` now makes one file that does both) | shank N of the recording; lost packets are filled, so the original cannot be rebuilt from it. Every shank of the recording is uploaded, `sh0` up. In the catalog, one row per shank |
| `<stem>.files/` | the person (`--extra`) | files that go with the recording, under their own names: the Trodes DIO export, `bad_channels.txt`, the conversion list (where gaps were filled), experiment logs (for example a drifting-grating log). Their names and SHA-256 are in `<stem>.meta.json` |

**What a session holds: the recording, or all its shank NWBs.** For each recording, upload either the recording itself (`.rec`/`.dat`, or its lossless `.nwb` with `--nwb`), or every one of its shank NWBs (`--shank-nwb`) with the files that say where gaps were filled (`--extra`: DIO, bad channels, conversion list) and any experiment data. With shank NWBs the recording stays on the recording computer; its name, size and SHA-256 go in `<stem>.meta.json`. Other results (layer maps, ripple maps, sorting) stay local or go to `derived/`.

The stimulation pattern itself is kept once, in this repository, as `stim_patterns/<pattern id>.csv`.

## Folders

```text
gchip_data/                                 on the lab server, never in this repository
  incoming/<YYYY-MM-DD>_<source>/           old data copied as received (Box, Drive), original names
  raw/<YYYY>/<YYYYMMDD>_<animal>_<device>/  Howard's uploads: one folder per session (one animal or bench
                                            set-up and device on one day; <YYYYMMDD>_<chip>/ when the chip
                                            ID stands in for the animal)
    session.json
    <recording files and their sidecars>
  <person>_recording/<animal>/<YYYYMMDD>_<animal>_<device>/   everyone else: their own upload folder
    session.json                                            (config.local.json "upload_dir"), then the
    <recording files and their sidecars>                    animal (the chip ID when it stands in), then
                                                            the session folder, named as in raw/
  derived/<YYYY>/<session>/<stem>/<step>_<commit>/
    params.json                             settings used for this step
    <outputs>
```

- **Who writes where.** `raw/` and `incoming/` belong to Howard's server account; other accounts can read them but not write there. Everyone else uploads into their own folder directly under the data folder (for Xiaorong: `xiaorong_recording/`), set as `"upload_dir"` in `config.local.json` and created and owned by that person's account. `gchip.py` makes every folder inside it; the catalog's `path` column says where each recording is, and `gchip.py check` checks `raw/` and every upload folder named in the catalog. Upload folders follow the same rules as `raw/` below.
- `raw/` is read-only after upload: nothing in it is renamed, edited or deleted. One exception so far: on 14 Dec 2026 every recording was renamed once to carry the chip ID in place of the missing animal ID. Each `meta.json` keeps the earlier name in `renamed_from`; the file contents did not change, and the identifiers stored inside each NWB file still carry the earlier name.
- `derived/` holds everything computed from raw data. `<step>` comes from [`registry/steps.csv`](registry/steps.csv); `<commit>` is the first 7 characters of the analysis code's git commit, so every result says which code made it. A derived folder can always be deleted and rebuilt.

## session.json: what the name cannot hold

Written by the upload interview from the person's answers (`gchip.py upload`, or `gchip.py session` for agents), as `<recordings folder>/<session folder>.session.json`, and copied to the server as `session.json`. The tool refuses to upload while a required field is missing.

| Field | Required | Meaning |
|---|---|---|
| `schema` | yes | `gchip-session-1` |
| `date` | yes | `YYYY-MM-DD` |
| `people` | yes | initials of everyone running the session |
| `animal`, `device`, `system` | yes | registry IDs, as in the name |
| `experiments` | yes | list of experiment codes; `["none"]` when nothing else |
| `reference` | yes | how reference and ground were wired (this changes the signal) |
| `software` | yes | Lab Tools commit or Trodes version |
| `stimulation` | yes | `null` for none, or `{pattern_file, description, clock_khz, reset_ms, …}` |
| `firmware` | no | FPGA design ID, MCU firmware |
| `gain` | yes (from 20 Dec 2026) | chip gain, a whole number from 1: µV per count = 0.4166 / gain. Lab Tools files that give `{left, right}` codes in their `.info.json` keep those, and the question is not asked |
| `notes` | no | anything else: signal generator settings, anaesthesia, events during the session |

Per-run differences (one run with stimulation, the next without; a run in saline) are answered in the interview (`--for FILE nostim`, `--for FILE stim=P.csv`, `--for FILE exp=saline`) and end up in that run's name.

## Adding a new animal, device, experiment or system

A person decides; an agent may add the row only after a person gives the ID and the details, with `python3 tools/gchip.py add animal r101 --set species=rat` (or `device ... --set chip=... --set probe=...`). It goes in the same commit as the first upload that uses it. IDs are short lower-case codes and are never reused or renamed.

## Old recordings

Recordings made before this scheme keep their original names inside `meta.json` (`original_name`). When they are uploaded, missing facts are `unk` (animal, device, experiments) or `stim-unk` (stimulation), written only when a person confirms the fact was never recorded.

Old data from Box or Drive is first copied as received into `incoming/<date>_<source>/` on the server, checked against the source's own checksums. Recordings that belong in `raw/` are then named with `gchip.py ingest --move`, which renames the staged copy into `raw/` (no second copy; the original stays in Box or Drive) and records `staged_at` and its SHA-1 in `meta.json`. Everything else stays in `incoming/` with its original name.
