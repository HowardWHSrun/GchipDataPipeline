# Pipeline: from a session to shared results

Everyone runs the same steps in the same order. Steps 1–5 happen for every recording; runs with stimulation also go through the stimulation branch.

```text
1 Plan ─► 2 Record ─► 3 Upload (same day) ─► 4 Check ─► 5 QC ─┬─► Recording branch ───┬─► Results ─► Share
                                                              └─► Stimulation branch ─┘
```

## Shared steps

| Step | Who | What happens | Command or tool | Status |
|---|---|---|---|---|
| 1 Plan | person | Know the answers the upload will ask: people, animal, device, gain, reference wiring, stimulation pattern file, other experiments. | the questions: `gchip.py ask` | ready |
| 2 Record | person | Record with Trodes or Lab Tools. Any file name is fine here; keep the `.info.json` / `.events.json` Lab Tools writes next to the recording. | Trodes, Lab Tools | ready |
| 3 Upload | agent or person | Same day. The upload interview: find the files, ask the questions, write the session file, show the new names, upload after a yes (copy, SHA-256 check, `.meta.json`, catalog row). | `gchip.py upload` or the agent steps in AGENTS.md | ready |
| 4 Check | agent | Whole tree and catalog follow the rules; commit and push the catalog. | `gchip.py check --dest …` | ready |
| 5 QC | agent | Lost frames, mains pickup (60 Hz), flat or shorted channels, noise per shank. Output `derived/…/qc_<commit>/qc.json` + one figure. | to be added here | to build |

Step 3 by hand (a person at a terminal):

```bash
python3 tools/gchip.py upload ~/LabTools_recordings
```

Step 3 by an agent (each command's output tells it the next step):

```bash
python3 tools/gchip.py find ~/LabTools_recordings
python3 tools/gchip.py ask FILES...                       # questions for the person
python3 tools/gchip.py session FILES... --people HW,XR --animal r101 --device gc5-1 --system labtools-fpga \
  --experiments none --gain 1 --reference "..." --software "..." --nostim
python3 tools/gchip.py name   FILES... --session S --dest D   # list + confirm code: show it, ask
python3 tools/gchip.py ingest FILES... --session S --dest D --confirm CODE
python3 tools/gchip.py check --dest D
```

Old data from Box or Drive: copy it as received into `incoming/<date>_<source>/` on the server (rclone, checked against Box's SHA-1), then store the recordings that matter with `ingest --nwb`: a lossless NWB copy goes into `raw/` (the original is rebuilt from it byte for byte before it counts) and the original stays in `incoming/` until a person decides. If the server drops in the middle, run the same command with `--resume`: a file already in `raw/` that is not in the catalog is kept only if it is byte-identical. (`ingest --move` renames a staged original into `raw/` instead, for labs that keep originals.)

An original already in `raw/` becomes NWB with `gchip.py to-nwb <raw path>` (shows the plan and a code; run again with `--confirm <code>` after a person says yes). It rebuilds the original from the NWB, checks it against the catalog's SHA-256, then moves the original back to `incoming/` (where it was staged, else `incoming/<date>_raw_originals/`). Nothing is deleted.

The NWB (`tools/nwb.py`, 20 Dec 2026 on) is one file per recording: its `.partN` files joined, dropped packets filled (PCHIP, listed in `invalid_times`), channels stored shank by shank so one shank reads like a file of its own, µV per count = 0.4166 / the session's gain, and the original rebuilds byte for byte. `ingest --nwb` makes it; to make one for local work without uploading:

```bash
python tools/nwb.py convert REC [REC.part2 ...] OUT.nwb --session <session>.session.json
python tools/nwb.py verify OUT.nwb
```

Shank NWBs in place of the recording (older route, from the removed `rec2nwb_interp.py`; one recording per command; the `.rec` stays on the recording computer, its SHA-256 goes in the `.meta.json`):

```bash
python3 tools/gchip.py name   REC --session S --shank-nwb ...sh0.nwb ...sh1.nwb ...sh2.nwb ...sh3.nwb \
  --extra REC_FOLDER/X.DIO bad_channels.txt conversion_list.txt experiment_log.txt
python3 tools/gchip.py ingest (the same) --confirm CODE
```

Where it lands: `--dest` is the shared data folder. Howard's uploads go to `raw/<YYYY>/<session>/`; everyone else sets `"upload_dir"` in `config.local.json` (their own folder under `--dest`, for example `xiaorong_recording`) and uploads go to `<upload_dir>/<animal>/<session>/`. `raw/` and `incoming/` are written only by Howard's account, so `--move` and `to-nwb` (which stash originals in `incoming/`) are his.

`--dest` is a mounted folder (`/Volumes/…`, `Z:\…`) or any [rclone](https://rclone.org) remote (`remote:path`: SFTP to the lab server, Box, Google Drive). Put it in `config.local.json` to leave it out of commands. Data goes from the recording computer to the server directly; a second copy (Box or the server's backup) is made from the server.

## Recording branch: spikes

The sorting and curation steps are planned in [analysis/README.md](analysis/README.md): pipeline V1, a proposal of 14 Dec 2026 with its graph and accuracy test.

| Step (`registry/steps.csv`) | What happens | Status |
|---|---|---|
| `filter` | Channel map; remove the shared signal per shank; band-pass with a linear-phase FIR (257 taps, as in Lab Tools). Never a forward-only IIR filter: it halves spike depth. | exists in Lab Tools, to be wired here |
| `detect` | Threshold = k × noise per channel, lowest point within 0.5 ms. | exists in Lab Tools (`.spikes`), to be wired here |
| `sort` | MountainSort 5 per shank: Xiaorong's `sorting/recording/MsSorting.py`, unchanged, with a fixed seed. 18 of 24 made-up neurons found in the [14 Dec accuracy test](analysis/accuracy_test_2026-12-14/README.md). | in `sorting/`, to be wired to the stored NWB |
| `curate` | Merge split units (`x_contaminations`), label SUA / MUA / Noise by [the written rules](analysis/CURATION_RULES.md), AI check of unclear units, one-page sign-off by a person. The channel map's physical layout is not yet proven on hardware: do not treat map neighbours as real neighbours. | proposal ([pipeline V1](analysis/README.md)) |

## Stimulation branch: responses

| Step | What happens | Status |
|---|---|---|
| `stim-events` | Stimulation times from `.events.json` and the packet flags (bits 7 and 8 mark amplifier-reset samples on the FPGA board). | to build |
| `stim-blank` | Samples written as 2048 during amplifier reset are marked as missing, not as signal. | to build |
| `stim-artifact` | Remove the stimulation artifact; method still to choose. | to decide |
| `stim-response` | Activity around each pulse, by current and channel; compare with the lab's existing GCv2 stimulation analysis where it applies. | to build |

## Results and sharing

- Every step writes to `derived/<YYYY>/<session>/<stem>/<step>_<commit>/` with `params.json` (every setting, the input files' SHA-256, anything skipped).
- Figures and reports for people outside the lab are copied from `derived/` to the shared Drive or Box folder (`figures` step). The server copy stays the reference.

## Sizes to plan for

| Data | One chip, per hour | Eight chips, per hour |
|---|---|---|
| Raw (512 channels × 31,250 samples/s, 1,038 bytes per sample set) | 117 GB | about 934 GB |
| Spikes only (Lab Tools, 4 × noise) | about 1.7 GB | about 13.5 GB |

Raw files stay uncompressed until every reader handles a compressed format.
