import sys as _sys
from pathlib import Path as _Path
_REPO = _Path(__file__).resolve().parents[2]
for _p in (str(_REPO / "tools"), str(_REPO)):  # gchip_io, local_config; the sorting package
    if _p not in _sys.path:
        _sys.path.insert(0, _p)
from gchip_io import (shank_recordings, nwb_identity, load_bad_ch, bad_channel_file,
                    drop_bad_channels)
import os
import sys
import time
import json
import contextlib
import traceback
from pathlib import Path
import matplotlib
matplotlib.use('Agg')  # non-interactive backend — avoids Tkinter errors in worker processes
import matplotlib.pyplot as plt
import numpy as np
import spikeinterface as si
import spikeinterface.extractors as se
import spikeinterface.preprocessing as sp
import spikeinterface.widgets as sw
import mountainsort5 as ms5
from sorting.recording.Timer import Timer

from sorting.recording.artifact_utils import (detect_artifacts_recording,
                                          LazyArtifactRepairRecording)


class _Tee:
    """Duplicate every write to several streams (e.g. console + log file)."""

    def __init__(self, *streams):
        self._streams = streams

    def write(self, data):
        for s in self._streams:
            s.write(data)
            s.flush()
        return len(data)

    def flush(self):
        for s in self._streams:
            s.flush()


@contextlib.contextmanager
def _log_to_file(log_path):
    """Tee stdout+stderr into ``log_path`` for the duration of the context.

    Everything printed (diagnostics, timing reports, tracebacks) still shows
    on the console and is additionally captured to the log file, so each
    shank's run leaves a self-contained record next to its results.
    """
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, 'w', encoding='utf-8')
    orig_out, orig_err = sys.stdout, sys.stderr
    sys.stdout = _Tee(orig_out, log_file)
    sys.stderr = _Tee(orig_err, log_file)
    try:
        yield
    finally:
        sys.stdout, sys.stderr = orig_out, orig_err
        log_file.close()


def _load_or_compute_artifacts(rec, out_folder, sorter_params):
    """
    Return (rec_repaired, artifact_timestamps).

    Detects artifacts on first run, caches per-channel timestamp arrays
    keyed by a hash of detection params + recording shape, and wraps the
    recording in a LazyArtifactRepairRecording — no memmap, no disk write.

    Each distinct param combination gets its own cache file
    (``artifact_timestamps_<hash>.npz`` + ``cache_meta_<hash>.json``) so
    flipping a knob (e.g. ``artifact_global_stats_sample_batches``) and back
    reuses the prior cache instead of triggering a full re-detection.
    """
    import hashlib

    cache_dir = Path(out_folder) / '_artifact_cache'

    current_meta = {
        'detection_method': sorter_params.get('artifact_detection_method', 'rolling_std'),
        'slope_threshold': sorter_params.get('artifact_slope_threshold', 500),
        'rolling_window_size': sorter_params.get('artifact_rolling_window_size', 100),
        'rolling_z_threshold': sorter_params.get('artifact_rolling_z_threshold', 30),
        'time_batch_sec': sorter_params.get('artifact_time_batch_sec', 600),
        'use_global_stats': sorter_params.get('artifact_use_global_stats', True),
        'global_stats_sample_batches': sorter_params.get('artifact_global_stats_sample_batches', None),
        'n_samples': int(rec.get_num_frames()),
        'n_channels': int(rec.get_num_channels()),
        'sampling_rate': float(rec.get_sampling_frequency()),
    }
    key_str = json.dumps(current_meta, sort_keys=True)
    key = hashlib.sha1(key_str.encode()).hexdigest()[:12]
    meta_path = cache_dir / f'cache_meta_{key}.json'
    ts_path   = cache_dir / f'artifact_timestamps_{key}.npz'

    if meta_path.exists() and ts_path.exists():
        with open(meta_path) as f:
            cached_meta = json.load(f)
        if cached_meta == current_meta:
            print(f"1. Cache hit ({key}) — loading artifact timestamps, "
                  f"skipping detection...")
            n_channels = current_meta['n_channels']
            ts_data = np.load(str(ts_path), allow_pickle=True)
            artifact_timestamps = [ts_data[f'ch_{i:03d}'] for i in range(n_channels)]
        else:
            # Hash collision (essentially impossible) — recompute.
            print(f"1. Cache file for {key} exists but meta differs — rerunning detection...")
            artifact_timestamps = None
    else:
        existing = sorted(cache_dir.glob('cache_meta_*.json')) if cache_dir.exists() else []
        if existing:
            print(f"1. No cache for current params ({key}); "
                  f"{len(existing)} other cached config(s) present. Running detection...")
        else:
            print("1. No cache — running artifact detection and saving timestamps...")
        artifact_timestamps = None

    if artifact_timestamps is None:
        artifact_timestamps = detect_artifacts_recording(
            rec,
            detection_method=current_meta['detection_method'],
            slope_threshold=current_meta['slope_threshold'],
            rolling_window_size=current_meta['rolling_window_size'],
            rolling_z_threshold=current_meta['rolling_z_threshold'],
            time_batch_sec=current_meta['time_batch_sec'],
            use_global_stats=current_meta['use_global_stats'],
            global_stats_sample_batches=current_meta['global_stats_sample_batches'],
        )
        cache_dir.mkdir(parents=True, exist_ok=True)
        with open(meta_path, 'w') as f:
            json.dump(current_meta, f, indent=2)
        ts_save = {f'ch_{i:03d}': ts for i, ts in enumerate(artifact_timestamps)}
        np.savez(str(ts_path), **ts_save)
        print(f"   Saved cache → {ts_path.name}")

    # With "ms5_seed" the dither noise is a fixed function of (seed, chunk), so the
    # repaired traces - and therefore the sort - are repeatable run to run.
    rec_repaired = LazyArtifactRepairRecording(rec, artifact_timestamps, dither=True,
                                               dither_seed=sorter_params.get('ms5_seed', None))
    return rec_repaired, artifact_timestamps, current_meta


