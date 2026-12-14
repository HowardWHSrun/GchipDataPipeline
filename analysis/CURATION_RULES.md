# G-chip curation rules V1 (draft for Xiaorong to correct)

These rules are the lab's curation judgement, written down. People and the AI check (steps 1 and 5 of [pipeline V1](README.md)) apply the same rules.

- **Numbers:** the limits come from tripleatom's [`curation_lazy.py`](https://github.com/tripleatom/SpikeSorting/blob/main/curation/curation_lazy.py).
- **G-chip notes and fixes:** our own checks on 3, 8 and 14 Dec 2026.

Nothing here is final.

## Channels and shanks (step 1)

A channel is **bad** if any of these hold:

1. **Dead:** much quieter than its neighbours along the same column, and nearly a copy of one other channel.
2. **Shorted:** its 300–6000 Hz signal correlates above 0.9 with one other channel. Keep the channel with the higher spike-band power and mark the other bad. Shorts belong to each probe, so check every recording.
3. **Noisy:** its high-frequency power is far above the rest of its shank (IBL detector).
4. **Outside the brain:** at the surface end of the shank, the channel no longer looks like its neighbours.

A **shank is out** if more than half of its channels are bad, or if it shows no spikes and no local field potential. That means the probe never went in, and its data are dropped.

**Ask a person** if 25–50 % of a shank's channels are bad, or if the detector and the correlation check disagree on more than 5 channels.

## Units (steps 3–5)

**Noise** if any of these hold:

- SNR < 3;
- present in less than half the recording (presence < 0.5);
- ISI violation ratio > 3;
- bleed: the amplitude on a far channel (more than 100 µm from the peak channel) is above 40 % of the peak channel's;
- the waveform is not spike-like: no single clear trough within 0.5 ms on the peak channel, more than 2 large peaks, or a ringing shape;
- ringing shows as a sharp ISI peak at 2–3 ms (one detection per oscillation cycle), which the 1.5 ms ISI window misses;
- it fires only in rare bursts.

**SUA** (one clean neuron) if all of these hold:

- SNR ≥ 5, or SNR 4.5–5 with a clean refractory gap and a stable amplitude;
- ISI violation ratio < 0.2. For units under about 1,000 spikes, judge by the sliding refractory-period contamination instead, so one short interval does not decide;
- firing rate ≥ 0.5 Hz (G-chip value; the lab default is 0.1 Hz, at which ringing noise units passed);
- sliding refractory-period contamination < 0.1;
- amplitude cutoff < 0.1;
- a stable amplitude over time.

**MUA:** a real spike shape that does not pass every SUA test.

**Merging split units** is done for the whole recording by SpikeInterface's `x_contaminations` merge, not unit by unit.

- On 14 Dec it joined every split and never a wrong pair, in 8 of 8 runs.
- The Wu et al. limits in `curation_lazy.py` (r ≥ 0.8, within 25 µm, amplitude ratio < 1.5, ISI after merging < 7 %) joined two different neurons in 2 of 8 runs; see the [accuracy test](accuracy_test_2026-12-14/README.md).
- A single unit card cannot show a split, so the AI check doesn't decide merges.

## G-chip cautions

- **Spikes spread along a column, not across.** In the 3 Dec check, a unit showed at 0.30–0.35 of its size on the next contact along the same column, and at 0 on the other columns, even though those are nearer on the map.
  - Do not reject a unit because its spread looks unphysical.
  - Do not merge across columns because the positions look close.
- **Bridged contacts:** two units on a bridged pair with matching spike times are one neuron. Merge them, or drop the weaker one.
- **The probe map is not checked on hardware.** Treat depth and position as uncertain.
- **Samples written as 2048** during an amplifier reset (stimulation runs) are missing data, not spikes.

## What the AI check sees and returns

**Input:** one unit card (image) and the unit's metrics row. The card shows:

- the waveform on the peak channel and its 8 neighbours;
- the autocorrelogram;
- the ISI histogram;
- amplitude over time;
- firing rate over time;
- the unit's position on the shank.

**Output:** one JSON line:

```json
{"unit": 36, "label": "SUA", "confidence": 0.8, "rule": "SUA: all tests pass", "reason": "clean trough, refractory gap, stable amplitude"}
```

It returns `"label": "person"` when the card contradicts the metrics, for example a good SNR with a ringing shape.
