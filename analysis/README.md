# Sorting and curation pipeline V1

**Status: proposal, 14 Dec 2026, for Xiaorong and tripleatom to review.**

- **Not changed yet:** `sorting/` and tripleatom's SpikeSorting code.
- **Built so far:**
  - the accuracy test below;
  - the [curation rules](CURATION_RULES.md);
  - this graph.

![Sorting and curation pipeline V1](pipeline.svg)

**In short:**
- Keep the lab's sort as it is.
- Replace the merge step with SpikeInterface's `x_contaminations`.
- Add four fixes to the labelling rules.
- Let rules and an AI check label the units, so a person signs off one page per recording instead of checking every unit.

The [accuracy test of 14 Dec](accuracy_test_2026-12-14/README.md) is the evidence for each choice.

## Steps

| # | Step | Uses | Status | Why (14 Dec test) |
|---|---|---|---|---|
| 0 | Record and upload | Lab Tools or Trodes; `tools/gchip.py` (lossless NWB, names, catalog) | working | |
| 1 | Bad-channel check | Shorted pairs (correlation > 0.9), dead and noisy channels, shank in the brain; asks a person only when unclear | to build | Found all 9 known shorted pairs and the broken converter channels on a 2 Dec recording |
| 2 | Sort | [`MsSorting.py`](../sorting/recording/MsSorting.py) as it is (artifact repair, median reference, 300–6000 Hz, whitening, MountainSort 5), with `ms5_seed` set so a file always sorts the same way | in the repo | 18 of 24 made-up neurons; other detection radii were no better |
| 3 | Merge split units | SpikeInterface `get_potential_auto_merge(preset="x_contaminations")` in place of `run_merge_pass` | change | 20 of 24 in 8 of 8 runs; the lab's merge joined two different neurons in 2 of 8 |
| 4 | Label each unit | `curation_lazy.py` `auto_classify` (SUA / MUA / Noise) with the 4 fixes in [the rules](CURATION_RULES.md) | change | All 20 found neurons labelled SUA |
| 5 | AI check | Unit cards of unclear units only, read against [the rules](CURATION_RULES.md); anything it doubts goes to a person | to build | 30 units in 11 min; 5 of 5 made-up neurons right; 0 sent to a person |
| 6 | Person signs off | One page per recording, plus a random 5 % of units | to build | Replaces checking every unit by hand |
| — | Results | `units.nwb` and the one-page report in `derived/<YYYY>/<session>/<stem>/` | to build | |
| B | Accuracy test | 24 made-up neurons in a real recording; rerun after any setting change | [working](accuracy_test_2026-12-14/README.md) | |

## How each unit gets its label

1. **Rules** (step 4) label every unit and mark the unclear ones: near a limit, or contradicting each other.
2. **The AI check** (step 5) reads the card of each unclear unit. It either agrees with the rules or passes the unit to a person.
3. **A person** sees only those units, the one-page summary and a random 5 %. The random sample measures how often the automatic labels are wrong.

Every label keeps who made it (rule, AI or person) and why.

## Not settled

- **Merge:** `x_contaminations`, or tripleatom's merge with a fixed pair order (best match first) and the merged group's own template.
- **Probe map:** check it on the bench before trusting positions. The accuracy test can't catch a wrong map.
- **Real data:** compare the automatic labels with Xiaorong's hand-checked units on one real recording (for example b3-1, formerly m1015) before trusting the AI check.
- **AI check model:**
  - In an agent session, the agent reads the cards itself.
  - Runs with nobody watching need an API key for a vision model.
- **Where it runs:** the Mac, or a lab machine with a GPU on the server's network.
- **SpikeInterface version:** the lab's code is tested on 0.101. A trained unit classifier (UnitRefine) needs 0.102 or later, and Xiaorong's code would need re-testing.
- **Stimulation runs:** blanking and artifact removal come before sorting; see [PIPELINE.md](../PIPELINE.md).

## Reject obvious noise

```text
python analysis/reject_noise.py SESSION_FOLDER --out FOLDER
```

- **Input:** the same session folder as the probe plot below. Nothing in it is changed.
- **Output:** outside this repository. `units_<session>.csv` has every unit with its measurements and the reason it is noise; `keep_<session>.csv` lists the kept units, ready for `plot_units_on_probe.py --units`.
- **Rules:** the noise rules in [CURATION_RULES.md](CURATION_RULES.md) that can be measured, with these differences:
  - SNR uses the larger peak, up or down, so real upward-going spikes are kept.
  - Two rules are added: units that fire together with other shanks (a shared artifact), and glitches a few samples wide with no refractory gap.
  - Not applied: the ISI peak at 2–3 ms, which also rejected units with a clean refractory gap, and "fires only in rare bursts".
- **Limits** are at the top of the script. They were set by eye on six sessions of three animals (Nov–Dec 2026), not tested against known neurons, so look at the kept units.
- It does not merge split units or separate single units from multi-units.

## Plot units on the probe

```text
python analysis/plot_units_on_probe.py SESSION_FOLDER --out FOLDER
```

- **Input:** a session folder written by `MsSorting.py` (`shank0/`, `shank1/`, …). The latest sorting of each shank is used, and nothing in it is changed.
- **Which units:** all of them, noise included. To draw only some, pass `--units` with a CSV of `shank,unit`.
- **Output:** outside this repository; the script refuses a folder inside it.
- **Look:** sizes and colours are set at the top of the script.
- **Positions** come from the GCv2 map, which is not yet checked on hardware.

## Files

```text
analysis/
  README.md                this page
  pipeline.svg             the graph (python3 analysis/make_pipeline_graph.py redraws it)
  CURATION_RULES.md        the written rules for people and the AI check
  reject_noise.py          labels obvious noise units, one CSV per session
  plot_units_on_probe.py   draws each unit's waveform on the probe, one PNG per session
  accuracy_test_2026-12-14/
    README.md              the test and its results
    current_pipeline_test.py   runs the lab's sort and clean-up on made-up neurons
    make_figures.py        draws figures/ from results/ (both stay local; results are never committed)
```
