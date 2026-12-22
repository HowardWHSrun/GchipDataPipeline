"""Accuracy test of the lab's current sorting pipeline, run with its own code (14 Dec 2026).

Ground truth: the same hybrid as the 14 Dec V1 test. B3-2R1 (3 Dec, Lab Tools .dat), shank index 2, first 300 s,
128 contacts, 24 injected units (40-200 uV peaks, 2-15 Hz, seed 7). The .dat is only read.

Current pipeline, unchanged:
  1. Sort: Xiaorong's MsSorting._sort_shank (GchipDataPipeline/sorting): artifact repair (rolling_std), global
     median reference, 300-6000 Hz, whitening, MountainSort 5 scheme 2, with the sorter_params of
     MsSortingFiles.example.json. Only additions: ms5_seed 7 (repeatable run) and fast_nwb_read off (not NWB).
  2. Extensions as MsSorting._compute_metrics (without its unit plots, which change no number).
  3. Clean-up: tripleatom SpikeSorting curation/curation_lazy.py as it is: auto_classify (SUA/MUA/Noise), then
     run_merge_pass on the SUA+MUA units (Wu et al. criteria).
For comparison on the same sort: the V1 proposal's merge (SpikeInterface x_contaminations).

usage (SpikeInterface 0.101 + MountainSort 5 environment; see README.md):
  python current_pipeline_test.py WORK_DIR RESULT.json --curation PATH/curation_lazy.py \
      --recording PATH/B3-2R1_20261203_135211.dat --map PATH/builtin_maps.json
The recording is a Lab Tools .dat (14-byte header + 512 int16 per frame); it is only read.
The map is the Lab Tools probe map JSON ("probe" rows: channel, shank, x, y).
Repeats: the clean-up depends on Python's set order, so run it with PYTHONHASHSEED=1..8 on one WORK_DIR
(the sort is reused) to see the spread.
"""
import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[2]   # Xiaorong's code: sorting/, with helpers in tools/
sys.path[:0] = [str(REPO), str(REPO / "tools")]
import spikeinterface as si
import spikeinterface.comparison as scmp
import spikeinterface.curation as scur
import spikeinterface.preprocessing as sp
from probeinterface import Probe
from spikeinterface.core import Templates
from spikeinterface.core.generate import generate_sorting, generate_templates
from spikeinterface.generation import generate_hybrid_recording

from sorting.recording.MsSorting import _load_or_compute_artifacts, _sort_shank
import sorting as _lab_sorting
# The lab package has no __version__; SpikeInterface 0.101 reads one when it rebuilds the artifact-repair
# recording (worker processes, loading a saved analyzer). Set a label here only; the lab code is unchanged.
_lab_sorting.__version__ = getattr(_lab_sorting, "__version__", "0+lab")

