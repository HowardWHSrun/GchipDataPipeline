"""Label the obvious noise units of a sorted session: one CSV per session.

    python analysis/reject_noise.py SESSION_FOLDER [SESSION_FOLDER ...] --out FOLDER

SESSION_FOLDER is what MsSorting.py writes: shank0/, shank1/, ... each with
sorting_results_*/sorting_analyzer. The latest sorting_results_* of each shank is used.
Sorting results are only read. FOLDER must be outside this repository, which is public.

Writes, per session:
    units_<session>.csv   every unit, its measurements, and why it is noise (empty = kept)
    keep_<session>.csv    the kept units (shank, unit), for plot_units_on_probe.py --units

A unit is noise if any of these hold (limits below):
    shared across shanks  nearly all its spikes fall within 1 ms of a spike on another shank,
                          well above chance. Needs two or more sorted shanks.
    SNR                   too small. The larger peak counts, up or down: SpikeInterface's default
                          measures the downward peak only, and fails real upward-going spikes.
    narrow glitch         a few samples wide and no refractory gap. Narrow units with a gap are kept.
    ISI violations        far too many intervals under 1.5 ms
    presence              seen in less than half of the recording
    bleed                 still large far from its peak channel
    shape                 more than two large peaks, or the peak is not at the spike time

This removes obvious noise only. It does not merge split units or tell single units from
multi-units; see CURATION_RULES.md. Look at the kept units before using them.

Needs numpy and spikeinterface (the sorting environment has them).
"""
import argparse
import csv
import sys
from pathlib import Path

import numpy as np
import spikeinterface as si
from spikeinterface import qualitymetrics as qm

REPO = Path(__file__).resolve().parents[1]

# Limits, set on six G-chip sessions of three animals, Nov-Dec 2026.
SYNC_MIN = 0.85          # shared: at least this fraction of spikes coincide with another shank...
SYNC_OVER_CHANCE = 0.2   # ...and this much more than with the spike times shifted
SYNC_MS = 1.0
SYNC_SHIFTS_S = (0.05, -0.05, 0.13, -0.13)
SNR_MIN = 3
GLITCH_WIDTH_MS = 0.155  # width at half height of the largest peak...
GLITCH_ISI = 0.5         # ...with an ISI violation ratio above this
ISI_MAX = 3
ISI_MS = 1.5
PRESENCE_MIN = 0.5
FAR_UM, FAR_MAX = 100, 0.4   # bleed: amplitude beyond FAR_UM, as a fraction of the peak
PEAKS_MAX = 2            # extremes above half of the largest
OFF_CENTRE_MS = 0.5


def half_width(wave, peak):
    """Width of the peak at half its height, in samples"""
    step = 0.05
    fine = np.interp(np.arange(0, len(wave) - 1, step), np.arange(len(wave)), wave * np.sign(wave[peak]))
    below = np.flatnonzero(fine <= abs(wave[peak]) / 2)
    centre = min(int(peak / step), len(fine) - 1)
    left = below[below < centre].max(initial=0)
    right = below[below > centre].min(initial=len(fine) - 1)
    return (right - left) * step


def measure_shank(session, shank):
    """(rows, {unit: spike times in s}) of one shank"""
    run = sorted((session / f"shank{shank}").glob("sorting_results_*/sorting_analyzer"))[-1]
    analyzer = si.load_sorting_analyzer(run, load_extensions=False)
    if analyzer.get_extension("templates") is None or analyzer.get_extension("noise_levels") is None:
        sys.exit(f"STOP: no templates or noise levels in {run}")
    fs, duration = analyzer.sampling_frequency, analyzer.get_total_duration()
    snr = qm.compute_snrs(analyzer, peak_sign="both")
    isi = qm.compute_isi_violations(analyzer, isi_threshold_ms=ISI_MS).isi_violations_ratio
    presence = qm.compute_presence_ratios(analyzer)
    extension = analyzer.get_extension("templates")
    contacts = analyzer.get_channel_locations()[:, :2]
    rows, trains = [], {}
    for unit, template in zip(analyzer.unit_ids, extension.get_templates()):   # samples x channels
        height = np.abs(template).max(0)
        channel = int(height.argmax())
        wave = template[:, channel]
        peak = int(np.abs(wave).argmax())
        turns = np.flatnonzero(np.diff(np.sign(np.diff(wave)))) + 1
        far = np.linalg.norm(contacts - contacts[channel], axis=1) > FAR_UM
        trains[unit] = np.sort(analyzer.sorting.get_unit_spike_train(unit)) / fs
        rows.append(dict(
            shank=shank, unit=unit, spikes=len(trains[unit]), rate_hz=len(trains[unit]) / duration,
            peak_uv=wave[peak], snr=snr[unit], isi_ratio=isi[unit], presence=presence[unit],
            width_ms=half_width(wave, peak) / fs * 1e3,
            large_peaks=int((np.abs(wave[turns]) > height[channel] / 2).sum()),
            off_centre_ms=(peak - extension.nbefore) / fs * 1e3,
            far_amplitude=height[far].max(initial=0) / height[channel]))
    print(f"  shank {shank}: {len(rows)} units, {run.parent.name}")
    return rows, trains


