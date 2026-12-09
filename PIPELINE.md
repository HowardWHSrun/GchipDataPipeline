# Pipeline: from a session to shared results

Everyone runs the same steps in the same order. Steps 1–5 happen for every recording; runs with stimulation also go through the stimulation branch.

```text
1 Plan ─► 2 Record ─► 3 Upload (same day) ─► 4 Check ─► 5 QC ─┬─► Recording branch ───┬─► Results ─► Share
                                                              └─► Stimulation branch ─┘
```

## Shared steps

| Step | Who | What happens | Command or tool | Status |
|---|---|---|---|---|
| 1 Plan | person | Fill `session.json` before recording: people, animal, device, system, reference wiring, experiments, stimulation pattern. | `python3 tools/gchip.py template > session.json` | ready |
| 2 Record | person | Record with Trodes or Lab Tools. Any file name is fine here; keep the `.info.json` / `.events.json` Lab Tools writes next to the recording. | Trodes, Lab Tools | ready |
| 3 Upload | agent or person | Same day. Show the names, get a yes, then ingest: copy, check the copy (SHA-256), name, write `.meta.json`, add the catalog row. | `gchip.py name …` then `gchip.py ingest …` | ready |
| 4 Check | agent | Whole tree and catalog follow the rules; commit and push the catalog. | `gchip.py check --dest …` | ready |
| 5 QC | agent | Lost frames, mains pickup (60 Hz), flat or shorted channels, noise per shank. Output `derived/…/qc_<commit>/qc.json` + one figure. | to be added here | to build |

Example for step 3:

```bash
python3 tools/gchip.py name   ~/LabTools_recordings/hsdata_20261210_140509.dat --session session.json --dest labserver:gchip_data
python3 tools/gchip.py ingest ~/LabTools_recordings/hsdata_20261210_140509.dat --session session.json --dest labserver:gchip_data --by HW
python3 tools/gchip.py check --dest labserver:gchip_data
```

`--dest` is a mounted folder (`/Volumes/…`, `Z:\…`) or any [rclone](https://rclone.org) remote (`remote:path`: SFTP to the lab server, Box, Google Drive). Put it in `config.local.json` to leave it out of commands. Data goes from the recording computer to the server directly; a second copy (Box or the server's backup) is made from the server.

## Recording branch: spikes

| Step (`registry/steps.csv`) | What happens | Status |
|---|---|---|
| `filter` | Channel map; remove the shared signal per shank; band-pass with a linear-phase FIR (257 taps, as in Lab Tools). Never a forward-only IIR filter: it halves spike depth. | exists in Lab Tools, to be wired here |
| `detect` | Threshold = k × noise per channel, lowest point within 0.5 ms. | exists in Lab Tools (`.spikes`), to be wired here |
| `sort` | MountainSort 5 per shank. | exists in the lab's SpikeSorting copy, to be wired here |
| `curate` | Firing rate, waveform shape, duplicate units. The channel map's physical layout is not yet proven on hardware: do not treat map neighbours as real neighbours. | to build |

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