def _sort_shank(rec, out_folder, sort_out_folder, sorter_params, folder_name, shank,
                remove_artifacts=True):
    """
    Preprocessing + MountainSort5 for a single shank.

    ``out_folder`` holds the per-shank artifact cache; ``sort_out_folder`` is
    the (already created) timestamped results folder for this run.

    Returns (sorting_analyzer, sort_out_folder).
    Metrics are computed separately via _compute_metrics after this returns.
    """
    print("Recording:", rec)

    # Multi-threaded gzip reader for the NWB traces (same bytes as h5py, several
    # times faster). Disable with "fast_nwb_read": false in sorter_params.
    if sorter_params.get('fast_nwb_read', True):
        try:
            from sorting.recording.fast_nwb_read import enable_parallel_nwb_read
            enable_parallel_nwb_read(rec)
        except Exception as exc:
            print(f"[fast_nwb_read] not enabled: {exc}")

    # === DIAGNOSTIC: Check data range ===
    print("\n=== Data Quality Check ===")
    traces_sample = rec.get_traces(start_frame=0, end_frame=int(rec.get_sampling_frequency() * 1))
    print(f"Raw data range: {traces_sample.min():.2e} to {traces_sample.max():.2e}")
    print(f"Raw data std: {np.std(traces_sample):.2e}")

    # FIX: If data is too small (e.g., < 1e-6), scale it up
    if np.abs(traces_sample).max() < 1e-6:
        print("WARNING: Data appears to be in wrong units (too small). Rescaling...")
        rec = sp.scale(rec, gain=1e6)
        traces_sample = rec.get_traces(start_frame=0, end_frame=int(rec.get_sampling_frequency() * 1))
        print(f"Rescaled data range: {traces_sample.min():.2e} to {traces_sample.max():.2e}")

    # === PREPROCESSING PIPELINE ===
    print("\n=== Preprocessing Pipeline ===")
    _pipeline_t0 = time.time()

    # 1. Detect and repair artifacts (cached timestamps reused on subsequent runs)
    _t0 = time.time()
    if remove_artifacts:
        rec_rm_artifacts, artifact_timestamps, artifact_meta = _load_or_compute_artifacts(
            rec, out_folder, sorter_params,
        )
    else:
        print("1. Skipping artifact removal (remove_artifacts=False)...")
        rec_rm_artifacts = rec
        artifact_timestamps = None
        artifact_meta = None
    print(f"[TIMING] Step 1 artifact detection/cache: {time.time() - _t0:.2f}s")

    # 2. Common median reference (CMR)
    if rec_rm_artifacts.get_dtype().kind == 'u':
        rec_rm_artifacts = sp.unsigned_to_signed(rec_rm_artifacts)
    print("2. Applying common median reference (CMR)...")
    rec_cmr = sp.common_reference(rec_rm_artifacts, reference='global', operator='median')

    # 3. Bandpass filter for spikes (300-6000 Hz)
    print("3. Applying bandpass filter (300-6000 Hz)...")
    rec_filt = sp.bandpass_filter(rec_cmr, freq_min=300, freq_max=6000, dtype=np.float32)

    # 4. Whitening
    print("4. Applying whitening...")
    # sp.whiten fits on random chunks; "ms5_seed" pins which chunks.
    _whiten_kwargs = ({'seed': int(sorter_params['ms5_seed'])}
                      if sorter_params.get('ms5_seed', None) is not None else {})
    recording_preprocessed: si.BaseRecording = sp.whiten(rec_filt, **_whiten_kwargs)

    # Check preprocessed data
    traces_preproc = recording_preprocessed.get_traces(
        start_frame=0, end_frame=int(recording_preprocessed.get_sampling_frequency() * 10))
    print(f"Preprocessed data range: {traces_preproc.min():.2f} to {traces_preproc.max():.2f}")
    print(f"Preprocessed data std: {np.std(traces_preproc):.2f}")

    # Per-channel statistics
    print("\n=== Per-Channel Statistics (first 10 channels) ===")
    for i in range(min(10, traces_preproc.shape[1])):
        ch_std = np.std(traces_preproc[:, i])
        ch_max = np.max(np.abs(traces_preproc[:, i]))
        print(f"Ch {i}: std={ch_std:.2f}, max_abs={ch_max:.2f}")

    # Estimate noise level
    noise_level = np.median(np.abs(traces_preproc)) / 0.6745
    print(f"\nEstimated median noise level: {noise_level:.2f}")
    threshold_val = sorter_params.get('detect_threshold', 5.5)
    print(f"Detection threshold: {threshold_val} (= {threshold_val * noise_level:.2f} absolute units)")

    # Count potential threshold crossings
    threshold_crossings = np.sum(np.abs(traces_preproc) > threshold_val * noise_level)
    total_samples = traces_preproc.size
    print(f"Threshold crossings in sample: {threshold_crossings} / {total_samples} ({100*threshold_crossings/total_samples:.3f}%)")

    # === OUTPUT FOLDER (created by caller; results land here) ===
    scheme = str(sorter_params.get('scheme', '1'))

    # Save artifact timestamps
    if artifact_timestamps is not None:
        ts_save = {f'ch_{i:03d}': ts for i, ts in enumerate(artifact_timestamps)}
        ts_save['channel_ids'] = np.array(rec.get_channel_ids())
        np.savez(str(sort_out_folder / 'artifact_timestamps.npz'), **ts_save)
        n_flagged = sum(len(ts) for ts in artifact_timestamps)
        print(f"Artifact timestamps saved: {n_flagged} flagged samples across {len(artifact_timestamps)} channels")

    # === VISUALIZATION ===
    n_snippets = 5
    print(f"\n=== Saving {n_snippets} data snippet(s) visualization ===")
    fs = recording_preprocessed.get_sampling_frequency()
    snippet_duration = 1.0  # seconds per snippet
    snippet_frames = int(snippet_duration * fs)
    total_frames = recording_preprocessed.get_num_frames()
    n_channels_to_plot = min(4, recording_preprocessed.get_num_channels())

    # Calculate start frames for each snippet (evenly spaced)
    if n_snippets == 1:
        start_frames = [0]
    else:
        start_frames = np.linspace(0, total_frames - snippet_frames, n_snippets, dtype=int)

    fig, axes = plt.subplots(n_channels_to_plot, n_snippets,
                             figsize=(5 * n_snippets, 3 * n_channels_to_plot),
                             squeeze=False)

    for col, start_frame in enumerate(start_frames):
        traces_snippet = recording_preprocessed.get_traces(
            start_frame=start_frame, end_frame=start_frame + snippet_frames)
        time_vec = np.arange(snippet_frames) / fs + start_frame / fs

        for row in range(n_channels_to_plot):
            ax = axes[row, col]
            ax.plot(time_vec, traces_snippet[:, row], 'k-', linewidth=0.5)

            # Mark threshold
            noise = np.median(np.abs(traces_snippet[:, row])) / 0.6745
            thresh = threshold_val * noise
            ax.axhline(thresh, color='r', linestyle='--', alpha=0.5, label=f'thresh={thresh:.1f}')
            ax.axhline(-thresh, color='r', linestyle='--', alpha=0.5)

            ax.grid(True, alpha=0.3)
            if col == 0:
                ax.set_ylabel(f'Ch {row}')
                ax.legend()
            if row == n_channels_to_plot - 1:
                ax.set_xlabel('Time (s)')
            if row == 0:
                ax.set_title(f't={start_frame/fs:.1f}s')

    plt.suptitle(f'{folder_name} - Shank {shank} - Preprocessed Data ({n_snippets} snippets)')
    plt.tight_layout()
    plt.savefig(sort_out_folder / 'data_snippet.png', dpi=150)
    plt.close()
    print(f"Data snippet saved to: {sort_out_folder / 'data_snippet.png'}")

    # === SPIKE SORTING ===
    timer = Timer("ms5")
    print(f"[TIMING] Total preprocessing wall time: {time.time() - _pipeline_t0:.2f}s")
    print("\n=== Starting MountainSort5 ===")

    # The GPU backend (ms5_gpu.py) was not copied from SpikeSorting, so only
    # "ms5_backend": "cpu" (the stock mountainsort5 code path) works here.
    # "ms5_seed" (either backend) seeds numpy's global RNG so the unseeded
    # randomized PCA inside MS5 becomes repeatable.
    ms5_backend = str(sorter_params.get('ms5_backend', 'cpu')).lower()
    if ms5_backend not in ('cpu', 'gpu'):
        raise ValueError(f"ms5_backend must be 'cpu' or 'gpu', got {ms5_backend!r}")
    ms5_seed = sorter_params.get('ms5_seed', None)
    if ms5_backend == 'gpu':
        try:
            from sorting.recording.ms5_gpu import sorting_scheme1_gpu, sorting_scheme2_gpu
        except ImportError as exc:
            raise ImportError("ms5_backend 'gpu' needs ms5_gpu.py, which is only in the SpikeSorting "
                              "repository; use 'cpu' here") from exc
        _gpu_device = sorter_params.get('ms5_gpu_device', None)
        print(f"MS5 backend: GPU (device={_gpu_device or 'auto'}, seed={ms5_seed})")
    elif ms5_seed is not None:
        np.random.seed(int(ms5_seed))

    if scheme == '1':
        print("Using Scheme 1 sorting...")
        sorting_params = ms5.Scheme1SortingParameters(
            detect_sign=sorter_params.get('detect_sign', 0),
            detect_time_radius_msec=sorter_params.get('detect_time_radius_msec', 0.5),
            detect_threshold=sorter_params.get('detect_threshold', 5.5),
            snippet_T1=sorter_params.get('snippet_T1', 20),
            snippet_T2=sorter_params.get('snippet_T2', 20),
            npca_per_channel=sorter_params.get('npca_per_channel', 3),
            npca_per_subdivision=sorter_params.get('npca_per_subdivision', 10),
            snippet_mask_radius=sorter_params.get('snippet_mask_radius', 250),
            detect_channel_radius=sorter_params.get('scheme1_detect_channel_radius', 150),
        )
        if ms5_backend == 'gpu':
            sorting = sorting_scheme1_gpu(
                recording=recording_preprocessed,
                sorting_parameters=sorting_params,
                device=_gpu_device, seed=ms5_seed)
        else:
            sorting = ms5.sorting_scheme1(
                recording=recording_preprocessed,
                sorting_parameters=sorting_params)
        timer.report()

    elif scheme == '2':
        print("Using Scheme 2 sorting...")
        sorting_params = ms5.Scheme2SortingParameters(
            detect_sign=sorter_params.get('detect_sign', 0),
            detect_time_radius_msec=sorter_params.get('detect_time_radius_msec', 0.5),
            detect_threshold=sorter_params.get('detect_threshold', 5.5),
            snippet_T1=sorter_params.get('snippet_T1', 20),
            snippet_T2=sorter_params.get('snippet_T2', 20),
            snippet_mask_radius=sorter_params.get('snippet_mask_radius', 250),
            phase1_detect_channel_radius=sorter_params.get('scheme2_phase1_detect_channel_radius', 200),
            detect_channel_radius=sorter_params.get('scheme2_detect_channel_radius', 120),
            max_num_snippets_per_training_batch=sorter_params.get('scheme2_max_num_snippets_per_training_batch', 200),
            training_duration_sec=sorter_params.get('scheme2_training_duration_sec', 300),
            training_recording_sampling_mode=sorter_params.get('scheme2_training_recording_sampling_mode', 'uniform'),
            phase1_detect_threshold=sorter_params.get('scheme2_phase1_detect_threshold', 5.5),
            phase1_npca_per_channel=sorter_params.get('scheme2_phase1_npca_per_channel', 3),
            phase1_npca_per_subdivision=sorter_params.get('scheme2_phase1_npca_per_subdivision', 10),
        )
        if ms5_backend == 'gpu':
            sorting = sorting_scheme2_gpu(
                recording=recording_preprocessed,
                sorting_parameters=sorting_params,
                device=_gpu_device, seed=ms5_seed,
                n_load_workers=int(sorter_params.get('ms5_load_workers', 4)))
        else:
            sorting = ms5.sorting_scheme2(
                recording=recording_preprocessed,
                sorting_parameters=sorting_params)
        timer.report()
    else:
        raise ValueError(f"Invalid scheme: {scheme}. Must be '1' or '2'")

    if remove_artifacts and hasattr(rec_rm_artifacts, 'print_timing_report'):
        rec_rm_artifacts.print_timing_report()

    # Save parameters
    params_to_save = {
        'scheme': scheme,
        'sorter_params': sorter_params,
        'sorting_params': sorting_params.__dict__,
        'preprocessing': {
            'cmr': {'reference': 'global', 'operator': 'median'},
            'artifact_removal': artifact_meta,
            'bandpass': {'freq_min': 300, 'freq_max': 6000},
            'whitening': True,
        },
    }
    with open(sort_out_folder / "sorting_params.json", "w") as f:
        json.dump(params_to_save, f, indent=2)

    print("\n=== Sorting Results ===")
    print(f"Number of units found: {len(sorting.unit_ids)}")
    print(f"Unit IDs: {sorting.unit_ids}")
    spike_counts = sorting.count_num_spikes_per_unit()
    print("Spike counts per unit:")
    for unit_id in sorting.unit_ids:
        count = spike_counts[unit_id]
        rate = count / recording_preprocessed.get_total_duration()
        print(f"  Unit {unit_id}: {count} spikes ({rate:.2f} Hz)")

    if len(sorting.unit_ids) == 0:
        # A legitimate outcome on a (half-)dead shank; SpikeInterface cannot build
        # an analyzer for it, so leave a marker instead of failing the shank.
        (sort_out_folder / "NO_UNITS.txt").write_text(
            "MountainSort5 kept no units for this shank; no sorting_analyzer.\n")
        print(f"\n=== Shank {shank}: no units; NO_UNITS.txt written ===")
        return None, sort_out_folder

    # Register recording and create a sorting analyzer
    # Use rec_filt (bandpass-filtered, in µV) so spike amplitudes are in physical units,
    # not whitened units.
    sorting.register_recording(rec_filt)

    analyzer_folder = sort_out_folder / "sorting_analyzer"
    sorting_analyzer = si.create_sorting_analyzer(
        sorting=sorting,
        recording=rec_filt,
        format="binary_folder",
        folder=str(analyzer_folder)
    )
    print("Sorting analyzer:", sorting_analyzer)
    print(f"\n=== Shank {shank} sorting complete ===")

    return sorting_analyzer, sort_out_folder