def coincident(train, others):
    """Fraction of the spikes in train with a spike of others within SYNC_MS"""
    after = np.searchsorted(others, train)
    gap = np.minimum(np.abs(train - others[np.clip(after - 1, 0, len(others) - 1)]),
                     np.abs(train - others[np.clip(after, 0, len(others) - 1)]))
    return float(np.mean(gap < SYNC_MS / 1e3))


def reasons(row):
    checks = [
        ("shared across shanks", row["sync"] != "" and row["sync"] > SYNC_MIN
         and row["sync"] - row["sync_chance"] > SYNC_OVER_CHANCE),
        (f"SNR<{SNR_MIN}", not row["snr"] >= SNR_MIN),
        ("narrow glitch", row["width_ms"] < GLITCH_WIDTH_MS and row["isi_ratio"] > GLITCH_ISI),
        (f"ISI viol>{ISI_MAX}", row["isi_ratio"] > ISI_MAX),
        (f"presence<{PRESENCE_MIN}", row["presence"] < PRESENCE_MIN),
        ("bleed", row["far_amplitude"] > FAR_MAX),
        ("shape", row["large_peaks"] > PEAKS_MAX or abs(row["off_centre_ms"]) > OFF_CENTRE_MS),
    ]
    return "; ".join(name for name, hit in checks if hit)


def label(session, out):
    print(session.name)
    shanks = sorted({int(p.parents[1].name[5:]) for p in session.glob("shank*/sorting_results_*/sorting_analyzer")})
    if not shanks:
        sys.exit(f"STOP: no shank*/sorting_results_*/sorting_analyzer in {session}")
    rows, trains = [], {}
    for shank in shanks:
        shank_rows, trains[shank] = measure_shank(session, shank)
        rows += shank_rows
    others = {s: np.sort(np.concatenate([t for o in shanks if o != s for t in trains[o].values()] or [[]]))
              for s in shanks}
    if len(shanks) < 2:
        print("  NOT CHECKED: only one sorted shank, so shared artifacts cannot be found")
    for row in rows:
        train, other = trains[row["shank"]][row["unit"]], others[row["shank"]]
        row["sync"] = row["sync_chance"] = ""
        if len(train) and len(other):
            row["sync"] = coincident(train, other)
            row["sync_chance"] = float(np.mean([coincident(train, other + s) for s in SYNC_SHIFTS_S]))
        row["noise"] = reasons(row)
    kept = [r for r in rows if not r["noise"]]
    for shank in shanks:
        print(f"  shank {shank}: kept {sum(r['shank'] == shank for r in kept)} "
              f"of {sum(r['shank'] == shank for r in rows)}")
    print(f"  total: kept {len(kept)} of {len(rows)}")

    out.mkdir(parents=True, exist_ok=True)
    for name, content, columns in (("units", rows, list(rows[0]) if rows else ["shank", "unit", "noise"]),
                                   ("keep", kept, ["shank", "unit"])):
        path = out / f"{name}_{session.name}.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows({k: round(float(v), 4) if isinstance(v, (float, np.floating)) else v
                              for k, v in r.items()} for r in content)
        print(f"  saved {path}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("sessions", nargs="+", type=Path, metavar="SESSION_FOLDER")
    p.add_argument("--out", required=True, type=Path, metavar="FOLDER")
    args = p.parse_args()
    if args.out.resolve().is_relative_to(REPO):
        p.error("--out must be outside this repository: results are never committed (AGENTS.md rule 9)")
    for session in args.sessions:
        label(session, args.out)


if __name__ == "__main__":
    main()