SHANK, SECONDS, FS, UV = 2, 300, 31250.0, 0.4161
N_UNITS, SEED = 24, 7

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("work_dir", type=Path)
    ap.add_argument("result_json", type=Path)
    ap.add_argument("--curation", type=Path, required=True, help="tripleatom/SpikeSorting curation/curation_lazy.py")
    ap.add_argument("--recording", type=Path, required=True, help="Lab Tools .dat")
    ap.add_argument("--map", type=Path, required=True, help="Lab Tools probe map JSON")
    a = ap.parse_args()
    OUT, RES, CL_PATH, DAT, MAP = a.work_dir, a.result_json, a.curation, a.recording, a.map
    OUT.mkdir(parents=True, exist_ok=True)
    T0 = time.time()


    def say(*a):
        print(time.strftime("%H:%M:%S"), *a, flush=True)


    # 1. one shank of the real recording, as in hybrid_bench.py
    probe_rows = sorted((r for r in json.load(open(MAP))["probe"] if int(r[1]) == SHANK), key=lambda r: (r[3], r[2]))
    cols = [int(r[0]) - 1 for r in probe_rows]
    pos = np.array([[r[2], r[3]] for r in probe_rows], float)
    binf = OUT / f"shank{SHANK}_{SECONDS}s.int16"
    n = int(SECONDS * FS)
    if not binf.exists():
        mm = np.memmap(DAT, dtype=np.dtype([("h", "u1", 14), ("s", "<i2", 512)]), mode="r")
        out = np.memmap(binf, dtype="<i2", mode="w+", shape=(n, len(cols)))
        for i in range(0, n, 1 << 20):
            j = min(n, i + (1 << 20))
            out[i:j] = mm["s"][i:j][:, cols]
        out.flush()
        del out
    rec = si.read_binary(binf, sampling_frequency=FS, dtype="int16", num_channels=len(cols), gain_to_uV=UV, offset_to_uV=0.0)
    probe = Probe(ndim=2, si_units="um")
    probe.set_contacts(pos, shapes="circle", shape_params={"radius": 6})
    probe.set_device_channel_indices(np.arange(len(cols)))
    rec = rec.set_probe(probe)

    # 2. the same 24 known units as the V1 test (same seed, same draws in the same order)
    rng = np.random.default_rng(SEED)
    locs = np.c_[rng.uniform(pos[:, 0].min(), pos[:, 0].max(), N_UNITS),
                 rng.uniform(pos[:, 1].min() + 30, pos[:, 1].max() - 30, N_UNITS),
                 rng.uniform(10, 40, N_UNITS)]
    tpl = generate_templates(pos, locs, FS, ms_before=1.0, ms_after=3.0, seed=SEED)
    peaks = rng.uniform(40, 200, N_UNITS)
    tpl = tpl / np.abs(tpl).max(axis=(1, 2))[:, None, None] * peaks[:, None, None]
    templates = Templates(templates_array=tpl.astype("float32"), sampling_frequency=FS, nbefore=int(1.0 * FS / 1000),
                          probe=probe, channel_ids=rec.channel_ids, unit_ids=np.arange(N_UNITS), is_scaled=True)
    gt = generate_sorting(num_units=N_UNITS, sampling_frequency=FS, durations=[SECONDS],
                          firing_rates=rng.uniform(2, 15, N_UNITS), refractory_period_ms=3.0, seed=SEED)
    hyb, gt = generate_hybrid_recording(rec, sorting=gt, templates=templates, are_templates_scaled=True, seed=SEED)
    hfold = OUT / "hybrid"
    if not hfold.exists():
        hyb.save(folder=hfold, format="binary", n_jobs=6, chunk_duration="1s", progress_bar=False)
    hyb = si.load_extractor(hfold)
    # The lab pipeline reads NWB in volts and scales to uV; give it uV directly, gain 1.
    rec_uv = sp.scale(hyb, gain=UV, dtype="float32")
    rec_uv.set_channel_gains(1.0)
    rec_uv.set_channel_offsets(0.0)
    say("hybrid ready:", N_UNITS, "units; peaks", peaks.round(0).tolist())

    # 3. the lab's sort, as it is
    params = json.load(open(REPO / "sorting/recording/MsSortingFiles.example.json"))["sorter_params"]
    params.update(ms5_seed=SEED, fast_nwb_read=False)
    sort_dir = OUT / "sort"
    sort_dir.mkdir(exist_ok=True)
    (OUT / "artifact_cache").mkdir(exist_ok=True)
    t = time.time()
    if (sort_dir / "sorting_analyzer" / "sorting").is_dir():  # resume: the sort of an earlier run of this script
        # Same filtered recording MsSorting gives the analyzer: artifact repair (from its cache), CMR, 300-6000 Hz
        rep, _, _ = _load_or_compute_artifacts(rec_uv, OUT / "artifact_cache", params)
        rec_filt = sp.bandpass_filter(sp.common_reference(rep, reference="global", operator="median"),
                                      freq_min=300, freq_max=6000, dtype=np.float32)
        saved = si.load_extractor(sort_dir / "sorting_analyzer" / "sorting")
        sa = si.create_sorting_analyzer(sorting=saved, recording=rec_filt, format="memory")
        sort_s = float((sort_dir / "sort_seconds.txt").read_text()) if (sort_dir / "sort_seconds.txt").exists() else -1
    else:
        sa, _ = _sort_shank(rec_uv, OUT / "artifact_cache", sort_dir, params, "hybrid_B3-2R1_shank2", SHANK,
                            remove_artifacts=True)
        sort_s = time.time() - t
        (sort_dir / "sort_seconds.txt").write_text(f"{sort_s:.0f}")
    si.set_global_job_kwargs(n_jobs=1, progress_bar=False)  # one process: no worker rebuilds the recording
    if sa.get_extension("waveforms") is None:
        sa.compute(["random_spikes", "waveforms", "noise_levels"])
    for ext in ("templates", "template_similarity", "spike_amplitudes", "correlograms", "unit_locations"):
        if sa.get_extension(ext) is None:
            sa.compute(ext)
    say("sorted:", len(sa.unit_ids), "units in", round(sort_s), "s")


    def score(sorting, label):
        c = scmp.compare_sorter_to_ground_truth(gt, sorting, exhaustive_gt=True)
        perf = c.get_performance()
        cats = c.count_units_categories(well_detected_score=0.8)
        best = c.best_match_12
        r = {"label": label, "units": int(len(sorting.unit_ids)),
             "found_ge_0p8": int((perf["accuracy"] >= 0.8).sum()), "of": N_UNITS,
             "accuracy_mean": round(float(perf["accuracy"].mean()), 3),
             "recall_mean": round(float(perf["recall"].mean()), 3),
             "precision_mean": round(float(perf["precision"].mean()), 3),
             "split_or_redundant_units": int(cats["num_redundant"]), "overmerged": int(cats["num_overmerged"]),
             "false_positive_units": int(cats["num_false_positive"]),
             "per_unit": {int(u): {"peak_uv": round(float(peaks[int(u)]), 0), "accuracy": round(float(perf.loc[u, "accuracy"]), 3),
                                   "matched": str(best[u])} for u in gt.unit_ids}}
        say(label, {k: v for k, v in r.items() if k != "per_unit"})
        return r


    results = {"setup": __doc__.split("\n\n")[1].replace("\n", " "), "sort_seconds": round(sort_s),
               "sorter_params": params, "scores": []}
    results["scores"].append(score(sa.sorting, "1 current sort (MsSorting, example params)"))

    # 4. the lab's clean-up, as it is (curation_lazy.py)
    spec = importlib.util.spec_from_file_location("curation_lazy", CL_PATH)
    cl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cl)
    cl._analyzer_cache["hyb"] = sa
    cl._metrics_cache_path = lambda rec_name: None
    metrics = cl.load_metrics("hyb")
    labels = {u: cl.auto_classify(m) for u, m in metrics.items()}
    good = [u for u, lab in labels.items() if lab in ("SUA", "MUA")]
    merge_map = cl.run_merge_pass("hyb", good)
    cast = {str(u): u for u in sa.unit_ids}
    groups = {}
    for u, canon in merge_map.items():
        groups.setdefault(canon, []).append(u)
    merges = [[cast[u] for u in g] for g in groups.values() if len(g) > 1]
    kept = sa.sorting.select_units([cast[u] for u in good])
    curated = scur.MergeUnitsSorting(kept, units_to_merge=merges) if merges else kept
    results["labels"] = {k: sum(v == k for v in labels.values()) for k in ("SUA", "MUA", "Noise")}
    results["unit_labels"] = labels
    results["merges_current"] = [[str(x) for x in g] for g in merges]
    results["scores"].append(score(curated, "2 after current clean-up (non-noise units, Wu merge)"))
    sua_units = [cast[u] for u, lab in labels.items() if lab == "SUA"]
    sua_groups = [g for g in merges if any(str(x) in [str(s) for s in sua_units] for x in g)]
    sua_only = sa.sorting.select_units(sorted({*sua_units, *[x for g in sua_groups for x in g]}, key=str))
    sua_only = scur.MergeUnitsSorting(sua_only, units_to_merge=sua_groups) if sua_groups else sua_only
    results["scores"].append(score(sua_only, "3 SUA units only, after current clean-up"))

    # where the known units ended up: the label of the sorted unit that best matches each one
    c = scmp.compare_sorter_to_ground_truth(gt, sa.sorting, exhaustive_gt=True)
    fate = {}
    for g in gt.unit_ids:
        m = str(int(float(c.best_match_12[g])))  # the match series is float when any unit is unmatched (-1)
        acc = float(c.get_performance().loc[g, "accuracy"])
        fate[int(g)] = {"peak_uv": round(float(peaks[int(g)])), "sorted_unit": m,
                        "label": labels.get(m, "not found") if m != "-1" else "not found", "accuracy": round(acc, 3)}
    results["known_unit_labels"] = fate
    found = [v for v in fate.values() if v["accuracy"] >= 0.8]
    results["known_found_labelled"] = {k: sum(v["label"] == k for v in found) for k in ("SUA", "MUA", "Noise")}
    matched = {v["sorted_unit"] for v in fate.values() if v["accuracy"] >= 0.5}
    results["unmatched_units_labelled"] = {k: sum(lab == k for u, lab in labels.items() if u not in matched)
                                           for k in ("SUA", "MUA", "Noise")}
    say("known units found, by label:", results["known_found_labelled"], "| other units:", results["unmatched_units_labelled"])

    # 5. comparison on the same sort: the V1 proposal's merge
    try:
        m2 = scur.get_potential_auto_merge(sa, preset="x_contaminations", resolve_graph=True)
        m2 = [list(g) for g in m2]
        results["merges_x_contaminations"] = [[str(x) for x in g] for g in m2]
        s2 = scur.MergeUnitsSorting(sa.sorting, units_to_merge=m2) if m2 else sa.sorting
        results["scores"].append(score(s2, "4 same sort + x_contaminations merge (V1 proposal)"))
    except Exception as e:  # noqa: BLE001 - report, the main result stands
        results["x_contaminations_error"] = repr(e)
        say("x_contaminations failed:", e)

    # 6. data for the results page: mean waveform of each merged piece on the group's peak channel
    tdata = sa.get_extension("templates").get_data()          # (units, samples, channels), uV, filtered
    uidx = {str(u): i for i, u in enumerate(sa.unit_ids)}
    agree = c.agreement_scores
    nspk = sa.sorting.count_num_spikes_per_unit()
    nbefore = sa.get_extension("templates").nbefore
    figm = []
    for g in merges:
        gs = [str(x) for x in g]
        first = tdata[uidx[gs[0]]]
        ch = int(np.argmax(first.max(axis=0) - first.min(axis=0)))
        pieces = []
        for u in gs:
            col = agree[sa.unit_ids[uidx[u]]]
            k = int(col.astype(float).idxmax())
            pieces.append({"unit": u, "spikes": int(nspk[sa.unit_ids[uidx[u]]]), "label": labels.get(u),
                           "known": k, "agreement": round(float(col.max()), 3),
                           "wave_uv": [round(float(v), 2) for v in tdata[uidx[u]][:, ch]]})
        k = pieces[0]["known"]
        figm.append({"pieces": pieces, "channel": ch, "known": k, "known_peak_uv": round(float(peaks[k])),
                     "acc_sort": results["scores"][0]["per_unit"][k]["accuracy"],
                     "acc_clean": results["scores"][1]["per_unit"][k]["accuracy"],
                     "ms": [round((i - nbefore) / FS * 1000, 3) for i in range(tdata.shape[1])]})
    results["figure_merges"] = figm

    results["total_seconds"] = round(time.time() - T0)
    RES.write_text(json.dumps(results, indent=1, default=str))
    say("ALL DONE", RES)



if __name__ == "__main__":
    main()