def _compute_metrics(sorting_analyzer, sort_out_folder, n_jobs=1):
    """
    Compute waveforms, metrics, and unit summary plots.
    """
    def _compute_if_missing(name, **kwargs):
        if sorting_analyzer.get_extension(name) is not None:
            print(f"  Skipping '{name}' (already computed).")
            return
        sorting_analyzer.compute(name, **kwargs)

    try:
        print(f"\n=== Computing Waveforms and Metrics: {sort_out_folder.name} ===")
        si.set_global_job_kwargs(n_jobs=n_jobs, progress_bar=True)
        # random_spikes and waveforms must be computed together if either is missing
        if (sorting_analyzer.get_extension('random_spikes') is None or
                sorting_analyzer.get_extension('waveforms') is None):
            sorting_analyzer.compute(['random_spikes', 'waveforms', 'noise_levels'], n_jobs=n_jobs)
        else:
            print("  Skipping 'random_spikes', 'waveforms', 'noise_levels' (already computed).")
        _compute_if_missing('templates')
        _compute_if_missing('template_similarity')
        _compute_if_missing('spike_amplitudes', n_jobs=n_jobs)
        # _compute_if_missing('principal_components', n_components=5, mode='concatenated', n_jobs=n_jobs)
        _compute_if_missing('correlograms', n_jobs=n_jobs)
        _compute_if_missing('unit_locations')

        out_fig_folder = sort_out_folder / 'raw_units'
        out_fig_folder.mkdir(parents=True, exist_ok=True)

        print(f"\n=== Generating Unit Summary Plots: {sort_out_folder.name} ===")
        for unit_id in sorting_analyzer.sorting.get_unit_ids():
            print(f"  Plotting unit {unit_id}...")
            sw.plot_unit_summary(sorting_analyzer, unit_id=unit_id)
            plt.savefig(out_fig_folder / f'unit_summary_{unit_id}.png', dpi=150)
            plt.close()

        print(f"Summary plots saved to: {out_fig_folder}")
        print(f"\n=== Metrics complete: {sort_out_folder} ===")

    except Exception as e:
        print(f"Error during metrics computation ({sort_out_folder}): {e}")
        traceback.print_exc()


