# Accuracy test of the lab's sorting pipeline (14 Dec 2026)

**Question:** is the lab's current sorting pipeline good?

**Answer:**
- The sort is good.
- The labels are good.
- The merge step is not reliable: in 2 of 8 runs on the same sort it joined two different neurons.
- SpikeInterface's `x_contaminations` merge gave the right answer in all 8 runs.

So [pipeline V1](../README.md) keeps the sort and swaps the merge.

## How the test works

On a real recording nobody knows which spikes belong to which neuron, so a sort can't be scored. So the test plants known neurons:

1. **Take a real G-chip recording:**
   - B3-2R1, 3 Dec 2026, Lab Tools;
   - shank index 2, first 300 s, 128 contacts.
2. **Add 24 made-up neurons** with known spike times:
   - spike sizes 40–200 µV, firing 2–15 Hz;
   - SpikeInterface `generate_hybrid_recording`, seed 7.
3. **Run the lab's pipeline unchanged:**
   - **Sort:** Xiaorong's [`MsSorting.py`](../../preprocessing/sorting/recording/MsSorting.py) with the settings of `MsSortingFiles.example.json`. It does artifact repair, median reference, 300–6000 Hz filtering and whitening, then MountainSort 5 scheme 2. The only addition is a fixed seed.
   - **Clean-up:** tripleatom's [`curation_lazy.py`](https://github.com/tripleatom/SpikeSorting/blob/main/curation/curation_lazy.py), in two parts:
     - SUA / MUA / Noise labels;
     - its merge of split units (Wu et al. limits), on the SUA and MUA units.
4. **Score each made-up neuron.** Take the sorted unit that matches it best and compute its accuracy: spikes found ÷ (found + missed + extra). A neuron counts as **found** at accuracy 0.8 or more.
5. **Repeat the clean-up 8 times on the same sort.** Only Python's set order differs between runs (`PYTHONHASHSEED=1…8`).

## Results

| Step | Made-up neurons found (of 24) | Mean accuracy | Precision | Runs |
|---|---|---|---|---|
| Sort alone (52 units, 14 min on a Mac) | 18 | 0.87 | 0.96 | 8 of 8 |
| Sort + the lab's clean-up | **20** | 0.89 | 0.96 | 6 of 8 |
| Sort + the lab's clean-up, with one wrong merge | 18 | 0.83 | 0.90 | 2 of 8 |
| Sort + `x_contaminations` merge | **20** | 0.89 | 0.96 | 8 of 8 |

Precision is the share of a unit's spikes that really belong to its neuron.

- **Splits fixed.** The sort cut neurons #9 and #6 in two. Each half held only part of the spikes, so its accuracy stayed under 0.8. Both merges rejoined them.
- **Missed.** The 4 smallest neurons (46, 61, 63 and 71 µV) were missed in every run. They are close to the noise; no merge or label can recover them.
- **Labels.** All 20 found neurons were labelled SUA. The other units are the recording's own activity: real neurons in the mouse, plus noise. There is no right answer for those.

- **Spike shapes.** In the right merges, the two pieces of a neuron draw on top of each other. In the wrong merge, the shapes of #14 and #19 clearly differ (`make_figures.py` draws them).
- **Why the wrong merge happens.** #14 and #19 sit 13 µm apart. They only just pass the merge limits: shape match r = 0.80 (limit 0.8) and size ratio 1.47 (limit 1.5).
- **Why it happens only sometimes.** `run_merge_pass` walks the pairs in `list(set(...))` order and keeps the first unit of each merge as the group's face. When #19's small 26-spike piece is the face, the pair fails the limits. When its large piece is, the pair merges.
- **What `x_contaminations` did.** It joined the two big splits and never the wrong pair. It left 3 tiny pieces (21–33 spikes) unjoined, which changes no result.

| Run (`PYTHONHASHSEED`) | Found after the lab's clean-up | Wrong merge |
|---|---|---|
| 1, 3, 4, 5, 7, 8 | 20 | no |
| 2, 6 | 18 | yes: #14 + #19 |

## Earlier tests the same day

The scripts for these are not in this repository yet; only the results are summarized here.

- **Sorter settings.** A copy of the lab's default settings, without artifact repair, found 17 of 24. A 50 µm radius found 18 and a 75 µm radius 17, so neither setting is better.
- **Bad-channel check** (correlation above 0.9, and noise compared with the shank) on a 2 Dec recording:
  - It found all 9 known shorted pairs.
  - It flagged all 16 channels of a broken converter on its own; an earlier check had to leave them out by hand.
- **Blind AI check:**
  - **Task:** an agent saw 30 unit cards, their metrics and the [written rules](../CURATION_RULES.md). It took 11 minutes.
  - **Results:** it labelled 5 of 5 made-up neurons SUA, including one the rules called MUA. It sent 0 units to a person.
  - **Rule gaps it found:** ringing, a hard SNR edge, small spike counts and the bleed distance. These are now in the rules.

## Limits

- One shank of one 5-minute recording.
- The made-up neurons are clean copies of one shape each, which is easier than real neurons.
- The probe map is not yet checked on the hardware. The made-up neurons follow the map, so this test can't catch a wrong map.

## Note for `preprocessing/`

With SpikeInterface 0.101, the waveform step crashed when run with several jobs. Each worker rebuilds the artifact-repair recording and asks for `sorting.__version__`, which the package doesn't define.

- The test sets a label in its own process and runs with one job; nothing in `preprocessing/` was changed.
- A one-line `__version__` in `preprocessing/sorting/__init__.py` would fix it.

## Run it again

```bash
# environment: spikeinterface 0.101, mountainsort5, probeinterface (the lab's sorting environment)
python analysis/accuracy_test_2026-12-14/current_pipeline_test.py WORK_DIR result.json \
  --curation PATH/TO/SpikeSorting/curation/curation_lazy.py \
  --recording PATH/TO/B3-2R1_20261203_135211.dat --map PATH/TO/builtin_maps.json
for k in 1 2 3 4 5 6 7 8; do
  PYTHONHASHSEED=$k python analysis/accuracy_test_2026-12-14/current_pipeline_test.py WORK_DIR results/run_$k.json \
    --curation ... --recording ... --map ...
done
python3 analysis/accuracy_test_2026-12-14/make_figures.py
```

- The first run sorts, which takes about 14 minutes. The repeats reuse that sort.
- The recording and the probe map are not in this repository.
- Each run writes every score, label, merge and spike shape to its JSON. Results stay out of this repository (AGENTS.md rule 9): keep them in `results/` next to this file, which git ignores, or on the lab server. `make_figures.py` draws `figures/` from them.