def _code_version() -> str:
    """Git commit of this repository, with "+uncommitted" when files differ from it."""
    import subprocess
    repo = Path(__file__).resolve().parents[2]
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo, capture_output=True,
                              text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=repo,
                               capture_output=True, text=True).stdout.strip()
        return head + ("+uncommitted" if dirty else "")
    except Exception:
        return "unknown"


def main(nwb=None, sorter_params=None, shanks=None, animal_id=None, sortout=None,
         remove_artifacts=True, n_jobs=1):
    """
    Sort one recording, shank by shank.

    Parameters
    ----------
    nwb : str or Path
        The recording's NWB, made by tools/nwb.py (one file, all shanks), or an older folder
        of per-shank ``...sh<N>.nwb`` files.
    sorter_params : dict
        Sorting parameters (MsSortingFiles.example.json).
    shanks : list or None
        Shanks to sort; None = every shank in the file.
    animal_id : str or None
        Animal folder under sortout; default: the animal in the pipeline name.
    sortout : str or Path
        Output folder: results go to <sortout>/<animal>/<recording name>/shank<N>/.
    remove_artifacts : bool
        Whether to run artifact detection and repair (default True).
    n_jobs : int
        Number of parallel workers for metrics computation.

    Channels listed in bad_channels.txt next to the NWB (or in the shank-NWB folder) are
    left out. Older shank NWBs already left them out when they were made.
    """
    if sorter_params is None:
        sorter_params = {
            "scheme": "1",
            "detect_threshold": 5.5,
            "detect_sign": 0,
            "detect_time_radius_msec": 0.5,
            "npca_per_channel": 3,
            "npca_per_subdivision": 10
        }
    # A console or redirected stdout on Windows (cp1252) cannot print every character the
    # log uses (e.g. the arrow in "Saved cache"); print a replacement instead of failing.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if sortout is None:
        raise ValueError("sortout must be provided (set 'sortout' in the JSON config)")
    if nwb is None:
        raise ValueError("nwb must be provided: the recording's .nwb (or a folder of shank NWBs)")
    nwb = Path(nwb)
    ident = nwb_identity(nwb)
    animal_id = animal_id or ident["animal"]
    name = ident["name"]
    recs = shank_recordings(nwb, shanks)
    if shanks is not None and sorted(recs) != sorted(shanks):
        missing = sorted(set(shanks) - set(recs))
        print(f"Shank(s) {missing} not in {nwb.name}")
    bad_ch_ids = load_bad_ch(bad_channel_file(nwb))
    print(f"\n[INPUT] {nwb}  ({ident['kind']}), shanks {sorted(recs)}, "
          f"{len(bad_ch_ids)} bad channel(s) listed")

    failed = sorted(set(shanks or []) - set(recs))
    for shank, rec in recs.items():
        out_folder = Path(sortout) / animal_id / name / f"shank{shank}"
        out_folder.mkdir(parents=True, exist_ok=True)
        n_all = rec.get_num_channels()
        rec = drop_bad_channels(rec, bad_ch_ids)
        dropped = sorted(set(map(str, bad_ch_ids)) & set(map(str, recs[shank].get_channel_ids())), key=int)

        # Create the timestamped results folder up front so the whole run
        # (sorting + metrics) can be logged into it.
        scheme = str(sorter_params.get('scheme', '1'))
        current_time = time.strftime("%Y%m%d_%H%M", time.localtime())
        sort_out_folder = out_folder / f"sorting_results_{current_time}_scheme{scheme}"
        sort_out_folder.mkdir(parents=True, exist_ok=True)

        (sort_out_folder / "run_info.json").write_text(json.dumps({
            "input": str(nwb), "input_kind": ident["kind"], "shank": shank,
            "channels": n_all, "bad_channels_left_out": dropped,
            "bad_channel_file": str(bad_channel_file(nwb)) if bad_ch_ids else None,
            "remove_artifacts": remove_artifacts, "code": _code_version(),
            "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }, indent=1))

        with _log_to_file(sort_out_folder / "sorting_log.txt"):
            try:
                sorting_analyzer, sort_out_folder = _sort_shank(
                    rec=rec,
                    out_folder=out_folder,
                    sort_out_folder=sort_out_folder,
                    sorter_params=sorter_params,
                    folder_name=name,
                    shank=shank,
                    remove_artifacts=remove_artifacts,
                )
            except Exception as e:
                print(f"Sorting failed for shank {shank}: {e}")
                traceback.print_exc()
                failed.append(shank)
                continue

            if sorting_analyzer is not None:
                _compute_metrics(sorting_analyzer, sort_out_folder, n_jobs)

    if failed:
        # Callers judge a stage by its exit code; a swallowed failure would hide it.
        raise RuntimeError(f"sorting failed for shank(s) {failed}")
    print("\nAll shanks complete.")


def process_from_json(json_file="MsSortingFiles.local.json"):
    """Read JSON configuration and sort each recording.

    JSON format (MsSortingFiles.example.json):
    {
        "sortout": "/path/to/output",      # default: "sortout" in config.local.json
        "sorter_params": {...},
        "n_jobs": 8,
        "recordings": [
            {
                "path": "/path/to/<pipeline name>.nwb",   # or an old folder of shank NWBs
                "shanks": [0, 1],            # optional; default every shank
                "animal_id": "v2-2",         # optional; default the animal in the name
                "remove_artifacts": true,    # optional (default true)
                "sorter_params": {...}       # optional per-recording override
            }
        ]
    }
    """
    script_dir = Path(__file__).parent
    json_path = script_dir / json_file
    with open(json_path, 'r') as f:
        config = json.load(f)

    global_sorter_params = config.get('sorter_params', None)

    # Choose sortout folder once for the whole run (outside shank/recording loops)
    sortout = config.get('sortout')
    if not sortout:
        from local_config import local_setting
        sortout = local_setting('sortout')
    if not sortout:
        raise ValueError("'sortout' is required: set it in the JSON config or in config.local.json")

    global_n_jobs = config.get('n_jobs', 1)
    for i, rec in enumerate(config['recordings'], 1):
        sorter_params = rec.get('sorter_params', global_sorter_params)
        nwb = Path(rec['path'])
        shanks = rec.get('shanks')
        remove_artifacts = rec.get('remove_artifacts', True)
        n_jobs = rec.get('n_jobs', global_n_jobs)

        print(f"\n{'='*60}")
        print(f"[{i}/{len(config['recordings'])}] Processing: {nwb.name}")
        print(f"  Shanks: {shanks if shanks is not None else 'all'}")
        print(f"  Scheme: {(sorter_params or {}).get('scheme', '1')}")
        print(f"  Threshold: {(sorter_params or {}).get('detect_threshold', 5.5)}")
        print(f"  Remove artifacts: {remove_artifacts}")
        print(f"  n_jobs: {n_jobs}")
        print(f"{'='*60}")

        try:
            main(nwb=nwb, sorter_params=sorter_params, shanks=shanks,
                 animal_id=rec.get('animal_id'), sortout=sortout,
                 remove_artifacts=remove_artifacts, n_jobs=n_jobs)
        except Exception as e:
            print(f"ERROR processing {nwb.name}: {e}")
            traceback.print_exc()
            continue


if __name__ == "__main__":
    process_from_json()
